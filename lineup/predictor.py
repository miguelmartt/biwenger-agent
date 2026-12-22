"""Los puntos que se esperan de cada jugador en la próxima jornada.

    esperados = lo que hace cuando juega × probabilidad de que juegue × rival × calibración

- Lo que hace cuando juega: su media de la temporada, acercada a lo que suele hacer un jugador de su
  posición y su precio. Con pocos partidos pesa más lo segundo; con muchos, su media. Fijarse solo
  en las últimas jornadas acierta menos: una «racha» es casi toda casualidad.
- Probabilidad de jugar: cuántos de los últimos partidos de su equipo ha jugado, sin contar los que
  se perdió por lesión o sanción. La duda la deja en la mitad.
- Rival: la dificultad que calcula Biwenger (0-100, 50 = normal).
- Calibración: lo que el bot aprende de sus propios fallos, si de verdad mejora (learning/tuner.py).

Los números de aquí salen de medirlo con la temporada 2026-27 (tools/backtest.py).
"""
from __future__ import annotations

import math

from core.models import Player, Position

# Nº de jornadas de una temporada de LaLiga: convierte los puntos del año pasado en una media por
# jornada, que es lo único que hay cuando empieza la liga.
SEASON_GAMES = 38
# Cuánto pesa la dificultad: un rival facilísimo (0) multiplica por 1,3 y uno durísimo (100) por 0,7.
FIXTURE_SENSITIVITY = 0.6
# Cuántos partidos «vale» lo que se espera por posición y precio frente a la media del jugador.
PRIOR_GAMES = 10
# Probabilidad de jugar: ni el que nunca juega se queda en cero ni el fijo llega a uno.
PLAY_FLOOR, PLAY_SLOPE = 0.20, 0.75
DOUBT_FACTOR = 0.5
# Cada punto esperado de un defensa, un medio o un delantero vale tanto en probabilidad de marcar.
GOALS_PER_POINT = {Position.DEFENDER: 0.011, Position.MIDFIELDER: 0.016, Position.FORWARD: 0.036}
# Para saber qué suele puntuar un precio hacen falta jugadores suficientes que ya hayan jugado algo.
PRIOR_MIN_PLAYERS, PRIOR_MIN_GAMES = 12, 3


def _season(player: Player) -> tuple[float, int]:
    """(puntos, partidos jugados) de esta temporada."""
    if player.games_played:
        return float(player.season_points), player.games_played
    return float(sum(player.fitness)), len(player.fitness)


def base_per_game(player: Player) -> float:
    """Los puntos que se esperan de él en un partido que juegue, contra un rival normal."""
    total, games = _season(player)
    if player.prior_points is not None:
        return (total + PRIOR_GAMES * player.prior_points) / (games + PRIOR_GAMES)
    if games:
        return total / games
    return player.points_last_season / SEASON_GAMES


def play_chance(player: Player) -> float:
    """Probabilidad de que juegue (0-1), sin mirar si está lesionado."""
    if not _season(player)[1] and player.prior_points is None:
        chance = 1.0  # empieza la liga: la media del año pasado ya cuenta los partidos que no jugó
    else:
        chance = PLAY_FLOOR + PLAY_SLOPE * max(0.0, min(1.0, player.starter_rate))
    return chance * (DOUBT_FACTOR if player.is_doubtful else 1.0)


def attach_priors(players: list[Player]) -> None:
    """Pone a cada jugador lo que suele puntuar esta temporada uno de su posición y su precio
    (`prior_points`): una recta sobre el logaritmo del precio, con más peso para quien más ha
    jugado. Si aún no hay partidos suficientes, lo deja en None."""
    for position in Position:
        group = [p for p in players if p.position == position and p.price > 0]
        sample = [(math.log(p.price), p.season_points / p.games_played, p.games_played)
                  for p in group if p.games_played >= PRIOR_MIN_GAMES]
        if len(sample) < PRIOR_MIN_PLAYERS:
            continue
        weight = sum(w for _, _, w in sample)
        mean_x = sum(x * w for x, _, w in sample) / weight
        mean_y = sum(y * w for _, y, w in sample) / weight
        spread = sum(w * (x - mean_x) ** 2 for x, _, w in sample)
        slope = sum(w * (x - mean_x) * (y - mean_y) for x, y, w in sample) / spread if spread else 0.0
        for p in group:
            p.prior_points = max(mean_y + max(slope, 0.0) * (math.log(p.price) - mean_x), 0.0)


def fixture_factor(difficulty: float | None, sensitivity: float) -> float:
    """Multiplicador según lo fácil o difícil que es el próximo partido."""
    return 1.0 if difficulty is None else 1.0 + (50.0 - difficulty) / 100.0 * sensitivity


def expected_points(base: float, chance: float, difficulty: float | None,
                    sensitivity: float = FIXTURE_SENSITIVITY, calib: float = 1.0) -> float:
    """La fórmula, con los ingredientes sueltos: así se puede recalcular una predicción vieja."""
    return max(base * chance * fixture_factor(difficulty, sensitivity) * calib, 0.0)


def _tuned_params() -> tuple[float, float]:
    """(sensibilidad al rival, calibración) que el bot ha aprendido, o los valores de serie."""
    try:
        from data.db import get_setting
        return (float(get_setting("fixture_sensitivity") or FIXTURE_SENSITIVITY),
                float(get_setting("calib_factor") or 1.0))
    except Exception:  # noqa: BLE001
        return FIXTURE_SENSITIVITY, 1.0


def predict(player: Player, params: tuple[float, float] | None = None) -> float:
    """Puntos esperados de un jugador en la próxima jornada; 0 si no está disponible."""
    if player.is_injured_or_suspended:
        return 0.0
    return round(expected_points(base_per_game(player), play_chance(player),
                                 player.fixture_difficulty, *(params or _tuned_params())), 2)


def goal_chance(player: Player, expected: float) -> float:
    """Probabilidad de que marque al menos un gol, según su posición y sus puntos esperados."""
    return min(GOALS_PER_POINT.get(player.position, 0.0) * expected, 0.6)


def predict_all(players: list[Player]) -> dict[int, float]:
    params = _tuned_params()  # se leen de la base de datos: una vez para todos
    return {p.id: predict(p, params) for p in players}
