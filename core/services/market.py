"""El dinero: informe de economía, chollos, cláusulas, ventas y cambios de plantilla."""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from config.settings import settings
from core.client import BiwengerClient
from core.models import Player
from core.redact import describe_error, redact
from core.services.fixtures import _run_factor, _safe_team_fixtures
from core.services.rivals import MIN_POINTS_TO_PROTECT
from core.services.squad import _attach_price_history, _enrich, _fmt, free_market_players
from economy.analyzer import ClauseRisk, ClauseTarget, build_report
from economy.trends import analyze_trend
from lineup.predictor import predict

logger = logging.getLogger(__name__)

# Cláusula por debajo de este múltiplo del precio de mercado = jugador vulnerable.
CLAUSE_RISK_RATIO = 1.4

# Contador de subidas de cláusula automáticas del día ("AAAA-MM-DD:n", en la tabla config).
AUTO_CLAUSE_DAY_KEY = "autoclause_day"

MADRID = ZoneInfo("Europe/Madrid")


def clause_opportunities(
    client: BiwengerClient, catalog: dict[int, Player], budget: int, max_items: int = 5
) -> list[ClauseTarget]:
    """Cláusulas de jugadores de rivales que puedes pagar y rinden bien.

    Solo RECOMENDACIÓN: nunca paga nada. el usuario decide. (Permitido tocar
    cláusulas de compañeros; distinto de la regla de no fichar lo que venden.)
    Solo entra lo que cabe en tu saldo menos el colchón (lo mismo que se exige al pagarla).
    """
    from bidding.valuation import spendable

    can_spend = spendable(budget)
    targets: list[ClauseTarget] = []
    for manager in client.get_league_managers():
        try:
            clauses = client.get_manager_clauses(manager["id"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("No pude leer la plantilla de %s: %s", manager["name"], exc)
            continue
        for pid, info in clauses.items():
            clause = info.get("clause")
            if not clause or clause > can_spend:  # solo lo que puedes pagar ya, sin tocar el colchón
                continue
            player = catalog.get(pid)
            if player is None:
                continue
            ep = predict(player)
            if ep <= 0:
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
    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    my_players = _enrich(client, team.player_ids, catalog, owned=True)
    market = free_market_players(client, catalog)
    # Adjunta la curva de precios para poder analizar tendencias.
    _attach_price_history(client, my_players)
    _attach_price_history(client, market)

    report = build_report(my_players, market, available_budget=team.balance)
    report.clause_targets = clause_opportunities(client, catalog, team.balance)
    report.clause_risks = clause_risks(client, catalog, team)
    return report


def economy_message(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str:
    return economy_report(client, catalog).as_text()

# Umbrales para avisar proactivamente de un chollo EXCEPCIONAL (no de cualquiera).
ALERT_MIN_EXPECTED = 3.0   # que rinda de verdad, no un suplente barato

ALERT_MIN_VALUE = 5.0      # buena relación puntos/precio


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
    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    my_players = _enrich(client, team.player_ids, catalog, owned=True)
    market = free_market_players(client, catalog)
    budget = team.balance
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
    seen_out = set()
    shown = 0
    for mine, cand, gain, cost, by_calendar in swaps:
        if mine.id in seen_out:  # no repetir el mismo jugador a vender
            continue
        seen_out.add(mine.id)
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

    recs = []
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
    cracks vulnerables. Gasta saldo con un endpoint aún no confirmado (raise_clause, respeta
    DRY_RUN), así que va con límites:

    - como mucho AUTO_CLAUSE_MAX_PER_DAY intentos al día, salgan bien o mal;
    - solo si la subida cabe en tu saldo menos el colchón (BUDGET_SAFETY_MARGIN). Como no
      sabemos cuánto cobra Biwenger exactamente, se cuenta como coste la subida entera;
    - un solo intento por jugador: si sale bien no se vuelve a tocar, y si falla se marca y
      NO se reintenta cada media hora (avisa una vez y la subes tú desde /mercado).
    Si no llega el saldo, no intenta nada ni avisa (se vuelve a mirar en la siguiente pasada).
    """
    from bidding.valuation import spendable
    from data.db import get_setting, set_setting

    if get_setting("auto_clause") != "on":
        return []
    today = datetime.now(MADRID).date().isoformat()
    day, _, count = (get_setting(AUTO_CLAUSE_DAY_KEY) or "").partition(":")
    attempts = int(count) if day == today and count.isdigit() else 0
    available = spendable(team.balance)
    messages = []
    for r in clause_risks(client, catalog, team):
        marker = f"autoclause_{r.player.id}"
        if get_setting(marker):  # ya subida, o falló antes: no se repite
            continue
        if attempts >= settings.auto_clause_max_per_day:
            logger.info("Auto-cláusula: tope diario alcanzado (%s)", attempts)
            break
        cost = max(r.suggested_clause - r.clause, 0)
        if cost > available:
            logger.info("Auto-cláusula: no subo la de %s, no cabe en el saldo menos el colchón", r.player.id)
            continue
        attempts += 1
        set_setting(AUTO_CLAUSE_DAY_KEY, f"{today}:{attempts}")  # cuenta antes de intentar
        try:
            client.raise_clause(r.player.id, r.suggested_clause)
        except Exception as exc:  # noqa: BLE001
            set_setting(marker, "failed")
            logger.warning("Auto-cláusula: falló la subida de %s (%s)", r.player.id, describe_error(exc))
            messages.append(
                f"⚠️ No pude subir la cláusula de {r.player.name}: {redact(str(exc))}. "
                f"No lo reintentaré solo; súbela tú desde /mercado si quieres."
            )
            continue
        set_setting(marker, "done")
        available -= cost
        messages.append(
            f"🛡️ He subido la cláusula de {r.player.name} a {_fmt(r.suggested_clause)}€ "
            f"(estaba baja y podían robártelo)."
        )
    return messages
