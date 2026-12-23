"""La jornada: quiniela, predicciones guardadas, aprendizaje y resumen."""
from __future__ import annotations

import logging
import time
from dataclasses import replace

from core.client import BiwengerClient
from core.models import Player, RoundRow
from core.parsers import first_kickoff, fixtures_from_rounds, ref_id, round_fixtures
from core.services.squad import _enrich, free_market_players
from core.session import rate_limited

logger = logging.getLogger(__name__)

# Los jugadores de los que se piden los puntos reales en cada pasada (una petición por jugador) y la
# pausa entre peticiones, para no acribillar a Biwenger. Lo que quede, en la siguiente.
ACTUALS_PER_RUN = 60
ACTUALS_PAUSE = 1.0

LAST_SUMMARY_KEY = "last_summary_round"


def quiniela_message(client: BiwengerClient) -> str:
    """Pronóstico 1X2 de la jornada que viene. Con una en juego es el de la siguiente: al empezar,
    Biwenger quita la dificultad de los partidos y saldría una X en todos."""
    from quiniela.predictor import quiniela  # import local para evitar ciclos

    rnd = client.get_coming_round()
    fixtures = [f for f in round_fixtures(rnd) if f.home_difficulty is not None and f.away_difficulty is not None]
    if not rnd or not fixtures:
        return "🎯 Biwenger aún no ha dado la dificultad de los próximos partidos: sin ella no hay pronóstico."
    save_quiniela_for_round(client, rnd)

    lines = [f"🎯 Pronóstico de la {rnd.get('name') or 'jornada'} (1 = local, X = empate, 2 = visitante):", ""]
    for p in quiniela(fixtures):
        lines.append(f"  {p.pick}  {p.fixture.home} vs {p.fixture.away}  {p.confidence_emoji}")
    lines.append("\n🟢 alta confianza · 🟡 media · 🔴 ajustado (arriesgado)")
    return "\n".join(lines)


def save_quiniela_for_round(client: BiwengerClient, rnd: dict | None = None) -> int:
    """Guarda el pronóstico de los partidos que aún no han empezado, para contar luego los aciertos.
    Lo ya empezado no se toca: con el partido en marcha no vale pronosticar."""
    from data.db import save_quiniela
    from quiniela.predictor import quiniela

    rnd = rnd or client.get_coming_round()
    round_id, now = ref_id(rnd), time.time()
    upcoming = [f for f in round_fixtures(rnd)
                if f.date > now and f.home_difficulty is not None and f.away_difficulty is not None]
    if not round_id or not upcoming:
        return 0
    save_quiniela(round_id, [(p.fixture.home, p.fixture.away, p.pick) for p in quiniela(upcoming)])
    return len(upcoming)


