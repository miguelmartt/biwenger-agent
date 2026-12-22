"""El dinero: informe de economía, chollos, cláusulas, ventas y cambios de plantilla."""
from __future__ import annotations

import logging
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from config.settings import settings
from core.client import BiwengerClient
from core.models import Player
from core.redact import describe_error, explain_error
from core.services.fixtures import _run_factor, _safe_team_fixtures
from core.services.lineup import safe_rules
from core.services.rivals import MIN_POINTS_TO_PROTECT
from core.services.squad import _attach_price_history, _enrich, _fmt, free_market_players
from core.session import rate_limited
from economy.analyzer import BARGAIN_MIN_POINTS, ClauseRisk, ClauseTarget, build_report
from economy.trends import analyze_trend
from lineup.predictor import predict

logger = logging.getLogger(__name__)

# Cláusula por debajo de este múltiplo del precio de mercado = jugador vulnerable.
CLAUSE_RISK_RATIO = 1.4

# Contador de subidas de cláusula automáticas del día ("AAAA-MM-DD:n", en la tabla config).
AUTO_CLAUSE_DAY_KEY = "autoclause_day"
# Se marca al encenderla desde /auto. Hasta la 1.0 la subida se pedía de una forma que la web de
# Biwenger no usa, y lo normal es que no hiciera nada; ahora gasta saldo de verdad, así que quien la
# tuviera encendida de antes la tiene que volver a encender.
AUTO_CLAUSE_CONSENT_KEY = "auto_clause_consent"

MADRID = ZoneInfo("Europe/Madrid")


