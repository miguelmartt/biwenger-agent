"""Los trabajos periódicos, en un único proceso APScheduler.

Un solo proceso (en vez de varios scripts con cron) para que todos compartan el mismo cliente
autenticado, el mismo log y el mismo DRY_RUN.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

from bidding.sniper import process_snipes
from bot import views
from bot.commands import REPORT_BUTTONS
from bot.telegram_bot import Html, send_message
from core import services
from core.client import BiwengerClient
from core.models import STATUS_LABELS
from core.redact import describe_error
from data.db import detect_status_changes, init_db, save_player_snapshots
from live.tracker import live_updates
from scheduler.health import JobHealth

logger = logging.getLogger(__name__)
# APScheduler apunta cada ejecución: con un trabajo por minuto, tapa todo lo demás en el log.
logging.getLogger("apscheduler").setLevel(logging.WARNING)

TZ = ZoneInfo("Europe/Madrid")
# Si el equipo estaba dormido o el proceso ocupado, un trabajo vale hasta estos segundos tarde.
MISFIRE_GRACE = 600
# La alineación automática se pone en este rato antes del primer partido de la jornada.
AUTO_LINEUP_WINDOW = 4 * 3600

client = BiwengerClient()


def job_sync_state() -> None:
    """Sincroniza: guarda snapshot de precios/puntos y avisa de lesiones nuevas.

    Corre cada 30 min. Las alertas de lesión solo saltan cuando un jugador
    CAMBIA de estado (no se repiten cada media hora), y se agrupan en un único
    mensaje si cambian varios a la vez.
    """
    catalog = client.get_all_players()
    team = client.get_my_team()
    mine = services._enrich(client, team.player_ids, catalog, owned=True)
    market = services.free_market_players(client, catalog)

    save_player_snapshots(mine + market)

    # Alertas de lesión/sanción SOLO de tu plantilla y SOLO al cambiar de estado.
    changes = detect_status_changes(mine)
    if changes:
        lines = ["🚑 Cambios en tu plantilla:"]
        for player, _old, new in changes:
            icon, label = STATUS_LABELS.get(new, ("🚫", new))
            lines.append(f"  {icon} {label} — {player.name} (revisa tu alineación)")
        send_message("\n".join(lines))

    # Alerta proactiva: chollos excepcionales NUEVOS en el mercado libre (con dedup).
    text, buttons = services.bargain_alerts(client, catalog)
    if text:
        send_message(text, buttons)

    # Auto-cláusula (si está activada): blinda cracks vulnerables.
    for message in services.auto_raise_clauses(client, catalog, team):
        send_message(message)

    # Espía de rivales: detecta y ACUMULA los movimientos (no los envía). Se mandan
    # juntos en el resumen diario de las 15:00, para no gotear un mensaje por cada uno.
    try:
        services.collect_rival_moves(client, catalog)
    except Exception as exc:  # noqa: BLE001 - no dejes que tumbe el snapshot
        logger.warning("job_sync_state: espía de rivales no concluyente (%s)", describe_error(exc))

    # Las ventas urgentes ya no llegan sueltas: van en el parte diario (menos mensajes).

    logger.info("job_sync_state: snapshot guardado, %s cambios de estado", len(changes))


def job_suggest_lineup() -> None:
    send_message(services.lineup_message(client))


def job_economy_report() -> None:
    report = services.economy_report(client)
    send_message(report.as_text(), report.action_buttons())


def job_quiniela() -> None:
    send_message(services.quiniela_message(client))


def job_daily_report() -> None:
    """El parte de cada mañana: clasificación, jornada, saldo, avisos y capitán en un solo
    mensaje, con dos botones (alineación y menú) en vez de un muro de opciones."""
    send_message(views.daily_report(client), REPORT_BUTTONS)


def job_save_predictions() -> None:
    """Guarda lo que se espera de cada jugador y la quiniela durante el día antes de la jornada. Corre
    cada hora: manda lo último que se sabía antes de empezar."""
    first = _first_kickoff(client.get_active_round())
    if not first or not 0 < first - time.time() <= 24 * 3600:
        return
    n = services.save_predictions_for_round(client)
    games = services.save_quiniela_for_round(client)
    logger.info("job_save_predictions: %s predicciones y %s partidos de quiniela", n, games)


def job_postmatch() -> None:
    """El resumen de la jornada, en cuanto Biwenger reparte los puntos. Uno por jornada."""
    round_id = services.pending_summary(client)
    if round_id and send_message(services.postmatch_message(client, round_id)):
        services.mark_summary_sent(round_id)


def job_learning() -> None:
    """Apunta los puntos reales de lo que se predijo y, si mejora, ajusta el predictor."""
    learned = services.learn_from_round(client)
    if learned:
        send_message(learned)


def job_daily_analysis() -> None:
    """Recalcula en segundo plano la caché del resumen diario (infracciones del
    reglamento + zona de castigo). Es la parte pesada; corre cada pocas horas para
    que el botón /resumendiario responda al instante leyendo la caché."""
    try:
        services.refresh_daily_analysis(client)
    except Exception as exc:  # noqa: BLE001
        logger.warning("job_daily_analysis: no concluyente (%s)", describe_error(exc))


def job_rival_digest() -> None:
    """Resumen ÚNICO diario (15:00): movimientos de rivales del día + infracciones
    del reglamento + zona de castigo, en un solo mensaje. Vacía lo acumulado si ha llegado."""
    from data.db import clear_pending_rival_moves

    try:
        services.refresh_daily_analysis(client)  # datos frescos justo antes de enviar
        digest = services.daily_digest()
        if digest and send_message(digest):
            clear_pending_rival_moves()
    except Exception as exc:  # noqa: BLE001
        logger.warning("job_rival_digest: resumen diario no concluyente (%s)", describe_error(exc))


def job_token_health() -> None:
    """Comprueba a diario que el token sigue vivo. Si caducó, el aviso (uno solo, aunque
    fallen todos los trabajos a la vez) lo manda scheduler/health.py."""
    client.get_balance()


def job_live_tracking() -> None:
    """Sigue a tus jugadores en directo durante los partidos. Corre cada 5 min pero
    solo hace algo si hay algún partido en curso (si no, sale sin gastar nada)."""
    if not client.has_live_games(int(time.time())):
        return
    team = client.get_my_team()
    for message in live_updates(client, team.player_ids):
        send_message(message)


def job_sniper() -> None:
    """Auto-puja: puja por tus objetivos justo antes del cierre del mercado."""
    for message in process_snipes(client):
        send_message(message)


def _first_kickoff(active: dict | None) -> int:
    """Cuándo empieza el primer partido de una jornada (epoch); 0 si no se sabe."""
    return min((int(g["date"]) for g in (active or {}).get("games") or [] if g.get("date")), default=0)


def job_auto_lineup() -> None:
    """Si la auto-alineación está activada, pone el once óptimo unas horas antes
    del primer partido de la jornada. Corre cada 20 minutos pero solo actúa en la ventana."""
    from data.db import get_setting

    if get_setting("auto_lineup") != "on":
        return
    first = _first_kickoff(client.get_lineup_round())
    if first and 0 < first - time.time() <= AUTO_LINEUP_WINDOW:
        message = services.auto_set_lineup(client)
        if message:
            send_message(message)


# Avisa una vez cuando un trabajo deja de funcionar y otra cuando vuelve (ver scheduler/health.py).
health = JobHealth(lambda text: send_message(Html(text)))


def _on_job_event(event) -> None:
    if event.exception:
        health.on_error(event.job_id, event.exception)
    else:
        health.on_success(event.job_id)


def build_scheduler() -> BlockingScheduler:
    init_db()
    scheduler = BlockingScheduler(timezone=TZ, job_defaults={
        "coalesce": True, "max_instances": 1, "misfire_grace_time": MISFIRE_GRACE})
    scheduler.add_listener(_on_job_event, EVENT_JOB_ERROR | EVENT_JOB_EXECUTED)

    # Sincroniza precios/puntos y detecta lesiones (silencioso salvo cambios).
    scheduler.add_job(job_sync_state, CronTrigger(minute="*/30"), id="sync_state")
    # Un ÚNICO mensaje diario: el parte, con la información ya dentro y solo dos botones.
    scheduler.add_job(job_daily_report, CronTrigger(hour=9), id="daily_report")
    # Seguimiento en vivo: cada 5 min, pero solo actúa si hay partido en curso.
    scheduler.add_job(job_live_tracking, CronTrigger(minute="*/5"), id="live_tracking")
    # Predicciones y quiniela: cada hora, pero solo guarda en las 24 h antes de la jornada.
    scheduler.add_job(job_save_predictions, CronTrigger(minute=5), id="save_predictions")
    # Resumen de la jornada: se mira tres veces al día si hay alguna terminada sin contar.
    scheduler.add_job(job_postmatch, CronTrigger(hour="10,14,20"), id="postmatch")
    # Aprendizaje: de madrugada, que pide los puntos jugador a jugador.
    scheduler.add_job(job_learning, CronTrigger(hour=5, minute=15), id="learning")
    # Auto-puja (sniping): cada minuto, puja por los objetivos cuyo cierre es inminente.
    # Tarde no vale: si se pasa el minuto, el mercado puede haber cerrado.
    scheduler.add_job(job_sniper, CronTrigger(minute="*"), id="sniper", misfire_grace_time=30)
    # Salud del token: chequeo diario, avisa con antelación si caducó.
    scheduler.add_job(job_token_health, CronTrigger(hour=8), id="token_health")
    # Espía de rivales: UN único resumen diario a las 15:00 con todos los
    # movimientos del día juntos (en vez de un mensaje por cada fichaje/venta).
    scheduler.add_job(job_rival_digest, CronTrigger(hour=15), id="rival_digest")
    # Análisis pesado (infracciones + zona de castigo) en segundo plano cada 3h,
    # para que /resumendiario responda al instante desde la caché.
    scheduler.add_job(job_daily_analysis, CronTrigger(hour="*/3"), id="daily_analysis")
    # Y una ejecución inicial poco después de arrancar, para poblar la caché ya.
    scheduler.add_job(job_daily_analysis, "date",
                      run_date=datetime.now(TZ) + timedelta(seconds=20), id="daily_analysis_boot")
    # Auto-alineación (si está activada): pone el once óptimo dentro de la ventana de 4 h antes
    # del primer partido de la jornada.
    scheduler.add_job(job_auto_lineup, CronTrigger(minute="*/20"), id="auto_lineup")

    # Nota: alineación, mercado y quiniela ya NO se envían solos cada día; se piden
    # con los botones del menú o los comandos, para que no te lleguen mensajes de más.

    return scheduler