def save_predictions_for_round(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> int:
    """Guarda lo que se espera de cada jugador (tu plantilla y el mercado libre) en la jornada que
    viene, para compararlo luego con lo real. Hasta que empieza se va actualizando; después, no."""
    from data.db import save_predictions
    from lineup.predictor import base_per_game, play_chance, predict

    active = client.get_active_round() or {}
    if not active.get("id") or first_kickoff(active) <= time.time():
        return 0
    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    games = fixtures_from_rounds([active], {}, 1)
    players = [replace(p, fixture_difficulty=games[p.team_id][0].difficulty)
               for p in _enrich(client, team.player_ids, catalog, owned=True) + free_market_players(client, catalog)
               if p.team_id in games]
    rows = {p.id: {
        "player_id": p.id,
        "base": base_per_game(p),
        "difficulty": p.fixture_difficulty,
        "chance": 0.0 if p.is_injured_or_suspended else play_chance(p),
        "predicted": predict(p),
        # La cuenta sencilla con la que se compara: su media de la temporada, y 0 si es baja.
        "reference": 0.0 if p.is_injured_or_suspended else (
            p.season_points / p.games_played if p.games_played else None),
    } for p in players}
    return save_predictions(active["id"], list(rows.values()))


def record_round_points(client: BiwengerClient, limit: int = ACTUALS_PER_RUN,
                        pause: float = ACTUALS_PAUSE) -> int:
    """Rellena los puntos reales de las predicciones de jornadas ya terminadas. Un jugador se pide
    una sola vez para todas sus jornadas. Devuelve cuántas predicciones ha completado."""
    from data.db import pending_actuals, record_actuals

    finished = {part for r in client.get_league_rounds() if r.finished for part in r.part_ids}
    waiting = {pid: rounds & finished for pid, rounds in pending_actuals().items() if rounds & finished}
    done = 0
    for n, (player_id, rounds) in enumerate(sorted(waiting.items())):
        if n >= limit:
            logger.info("Quedan %s jugadores por mirar; sigo en la próxima pasada", len(waiting) - n)
            break
        if n:
            time.sleep(pause)
        try:
            _name, by_round = client.get_player_rounds(player_id)
        except Exception as exc:  # noqa: BLE001 - uno que falle no para a los demás
            logger.warning("Sin los puntos de %s: %s", player_id, type(exc).__name__)
            if rate_limited(exc):
                break  # lo que falte, en la próxima pasada
            continue
        for round_id in rounds:
            # Si no aparece es que su equipo no jugó: no hay nada que comparar. Si no jugó él, un 0.
            played = (by_round[round_id] or 0) if round_id in by_round else None
            done += record_actuals(round_id, {player_id: played})
    return done


def learn_from_round(client: BiwengerClient) -> str | None:
    """Apunta los puntos reales de lo que se predijo y recalibra el predictor. Devuelve un texto si
    ha cambiado algo; None si todo sigue igual o aún no hay datos."""
    from learning.tuner import retune

    if not record_round_points(client):
        return None
    result = retune()
    if not result or not result["changed"]:
        return None
    if not result["adopted"]:
        return "🧠 Mis ajustes ya no mejoraban la predicción: vuelvo a los valores de serie."
    return (f"🧠 He ajustado mis predicciones con {result['samples']} datos: sensibilidad al rival "
            f"{result['sensitivity']} y calibración {result['calib']}. En jornadas que no había visto, "
            f"el error medio baja de {result['error_before']} a {result['error_after']} puntos.")


# ---------------------------------------------------------------------- #
# Resumen de la jornada
# ---------------------------------------------------------------------- #
def pending_summary(client: BiwengerClient) -> int | None:
    """La última jornada terminada si aún no te he mandado su resumen; None si no hay nada nuevo."""
    from data.db import get_setting

    round_id = client.get_recent_round_id()
    if not round_id or get_setting(LAST_SUMMARY_KEY) == str(round_id):
        return None
    return round_id if client.get_round_table(round_id) else None


def mark_summary_sent(round_id: int) -> None:
    from data.db import set_setting
    set_setting(LAST_SUMMARY_KEY, str(round_id))


def postmatch_message(client: BiwengerClient, round_id: int | None = None) -> str:
    """Resumen de la última jornada: tus puntos oficiales y tu puesto, tus jugadores, el capitán, el
    ariete, lo que se esperaba y la quiniela."""
    round_id = round_id or client.get_recent_round_id()
    if not round_id:
        return "Aún no hay ninguna jornada terminada."
    info = client.get_round_info(round_id)
    title = (info.name if info else "") or "la jornada"
    table = client.get_round_table(round_id)
    me = next((row for row in table if row.me), None)
    if me is None:
        return f"📊 {title}: Biwenger aún no ha repartido los puntos. Te lo cuento cuando estén."

    lines = [f"📊 {title} — {me.points} puntos"]
    lines.append(_position(table, me))
    if me.lineup is None:
        lines.append("\nNo tenías alineación puesta en esta jornada.")
    elif not me.counted:
        lines.append("\n⚠️ Biwenger no dio por buena tu alineación en esta jornada.")
    results: list[dict] = []
    details: dict[int, dict] = {}
    try:
        results, details = client.get_round_details(round_id)
    except Exception as exc:  # noqa: BLE001 - sin los goles y resultados, el resto sigue valiendo
        logger.warning("Resumen: sin los partidos de la jornada (%s)", type(exc).__name__)
    if me.lineup:
        lines += _players_summary(client, round_id, me, details)
    lines += _quiniela_summary(info.part_ids if info else (round_id,), results)
    return "\n".join(lines)


def _position(table: list[RoundRow], me: RoundRow) -> str:
    place = 1 + sum(row.points > me.points for row in table)
    text = f"🏅 {place}.º de {len(table)} en la jornada"
    best = table[0]
    if place > 1:
        text += f" · ganó {best.name} con {best.points}"
    return text


def _players_summary(client: BiwengerClient, round_id: int, me: RoundRow, details: dict[int, dict]) -> list[str]:
    """Tus once: el mejor, el peor, los que no jugaron, el capitán, el ariete y lo que se esperaba."""
    from data.db import round_predictions

    lineup = me.lineup
    if lineup is None:
        return []
    points = client.get_round_player_points(round_id, lineup.player_ids)
    scored = {pid: d for pid, d in points.items() if d["points"] is not None}
    if not scored:
        return []
    name = {pid: d["name"] for pid, d in points.items()}
    pts = {pid: int(d["points"]) for pid, d in scored.items()}
    expected = round_predictions(round_id)
    natural = sum(pts.values())
    for pid in pts:  # fuera de su posición da otros puntos
        pts[pid] = int((details.get(pid) or {}).get("alt", {}).get(lineup.line_of(pid), pts[pid]))
    best, worst = max(pts, key=lambda pid: pts[pid]), min(pts, key=lambda pid: pts[pid])
    lines = [f"\n⭐ El mejor: {name[best]} ({pts[best]} pts)", f"😴 El que menos: {name[worst]} ({pts[worst]} pts)"]
    absent = [name[pid] for pid in points if pid not in scored]
    if absent:
        lines.append(f"🪑 No jugaron: {', '.join(absent)}")
    captain = lineup.captain_id
    if captain in pts:
        verdict = "✅ la mejor elección" if captain == best else f"el mejor habría sido {name[best]}"
        lines.append(f"🎖️ Capitán: {name[captain]} ({pts[captain]} × 2 = {pts[captain] * 2}) — {verdict}")
    elif captain in name:
        lines.append(f"🎖️ Capitán: {name[captain]}, que no jugó")
    if lineup.striker_id in name and details:
        goals = (details.get(lineup.striker_id) or {}).get("goals", 0)
        lines.append(f"🎯 Ariete: {name[lineup.striker_id]} — "
                     + ("marcó y sumó 3 más" if goals else "no marcó"))
    unread = len(lineup.player_ids) - len(points)
    if unread:
        lines.append(f"⚠️ Biwenger no me ha dado los puntos de {unread} de tus titulares")
    elif all(pid in expected for pid in lineup.player_ids):
        lines.append(f"🔮 Sin contar esos extras, esperaba {sum(expected[p] for p in lineup.player_ids):.0f} "
                     f"puntos de tus titulares e hicieron {natural}")
    return lines


def _quiniela_summary(part_ids: tuple[int, ...], results: list[dict]) -> list[str]:
    """Los aciertos. Cada parte de la jornada tuvo su pronóstico: vale el último de cada partido."""
    from data.db import load_quiniela

    saved: dict[str, str] = {}
    for part in part_ids:
        saved.update(load_quiniela(part))
    played = [r for r in results if f"{r['home']}|{r['away']}" in saved]
    if not played:
        return []
    hits = sum(saved[f"{r['home']}|{r['away']}"] == r["pick"] for r in played)
    return [f"🎯 Quiniela: {hits} aciertos de {len(played)}"]
