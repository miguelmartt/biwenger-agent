"""Tests del autoaprendizaje: medir con jornadas no vistas y no «mejorar» lo que no mejora."""
from __future__ import annotations

import random

from data.db import (
    get_setting,
    get_training_data,
    init_db,
    pending_actuals,
    record_actuals,
    save_predictions,
    set_setting,
)
from learning.tuner import DEFAULTS, MIN_ROUNDS, evaluate, learning_status, retune


def _play_rounds(rounds: int, bias: float = 1.0, noise: float = 0.5, players: int = 40) -> None:
    """Jornadas en las que cada jugador hace `bias` veces lo que se esperaba, más algo de azar."""
    init_db()
    rng = random.Random(3)
    for round_id in range(1, rounds + 1):
        expected = {1000 + i: 2.0 + i % 5 for i in range(players)}
        save_predictions(round_id, [
            {"player_id": pid, "base": e, "difficulty": None, "chance": 1.0, "predicted": e, "reference": 4.0}
            for pid, e in expected.items()])
        record_actuals(round_id, {pid: e * bias + rng.gauss(0, noise) for pid, e in expected.items()})


def test_learns_to_correct_a_systematic_bias():
    # Siempre se espera de más (hacen el 85 %): debe aprender a rebajar, y ganar en jornadas no vistas.
    _play_rounds(MIN_ROUNDS, bias=0.85)
    result = retune()
    assert result["adopted"] and result["changed"]
    assert 0.8 <= result["calib"] <= 0.9
    assert result["error_after"] < result["error_before"]
    assert float(get_setting("calib_factor")) == result["calib"]


def test_does_not_adopt_a_tuning_that_only_fits_the_noise():
    # Lo esperado ya es lo correcto: cualquier ajuste sería casualidad y no debe usarse.
    _play_rounds(MIN_ROUNDS + 4, bias=1.0, noise=3.0)
    result = retune()
    assert not result["adopted"]
    assert (float(get_setting("fixture_sensitivity")), float(get_setting("calib_factor"))) == DEFAULTS


def test_goes_back_to_the_defaults_if_the_tuning_stops_helping():
    _play_rounds(MIN_ROUNDS + 4, bias=1.0, noise=3.0)
    set_setting("calib_factor", "0.8")
    result = retune()
    assert result["changed"] and not result["adopted"]
    assert get_setting("calib_factor") == "1.0"


def test_no_tuning_without_enough_rounds():
    _play_rounds(MIN_ROUNDS - 1, bias=0.5)
    assert retune() is None
    assert get_setting("calib_factor") is None
    assert "Necesito" in learning_status()


def test_status_compares_with_the_season_average():
    init_db()
    assert "Aún no tengo predicciones" in learning_status()
    _play_rounds(2)
    text = learning_status()
    assert "80 predicciones de 2 jornadas" in text
    assert "la media de cada uno" in text and "acierto más que ella" in text


def test_evaluation_uses_the_prediction_made_at_the_time():
    init_db()
    save_predictions(1, [{"player_id": 1, "base": 9.0, "difficulty": None, "chance": 1.0,
                          "predicted": 5.0, "reference": None}])
    record_actuals(1, {1: 3.0})
    result = evaluate()
    assert result.error == 2.0 and result.reference is None


# --------------------------------------------------------------------------- #
# Guardar y completar predicciones
# --------------------------------------------------------------------------- #
def _row(pid, predicted):
    return {"player_id": pid, "base": predicted, "difficulty": 40.0, "chance": 0.9, "predicted": predicted,
            "reference": None}


def test_predictions_are_updated_until_the_round_is_played():
    init_db()
    save_predictions(10, [_row(1, 4.0)])
    save_predictions(10, [_row(1, 5.0)])
    record_actuals(10, {1: 7})
    assert save_predictions(10, [_row(1, 9.0)]) == 0  # ya jugada: no se cambia a toro pasado
    ((predicted, actual),) = [(r.predicted, r.actual) for r in get_training_data()]
    assert (predicted, actual) == (5.0, 7.0)


def test_players_whose_team_did_not_play_are_not_asked_again():
    init_db()
    save_predictions(10, [_row(1, 4.0), _row(2, 4.0), _row(3, 4.0)])
    assert pending_actuals() == {1: {10}, 2: {10}, 3: {10}}
    assert record_actuals(10, {1: 0.0, 2: None}) == 1
    assert pending_actuals() == {3: {10}}
    assert [r.player_id for r in get_training_data()] == ["1"]


def test_predictions_of_version_1_0_are_ignored():
    # Se hicieron con otra fórmula y sin `model`: ni se piden sus puntos ni cuentan para aprender.
    from sqlalchemy import text

    from data.db import engine

    init_db()
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO prediction_log (round_id, player_id, base, starter_rate, predicted, actual)"
                          " VALUES ('9', '1', 5, 1, 5, NULL), ('8', '1', 5, 1, 5, 6)"))
    assert pending_actuals() == {} and get_training_data() == []
