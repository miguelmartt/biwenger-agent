"""Calendario: la dificultad de los próximos partidos y cuánto cambia el valor de un jugador."""
from __future__ import annotations

import logging

from core.client import BiwengerClient
from core.models import Player
from core.services.squad import _enrich

logger = logging.getLogger(__name__)

# Cuánto pesa la racha de calendario (varias jornadas) en el valor a futuro de un
# jugador para el optimizador. Más suave que la sensibilidad de una sola jornada.
RUN_SENSITIVITY = 0.4


def _difficulty_emoji(diff: float | None) -> str:
    """Semáforo de dificultad de un partido (menor = más fácil)."""
    if diff is None:
        return "⚪"
    if diff < 40:
        return "🟢"
    if diff <= 60:
        return "🟡"
    return "🔴"


def _run_rating(fixtures) -> float | None:
    """Dificultad media de una racha de partidos (ignora los sin dato)."""
    vals = [f.difficulty for f in fixtures if f.difficulty is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def _run_factor(fixtures, sensitivity: float = RUN_SENSITIVITY) -> float:
    """Multiplicador de valor a futuro según la racha de calendario: >1 si vienen
    partidos fáciles, <1 si vienen difíciles. Neutro (1.0) si no hay datos."""
    rating = _run_rating(fixtures)
    if rating is None:
        return 1.0
    return round(1.0 + (50.0 - rating) / 100.0 * sensitivity, 3)


def _safe_team_fixtures(client: BiwengerClient, weeks: int = 5) -> dict:
    """Calendario multi-jornada tolerante a fallos (para no romper el optimizador
    si Biwenger aún no ha publicado próximas jornadas)."""
    try:
        return client.get_team_fixtures(weeks)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Sin calendario multi-jornada (%s); optimizo solo a 1 jornada.", exc)
        return {}


def fixture_calendar_message(client: BiwengerClient, weeks: int = 5,
                             catalog: dict[int, Player] | None = None) -> str:
    """Planificador de calendario: para tu plantilla, la dificultad de las próximas
    `weeks` jornadas. Separa rachas fáciles (aprovecha / capitanea) de rachas duras
    (rota o valora vender antes de que baje). Todo con datos internos de Biwenger."""
    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    my_players = _enrich(client, team.player_ids, catalog, owned=True)
    fixtures_by_team = client.get_team_fixtures(weeks)

    rows = []  # (player, run_fixtures, rating)
    for p in my_players:
        run = fixtures_by_team.get(p.team_id or -1, [])
        if not run:
            continue
        rows.append((p, run, _run_rating(run)))

    if not rows:
        return ("📅 Aún no hay calendario de próximas jornadas disponible "
                "(Biwenger lo publica cuando se acerca la jornada).")

    # Rachas con dato de dificultad, ordenadas de más fácil a más difícil.
    rated = [r for r in rows if r[2] is not None]
    rated.sort(key=lambda r: r[2])

    def _line(p, run, rating):
        emojis = "".join(_difficulty_emoji(f.difficulty) for f in run)
        media = f"dif. media {rating}" if rating is not None else "sin dato"
        return f"  {p.name} ({p.position.label}) {emojis}  ({media})"

    lines = [f"📅 Calendario — próximas {weeks} jornadas de tu equipo:", ""]

    faciles = [r for r in rated if r[2] is not None and r[2] < 45][:5]
    duras = [r for r in rated if r[2] is not None and r[2] > 58][-5:]

    if faciles:
        lines.append("✅ Racha fácil (aprovéchalos / candidatos a capitán):")
        for p, run, rating in faciles:
            lines.append(_line(p, run, rating))
        lines.append("")
    if duras:
        lines.append("⚠️ Racha dura (ojo: rota, o valora vender antes de que baje):")
        for p, run, rating in reversed(duras):
            lines.append(_line(p, run, rating))
        lines.append("")

    if not faciles and not duras:
        lines.append("Sin rachas extremas: tu calendario es equilibrado. Detalle:")
        for p, run, rating in rated[:8]:
            lines.append(_line(p, run, rating))
        lines.append("")

    lines.append("🟢 fácil · 🟡 media · 🔴 difícil · ⚪ sin dato")
    return "\n".join(lines).rstrip()
