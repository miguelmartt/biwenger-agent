"""La jornada: quiniela, predicciones guardadas, aprendizaje y resumen."""
from __future__ import annotations

import logging

from core.client import BiwengerClient
from core.models import Player
from core.services.squad import _enrich, free_market_players

logger = logging.getLogger(__name__)


def quiniela_message(client: BiwengerClient) -> str:
    """Pronóstico 1X2 de todos los partidos de la jornada (y lo guarda para evaluarlo)."""
    from quiniela.predictor import quiniela  # import local para evitar ciclos
    from data.db import save_quiniela

    fixtures = client.get_round_fixtures()
    if not fixtures:
        return "No hay partidos de jornada disponibles ahora mismo."

    preds = quiniela(fixtures)
    # Guardamos el pronóstico de esta jornada para el resumen post-jornada.
    round_id = client.get_current_round_id()
    if round_id:
        save_quiniela(round_id, [(p.fixture.home, p.fixture.away, p.pick) for p in preds])

    lines = ["🎯 Pronóstico de la jornada (1 = local, X = empate, 2 = visitante):", ""]
    for p in preds:
        lines.append(f"  {p.pick}  {p.fixture.home} vs {p.fixture.away}  {p.confidence_emoji}")
    lines.append("\n🟢 alta confianza · 🟡 media · 🔴 ajustado (arriesgado)")
    return "\n".join(lines)


def save_predictions_for_round(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> int:
    """Guarda las predicciones de esta jornada (plantilla + mercado libre) para
    poder compararlas luego con lo real y que el bot aprenda."""
    from data.db import save_predictions
    from lineup.predictor import base_per_game, predict

    catalog = catalog if catalog is not None else client.get_all_players()
    round_id = client.get_current_round_id()
    if not round_id:
        return 0

    team = client.get_my_team()
    players = _enrich(client, team.player_ids, catalog, owned=True) + free_market_players(client, catalog)
    seen, rows = set(), []
    for p in players:
        if p.id in seen:
            continue
        seen.add(p.id)
        rows.append({
            "player_id": p.id,
            "base": base_per_game(p),
            "difficulty": p.fixture_difficulty,
            "starter_rate": p.starter_rate,
            "predicted": predict(p),
        })
    return save_predictions(round_id, rows)


def learn_from_round(client: BiwengerClient) -> str | None:
    """Registra los puntos reales de la última jornada y recalibra el predictor.
    Devuelve un texto-resumen del aprendizaje, o None si aún no hay datos."""
    from data.db import record_actuals
    from learning.tuner import retune

    round_id = client.get_recent_round_id()
    if not round_id:
        return None
    # Puntos reales de los jugadores de los que teníamos predicción.
    from data.db import get_session, PredictionLog
    with get_session() as s:
        pids = [int(r.player_id) for r in s.query(PredictionLog).filter_by(round_id=str(round_id)).all()]
    if pids:
        points = client.get_round_player_points(round_id, pids)
        record_actuals(round_id, {pid: d.get("points") for pid, d in points.items() if d.get("points") is not None})

    result = retune()
    if not result:
        return None
    return (
        f"🧠 He aprendido de la jornada: con {result['samples']} datos, ajusté la sensibilidad "
        f"a la dificultad a {result['sensitivity']} y la calibración a {result['calib']}. "
        f"Error medio {result['mae_before']} → {result['mae_after']} pts."
    )


def postmatch_message(client: BiwengerClient) -> str:
    """Resumen de la jornada: puntos de tu equipo, MVP, capitán y acierto de quiniela."""
    from data.db import load_quiniela

    round_id = client.get_recent_round_id()
    if not round_id:
        return "Aún no hay datos de jornada."

    team = client.get_my_team()
    starters = team.lineup.player_ids if team.lineup else team.player_ids
    captain_id = team.lineup.captain_id if team.lineup else None
    points = client.get_round_player_points(round_id, starters)

    # Solo cuentan los que jugaron (puntos no nulos).
    scored = {pid: d for pid, d in points.items() if d.get("points") is not None}
    if not scored:
        return "📊 La jornada aún no ha terminado (o no hay puntos todavía). Te lo cuento cuando cierre."

    def pts(pid):
        return scored.get(pid, {}).get("points", 0) or 0

    total = sum(pts(pid) for pid in scored)
    if captain_id in scored:
        total += pts(captain_id)  # el capitán dobla

    best = max(scored, key=pts)
    worst = min(scored, key=pts)

    lines = [f"📊 Resumen de la jornada — {total} puntos"]
    lines.append(f"\n⭐ MVP: {scored[best]['name']} ({pts(best)} pts)")
    lines.append(f"😴 El que menos: {scored[worst]['name']} ({pts(worst)} pts)")
    if captain_id and captain_id in scored:
        cap = scored[captain_id]
        good = "✅ buena elección" if captain_id == best else "🤔 mejorable"
        lines.append(f"🎖️ Capitán: {cap['name']} ({pts(captain_id)} pts x2 = {pts(captain_id) * 2}) — {good}")

    # Acierto de quiniela (si la habíamos guardado).
    saved = load_quiniela(round_id)
    results = client.get_round_results(round_id)
    if saved and results:
        hits = sum(1 for r in results if saved.get(f"{r['home']}|{r['away']}") == r["pick"])
        lines.append(f"\n🎯 Quiniela: {hits}/{len(results)} aciertos")

    return "\n".join(lines)
