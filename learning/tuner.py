"""Autocalibración del predictor: medir cuánto acierta y ajustarlo solo si de verdad mejora.

Cada jornada se guarda lo que se esperaba de cada jugador y, cuando termina, lo que hizo. Con eso se
prueban dos ajustes: cuánto pesa la dificultad del rival (`fixture_sensitivity`) y una corrección
general por si se espera de más o de menos (`calib_factor`).

Ajustar mirando las mismas jornadas con las que luego se mide siempre parece una mejora. Por eso cada
ajuste se pone a prueba en jornadas que no había visto: se calcula con las anteriores y se mide en la
siguiente. Si así no gana a los valores de serie, no se usa.

El error es el error típico (la raíz de la media de los errores al cuadrado), en puntos por jugador.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from math import sqrt

from data.db import get_setting, get_training_data, set_setting
from lineup.predictor import FIXTURE_SENSITIVITY, expected_points

logger = logging.getLogger(__name__)

SENSITIVITIES = [0.0, 0.3, 0.6, 0.9, 1.2]
CALIB_RANGE = (0.8, 1.2)
DEFAULTS = (FIXTURE_SENSITIVITY, 1.0)
WARMUP_ROUNDS = 3   # jornadas que se necesitan para calcular el primer ajuste
MIN_ROUNDS = 6      # jornadas que hacen falta para fiarse de la comparación
MIN_GAIN = 0.005    # mejora mínima del error (0,5 %) para cambiar algo


@dataclass
class Evaluation:
    """Lo que ha acertado el predictor hasta ahora."""
    samples: int
    rounds: int
    error: float                    # de lo que se dijo de verdad en su momento
    reference: float | None         # con la media de la temporada de cada jugador, en los mismos casos
    error_same: float | None        # el del agente en esos mismos casos
    default_unseen: float | None    # con los valores de serie, en las jornadas de prueba
    tuned_unseen: float | None      # con el ajuste calculado solo con las jornadas anteriores


def _error(pairs: list[tuple[float, float]]) -> float:
    return sqrt(sum((predicted - actual) ** 2 for predicted, actual in pairs) / len(pairs))


def _with(row, params: tuple[float, float]) -> tuple[float, float]:
    return expected_points(row.base, row.chance, row.difficulty, *params), row.actual


def _fit(rows) -> tuple[float, float]:
    """La sensibilidad y la calibración que menos error dejan en `rows`."""
    best, best_error = DEFAULTS, _error([_with(r, DEFAULTS) for r in rows])
    for sensitivity in SENSITIVITIES:
        predicted = [_with(r, (sensitivity, 1.0))[0] for r in rows]
        squares = sum(p * p for p in predicted)
        calib = sum(p * r.actual for p, r in zip(predicted, rows, strict=True)) / squares if squares else 1.0
        calib = round(max(CALIB_RANGE[0], min(CALIB_RANGE[1], calib)), 3)
        error = _error([_with(r, (sensitivity, calib)) for r in rows])
        if error < best_error:
            best, best_error = (sensitivity, calib), error
    return best


def evaluate(rows=None) -> Evaluation | None:
    """Mide las predicciones guardadas. None si aún no hay ninguna con sus puntos."""
    rows = rows if rows is not None else get_training_data()
    if not rows:
        return None
    rounds: dict[str, list] = {}
    for row in rows:
        rounds.setdefault(row.round_id, []).append(row)
    order = list(rounds.values())
    default, tuned = [], []
    for index in range(WARMUP_ROUNDS, len(order)):
        params = _fit([row for past in order[:index] for row in past])
        default += [_with(row, DEFAULTS) for row in order[index]]
        tuned += [_with(row, params) for row in order[index]]
    compared = [r for r in rows if r.reference is not None]
    return Evaluation(
        samples=len(rows), rounds=len(order),
        error=_error([(r.predicted, r.actual) for r in rows]),
        reference=_error([(r.reference, r.actual) for r in compared]) if compared else None,
        error_same=_error([(r.predicted, r.actual) for r in compared]) if compared else None,
        default_unseen=_error(default) if default else None,
        tuned_unseen=_error(tuned) if tuned else None,
    )


def _worth_it(result: Evaluation) -> bool:
    return (result.rounds >= MIN_ROUNDS and result.default_unseen is not None
            and result.tuned_unseen is not None
            and result.tuned_unseen < result.default_unseen * (1 - MIN_GAIN))


def current_params() -> tuple[float, float]:
    return (float(get_setting("fixture_sensitivity") or DEFAULTS[0]),
            float(get_setting("calib_factor") or DEFAULTS[1]))


def retune() -> dict | None:
    """Decide con qué ajustes se predice a partir de ahora: los aprendidos, si ganan a los de serie en
    jornadas no vistas, o los de serie. Devuelve qué ha pasado, o None si aún faltan jornadas."""
    rows = get_training_data()
    result = evaluate(rows)
    if result is None or result.rounds < MIN_ROUNDS:
        return None
    adopted = _worth_it(result)
    before, after = current_params(), _fit(rows) if adopted else DEFAULTS
    set_setting("fixture_sensitivity", str(after[0]))
    set_setting("calib_factor", str(after[1]))
    logger.info("retune: n=%s jornadas=%s error de serie %.3f, ajustado %.3f -> %s", result.samples,
                result.rounds, result.default_unseen, result.tuned_unseen, after if adopted else "de serie")
    return {
        "samples": result.samples, "rounds": result.rounds, "adopted": adopted, "changed": after != before,
        "sensitivity": after[0], "calib": after[1],
        "error_before": round(result.default_unseen or 0, 2), "error_after": round(result.tuned_unseen or 0, 2),
    }


def _es(value: float, decimals: int = 2) -> str:
    return f"{value:.{decimals}f}".replace(".", ",")


def learning_status() -> str:
    """Texto de /aprendizaje y de --evaluate: cuánto acierto y si calibrarme sirve de algo."""
    result = evaluate()
    if result is None:
        return ("🧠 Aún no tengo predicciones con las que compararme. Guardo las de cada jornada antes de "
                "que empiece y las miro cuando termina.")
    lines = [f"🧠 Cuánto acierto: {result.samples} predicci{'ones' if result.samples != 1 else 'ón'} de "
             f"{result.rounds} jornada{'s' if result.rounds != 1 else ''}",
             f"  Error típico: {_es(result.error)} puntos por jugador"]
    if result.reference is not None and result.error_same is not None:
        gap = (result.reference - result.error_same) / result.reference * 100 if result.reference else 0.0
        verdict = ("acierto más que ella" if gap > 1 else "acierto menos que ella" if gap < -1
                   else "empatamos")
        lines.append(f"  Si dijera siempre la media de cada uno (y 0 a las bajas): {_es(result.reference)} "
                     f"(yo, en esos mismos casos, {_es(result.error_same)}): {verdict}")
    sensitivity, calib = current_params()
    if result.rounds < MIN_ROUNDS:
        lines.append(f"  Ajuste: de serie. Necesito {MIN_ROUNDS} jornadas para saber si cambiarlo mejora algo.")
    elif (sensitivity, calib) == DEFAULTS:
        lines.append("  Ajuste: de serie. He probado a calibrarme y no mejora en jornadas que no había visto.")
    else:
        lines.append(f"  Ajuste aprendido: sensibilidad al rival {_es(sensitivity, 1)}, calibración {_es(calib)}. "
                     f"En jornadas que no había visto baja el error de {_es(result.default_unseen or 0)} "
                     f"a {_es(result.tuned_unseen or 0)}.")
    return "\n".join(lines)