def clause_opportunities(
    client: BiwengerClient, catalog: dict[int, Player], budget: int, max_items: int = 5
) -> list[ClauseTarget]:
    """Cláusulas de jugadores de rivales que puedes pagar y rinden bien.

    Solo RECOMENDACIÓN: nunca paga nada, decides tú. (Permitido tocar
    cláusulas de compañeros; distinto de la regla de no fichar lo que venden.)
    Solo entra lo que cabe en tu saldo menos el colchón (lo mismo que se exige al pagarla) y lo
    que se puede pagar ahora: Biwenger bloquea las cláusulas un tiempo tras un fichaje.
    """
    from bidding.valuation import spendable

    if not safe_rules(client).clauses_payable:
        return []
    now = time.time()
    can_spend = spendable(budget)
    targets: list[ClauseTarget] = []
    for manager in client.get_league_managers():
        try:
            clauses = client.get_manager_clauses(manager["id"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("No pude leer la plantilla de %s: %s", manager["name"], describe_error(exc))
            if rate_limited(exc):
                break
            continue
        for pid, info in clauses.items():
            clause = info.get("clause")
            if not clause or clause > can_spend:  # solo lo que puedes pagar ya, sin tocar el colchón
                continue
            if (info.get("locked_until") or 0) > now:
                continue
            player = catalog.get(pid)
            if player is None:
                continue
            ep = predict(player)
            if ep < BARGAIN_MIN_POINTS:
                continue
            targets.append(
                ClauseTarget(
                    player=player, clause=int(clause), expected_points=ep,
                    owner_name=manager["name"], owner_id=manager["id"],
                )
            )
    targets.sort(key=lambda t: t.value_ratio, reverse=True)
    return targets[:max_items]


def clause_risks(client: BiwengerClient, catalog: dict[int, Player], team) -> list[ClauseRisk]:
    """Tus jugadores buenos con la cláusula baja (riesgo de que te los roben).

    Solo los detecta y propone a cuánto subirla. Quien la sube es tu botón (con
    confirmación) o, si la has encendido en /auto, `auto_raise_clauses`, con sus límites.
    """
    if not safe_rules(client).clauses_payable:
        return []  # en tu liga nadie puede pagarla: no hay nada que proteger
    risks: list[ClauseRisk] = []
    for pid, owner in team.owned.items():
        clause = (owner or {}).get("clause")
        player = catalog.get(int(pid))
        if not clause or player is None:
            continue
        ep = predict(player)
        if ep < MIN_POINTS_TO_PROTECT:
            continue
        if clause < CLAUSE_RISK_RATIO * player.price:
            risks.append(
                ClauseRisk(
                    player=player, clause=int(clause), expected_points=ep,
                    suggested_clause=int(player.price * 2),  # blindar a 2x el valor
                )
            )
    risks.sort(key=lambda r: r.expected_points, reverse=True)
    return risks[:5]


def economy_report(client: BiwengerClient, catalog: dict[int, Player] | None = None):
    """Construye el informe de economía completo (chollos, cláusulas, protección)."""
    from bidding.valuation import spendable

    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    my_players = _enrich(client, team.player_ids, catalog, owned=True)
    market = free_market_players(client, catalog)
    # Adjunta la curva de precios para poder analizar tendencias.
    _attach_price_history(client, my_players)
    _attach_price_history(client, market)

    report = build_report(my_players, market, available_budget=max(spendable(team.balance), 0))
    report.clause_targets = clause_opportunities(client, catalog, team.balance)
    report.clause_risks = clause_risks(client, catalog, team)
    return report


def economy_message(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str:
    return economy_report(client, catalog).as_text()


# Umbrales para avisar proactivamente de un chollo EXCEPCIONAL (no de cualquiera). Con la temporada
# 2026-27 dan más o menos los avisos de la 1.0, pero de jugadores que luego hicieron 3,0 puntos por
# partido en vez de 1,8.
ALERT_MIN_EXPECTED = 3.0   # que rinda de verdad, no un suplente barato
ALERT_MIN_VALUE = 3.0      # puntos por millón


def bargain_alerts(client: BiwengerClient, catalog: dict[int, Player] | None = None):
    """Detecta chollos EXCEPCIONALES nuevos del mercado libre. Devuelve (texto, botones)
    para avisar al instante, o (None, None) si no hay nada nuevo. Con dedup (no repite)."""
    from data.db import filter_new_bargains

    catalog = catalog if catalog is not None else client.get_all_players()
    market = free_market_players(client, catalog)

    strong = []
    for p in market:
        ep = predict(p)
        value = ep / (p.price / 1_000_000 or 0.0001)
        if ep >= ALERT_MIN_EXPECTED and value >= ALERT_MIN_VALUE:
            strong.append((p, ep, round(value, 1)))
    strong.sort(key=lambda t: t[2], reverse=True)

    new_ids = set(filter_new_bargains([p.id for p, _, _ in strong]))
    fresh = [(p, ep, v) for p, ep, v in strong if p.id in new_ids][:4]
    if not fresh:
        return None, None

    lines = ["💎 ¡Chollo(s) nuevo(s) en el mercado libre!"]
    buttons = []
    for p, ep, v in fresh:
        lines.append(f"  {p.name} — {_fmt(p.price)}€ · {ep} pts/j · valor {v}")
        buttons.append((f"✅ Fichar {p.name} ({p.price // 1000}k)", f"bid:{p.id}:{p.price}"))
    return "\n".join(lines), buttons


def optimize_squad(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str:
    """La 'jugada completa': mejores swaps (vende X, ficha Z) para mejorar tu equipo
    dentro de tu presupuesto, ordenados por mejora de puntos esperados."""
    from bidding.valuation import spendable

    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    my_players = _enrich(client, team.player_ids, catalog, owned=True)
    market = free_market_players(client, catalog)
    budget = max(spendable(team.balance), 0)
    fixtures_by_team = _safe_team_fixtures(client)

    def fwd(p: Player) -> float:
        """Valor a futuro: puntos esperados ponderados por la racha de calendario."""
        return predict(p) * _run_factor(fixtures_by_team.get(p.team_id or -1, []))

    swaps = []
    for mine in my_players:
        fv_mine = fwd(mine)
        for cand in market:
            if cand.position != mine.position:
                continue
            cost = cand.price - mine.price  # neto: vendes el tuyo y fichas el candidato
            if cost > budget:
                continue
            gain = round(fwd(cand) - fv_mine, 2)
            if gain > 0:
                # ¿La mejora viene sobre todo del calendario? (para explicarlo).
                by_calendar = _run_factor(fixtures_by_team.get(cand.team_id or -1, [])) > \
                    _run_factor(fixtures_by_team.get(mine.team_id or -1, [])) + 0.05
                swaps.append((mine, cand, gain, cost, by_calendar))
    swaps.sort(key=lambda s: s[2], reverse=True)

    if not swaps:
        return "🧮 No veo mejoras claras ahora mismo con tu presupuesto. Tu equipo está bien armado."

    lines = ["🧮 Mejores jugadas para mejorar tu equipo (mirando las próximas jornadas):"]
    used: set[int] = set()
    shown = 0
    for mine, cand, gain, cost, by_calendar in swaps:
        if used & {mine.id, cand.id}:  # ni vender dos veces al mismo ni fichar dos veces al mismo
            continue
        used |= {mine.id, cand.id}
        coste = f"coste {_fmt(cost)}€" if cost > 0 else f"te sobran {_fmt(-cost)}€"
        motivo = " 📅 (mejor calendario)" if by_calendar else ""
        lines.append(f"  📤 Vende {mine.name} → 📥 Ficha {cand.name}: +{gain} pts/j ({coste}){motivo}")
        shown += 1
        if shown >= 3:
            break
    return "\n".join(lines)


def sell_recommendations(client: BiwengerClient, catalog: dict[int, Player] | None = None):
    """Timing de ventas: tus jugadores a los que conviene vender YA — porque su
    precio ha hecho techo o está bajando, y/o les viene una racha de calendario
    dura. Solo recomienda; tú decides con el botón de vender.

    Devuelve una lista de dicts con jugador, motivo y urgencia (para ordenar)."""
    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    my_players = _enrich(client, team.player_ids, catalog, owned=True)
    _attach_price_history(client, my_players)
    fixtures_by_team = _safe_team_fixtures(client)

    recs: list[dict[str, Any]] = []
    for p in my_players:
        trend = analyze_trend(p.price_history)
        run_factor = _run_factor(fixtures_by_team.get(p.team_id or -1, []))
        reasons = []
        urgency = 0.0
        if trend.state == "bajando":
            reasons.append(f"precio bajando ({trend.change_3d_pct:+.1f}% 3d)")
            urgency += 2.0 + abs(trend.change_3d_pct) / 10.0
        elif trend.state == "techo":
            reasons.append("precio en techo (a punto de bajar)")
            urgency += 1.2
        if run_factor < 0.95:  # racha de calendario dura por delante
            reasons.append("racha de partidos difícil")
            urgency += (0.95 - run_factor) * 4.0
        if reasons:
            recs.append({"player": p, "reasons": reasons, "urgency": round(urgency, 2),
                         "trend": trend})
    recs.sort(key=lambda r: r["urgency"], reverse=True)
    return recs


# Urgencia mínima para un aviso proactivo de venta (evita molestar por caídas leves).
SELL_ALERT_MIN_URGENCY = 2.5


def sell_timing_alerts(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str | None:
    """Aviso proactivo (deduplicado) SOLO de ventas urgentes: precio cayendo con
    fuerza. Un único aviso por jugador; se re-permite si vuelve a caer más tarde."""
    from data.db import filter_new_sell_alerts

    recs = [r for r in sell_recommendations(client, catalog)
            if r["urgency"] >= SELL_ALERT_MIN_URGENCY]
    at_risk_ids = [r["player"].id for r in recs]
    new_ids = set(filter_new_sell_alerts(at_risk_ids))
    fresh = [r for r in recs if r["player"].id in new_ids]
    if not fresh:
        return None
    lines = ["⏱️ Ojo, timing de venta — estos pierden valor pronto:"]
    for r in fresh:
        p = r["player"]
        lines.append(f"  {r['trend'].emoji} {p.name} — {_fmt(p.price)}€ · {', '.join(r['reasons'])}")
    lines.append("\nMíralos con /vender si quieres soltarlos con un botón.")
    return "\n".join(lines)


def sell_timing_message(client: BiwengerClient, catalog: dict[int, Player] | None = None):
    """Mensaje + botones de venta para el timing de ventas (comando /vender)."""
    recs = sell_recommendations(client, catalog)
    if not recs:
        return "💚 Nada urgente que vender: tus jugadores aguantan precio y calendario.", None
    lines = ["⏱️ Timing de ventas — plantéate soltar a estos antes de que bajen:"]
    buttons: list[tuple[str, str]] = []
    for r in recs[:5]:
        p = r["player"]
        lines.append(f"  {r['trend'].emoji} {p.name} — {_fmt(p.price)}€ · {', '.join(r['reasons'])}")
        k = p.price // 1000
        buttons.append((f"📤 Vender {p.name} ({k}k)", f"ask:s:{p.id}:{p.price}"))
    lines.append("\n(Vender es reversible hasta el cierre; quítalo del mercado si te arrepientes.)")
    return "\n".join(lines), (buttons or None)


def auto_raise_clauses(client: BiwengerClient, catalog: dict[int, Player], team) -> list[str]:
    """Si la auto-cláusula está activada (/auto; apagada por defecto), sube la cláusula de tus
    cracks vulnerables. Gasta saldo, así que va con límites:

    - como mucho AUTO_CLAUSE_MAX_PER_DAY intentos al día, salgan bien o mal;
    - solo si lo que cuesta cabe en tu saldo menos el colchón (BUDGET_SAFETY_MARGIN);
    - un solo intento por jugador: si sale bien no se vuelve a tocar, y si falla se marca y
      NO se reintenta cada media hora (avisa una vez y la subes tú desde /mercado).
    Si no llega el saldo, no intenta nada ni avisa (se vuelve a mirar en la siguiente pasada).
    """
    from bidding.valuation import spendable
    from data.db import get_setting, set_setting

    if get_setting("auto_clause") != "on":
        return []
    if get_setting(AUTO_CLAUSE_CONSENT_KEY) != "1":
        set_setting("auto_clause", "off")
        return ["🛡️ He apagado la subida de cláusula automática. Hasta ahora se la pedía a Biwenger de una "
                "forma que su web no usa, así que lo normal es que no subiera nada. Ya está arreglado y "
                "desde ahora sí gasta saldo: vuelve a encenderla tú en /auto si la quieres."]
    today = datetime.now(MADRID).date().isoformat()
    day, _, count = (get_setting(AUTO_CLAUSE_DAY_KEY) or "").partition(":")
    attempts = int(count) if day == today and count.isdigit() else 0
    available = spendable(team.balance)
    messages = []
    for r in clause_risks(client, catalog, team):
        marker = f"autoclause_{r.player.id}"
        done = get_setting(marker)  # ya subida, o falló antes: no se repite
        if done and not (done == "simulated" and not settings.dry_run):
            continue
        if attempts >= settings.auto_clause_max_per_day:
            logger.info("Auto-cláusula: tope diario alcanzado (%s)", attempts)
            break
        try:
            cost = client.clause_raise_cost(r.player.id, r.suggested_clause, team)
        except ValueError as exc:
            logger.info("Auto-cláusula: no subo la de %s (%s)", r.player.id, exc)
            continue
        if cost > available:
            logger.info("Auto-cláusula: no subo la de %s, no cabe en el saldo menos el colchón", r.player.id)
            continue
        attempts += 1
        set_setting(AUTO_CLAUSE_DAY_KEY, f"{today}:{attempts}")  # cuenta antes de intentar
        try:
            client.raise_clause(r.player.id, r.suggested_clause, max_cost=cost)
        except Exception as exc:  # noqa: BLE001
            set_setting(marker, "failed")
            logger.warning("Auto-cláusula: falló la subida de %s (%s)", r.player.id, describe_error(exc))
            messages.append(
                f"⚠️ No pude subir la cláusula de {r.player.name}: {explain_error(exc)}. "
                f"No lo reintentaré solo; súbela tú desde /mercado si quieres."
            )
            continue
        set_setting(marker, "simulated" if settings.dry_run else "done")
        available -= cost
        if settings.dry_run:
            messages.append(f"🧪 MODO PRUEBA: subiría la cláusula de {r.player.name} a "
                            f"{_fmt(r.suggested_clause)}€ por {_fmt(cost)}€, pero no he tocado nada.")
            continue
        messages.append(
            f"🛡️ He subido la cláusula de {r.player.name} a {_fmt(r.suggested_clause)}€ "
            f"por {_fmt(cost)}€ (estaba baja y podían robártelo)."
        )
    return messages
