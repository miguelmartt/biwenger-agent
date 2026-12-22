"""Tests del predictor: qué se espera de un jugador según su media, su precio, si juega y el rival."""
from __future__ import annotations

import pytest

from core.models import Player, Position
from lineup.predictor import (
    PRIOR_GAMES,
    attach_priors,
    base_per_game,
    goal_chance,
    play_chance,
    predict,
)


def _p(**kw):
    return Player(**{"id": 1, "name": "X", "position": Position.MIDFIELDER, "price": 1_000_000, **kw})


def test_injured_returns_zero():
    assert predict(_p(fitness=[10, 10, 10], status="injured")) == 0.0


def test_uses_last_season_when_no_current_data():
    # Sin fitness de la temporada actual, usa pointsLastSeason / 38 como baseline.
    p = _p(fitness=[], points_last_season=190)  # 190/38 = 5 por partido
    # dificultad neutra (None -> factor 1)
    assert predict(p) == 5.0


def test_easy_fixture_beats_hard_fixture():
    easy = _p(fitness=[], points_last_season=190, fixture_difficulty=10)   # fácil
    hard = _p(fitness=[], points_last_season=190, fixture_difficulty=90)   # difícil
    assert predict(easy) > predict(hard)


def test_current_season_takes_priority_over_last_season():
    # Con datos de la temporada en curso, se usan esos (no el año pasado).
    p = _p(fitness=[8, 8, 8, 8, 8], points_last_season=0, fixture_difficulty=50)
    assert base_per_game(p) == 8.0
    assert predict(p) == 7.6  # dificultad 50 = neutra; un fijo juega el 95 % de las veces


def test_the_season_counts_not_only_the_last_five_games():
    # 60 puntos en 15 partidos y una racha de cinco dieces: se espera su media, no la racha.
    p = _p(fitness=[10] * 5, season_points=60, games_played=15)
    assert base_per_game(p) == 4.0


def test_few_games_lean_on_what_his_price_usually_scores():
    rookie = _p(season_points=12, games_played=1, prior_points=3.0)
    regular = _p(season_points=12 * 15, games_played=15, prior_points=3.0)
    assert base_per_game(rookie) == pytest.approx((12 + 3 * PRIOR_GAMES) / (1 + PRIOR_GAMES))
    assert 3.0 < base_per_game(rookie) < base_per_game(regular) < 12.0


def test_bench_players_are_expected_to_score_less():
    fixed, sub = _p(fitness=[5], starter_rate=1.0), _p(fitness=[5], starter_rate=0.2)
    assert play_chance(sub) < play_chance(fixed) < 1.0
    assert predict(sub) < predict(fixed)


def test_doubtful_player_is_halved_not_ruled_out():
    ok, doubt = _p(fitness=[6] * 5), _p(fitness=[6] * 5, status="doubt")
    assert predict(doubt) == pytest.approx(predict(ok) / 2, abs=0.01)


@pytest.mark.parametrize("status, plays", [("ok", True), ("warned", True), ("unknown", True), ("doubt", True),
                                           ("injured", False), ("sanctioned", False), ("discarded", False),
                                           ("algo_nuevo", False)])
def test_which_statuses_can_play(status, plays):
    assert (predict(_p(fitness=[6] * 5, status=status)) > 0) is plays


def test_priors_follow_the_price_within_each_position():
    group = [_p(id=i, price=1_000_000 * i, season_points=10 * i, games_played=5) for i in range(1, 21)]
    newcomer = _p(id=99, price=20_000_000)
    attach_priors([*group, newcomer])
    assert group[0].prior_points < group[9].prior_points < group[19].prior_points
    assert newcomer.prior_points == group[19].prior_points  # mismo precio, misma referencia


def test_no_priors_until_enough_players_have_played():
    group = [_p(id=i, season_points=5, games_played=1) for i in range(30)]
    attach_priors(group)
    assert all(p.prior_points is None for p in group)


def test_goal_chance_depends_on_the_position():
    forward, defender = _p(position=Position.FORWARD), _p(position=Position.DEFENDER)
    assert goal_chance(forward, 5.0) > goal_chance(defender, 5.0) > 0
    assert goal_chance(_p(position=Position.GOALKEEPER), 5.0) == 0
