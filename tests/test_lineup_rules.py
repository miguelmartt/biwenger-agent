"""El once con las reglas de cada liga: formaciones, huecos, posiciones, capitán, ariete y club."""
from __future__ import annotations

import pytest

from core.models import Player, Position
from core.rules import LeagueRules, SpecialRole
from lineup.optimizer import EXTRA_FORMATIONS, FORMATIONS, best_lineup

PREMIUM = LeagueRules(known=True, extras_included=True, captain=SpecialRole(True), striker=SpecialRole(True),
                      extra_formations=True, multi_position=True)
GK, DF, MF, FW = Position.GOALKEEPER, Position.DEFENDER, Position.MIDFIELDER, Position.FORWARD


def _squad(*lines: tuple[Position, list[float]], **extra) -> list[Player]:
    """Una plantilla con la media de cada jugador; los ids van en orden."""
    players = []
    for position, averages in lines:
        for average in averages:
            pid = len(players) + 1
            players.append(Player(id=pid, name=f"J{pid}", position=position, price=1_000_000, is_owned_by_me=True,
                                  season_points=int(average * 10), games_played=10, team_id=pid, **extra))
    return players


FULL = ((GK, [4, 3]), (DF, [5, 5, 5, 4, 2]), (MF, [6, 6, 5, 4, 2]), (FW, [7, 6, 3]))


def test_slots_follow_the_formation():
    result = best_lineup(_squad(*FULL), PREMIUM)
    sizes = [1, *(int(n) for n in result.formation.split("-"))]
    lines = [result.line_of[p.id] for p in result.slots]
    assert lines == [line for line, size in zip((GK, DF, MF, FW), sizes, strict=True) for _ in range(size)]
    assert result.holes == 0 and result.out_of_position == []


def test_extra_formations_only_where_they_are_free():
    # Con cinco delanteros buenos lo mejor sería un 3-2-5, que solo existe donde la liga lo permite.
    squad = _squad((GK, [4]), (DF, [4, 4, 4, 1]), (MF, [4, 4, 1, 1, 1]), (FW, [9, 9, 9, 9, 9]))
    assert best_lineup(squad, PREMIUM).formation == "3-2-5"
    for rules in (LeagueRules(known=True, extra_formations=True),                       # cuesta créditos
                  LeagueRules(known=True, extras_included=True, extra_formations=False)):  # la liga no deja
        assert best_lineup(squad, rules).formation in FORMATIONS
    assert not set(FORMATIONS) & set(EXTRA_FORMATIONS)


def test_plays_out_of_position_if_it_pays_off():
    squad = _squad((GK, [4]), (DF, [4, 4, 4]), (MF, [5, 5, 5, 5, 5]), (FW, [6, 6, 6, 6]))
    squad[-1].alt_positions = (3,)
    result = best_lineup(squad, PREMIUM)
    assert len(result.starters) == 11
    without = best_lineup(squad, LeagueRules(known=True, extras_included=True, captain=SpecialRole(True)))
    assert without.out_of_position == []
    assert result.total_expected_points >= without.total_expected_points


def test_short_squad_leaves_holes_instead_of_failing():
    # Sin delanteros y con diez jugadores: Biwenger resta 4 puntos por hueco, no da error.
    result = best_lineup(_squad((GK, [4]), (DF, [4, 4, 4, 4, 4]), (MF, [5, 5, 5, 5])),
                         LeagueRules(known=True, extras_included=True, captain=SpecialRole(False)))
    assert result.holes == 1 and result.slots[-1] is None and result.captain is None
    expected = sum(p.season_points / 10 * 0.95 for p in result.starters)
    assert result.total_expected_points == pytest.approx(expected - 4, abs=0.05)


def test_empty_squad_does_not_crash():
    result = best_lineup([], PREMIUM)
    assert result.holes == 11 and result.starters == [] and result.captain is None


def test_an_injured_player_is_better_than_a_hole_but_never_captain():
    squad = _squad((GK, [4]), (DF, [4, 4, 4, 4]), (MF, [5, 5, 5, 5]), (FW, [6, 6]))
    squad[0].status = "injured"
    result = best_lineup(squad, PREMIUM)
    assert result.holes == 0 and squad[0] in result.starters
    assert squad[0] not in (result.captain, result.striker)


def test_captain_and_striker_are_different_players():
    result = best_lineup(_squad(*FULL), PREMIUM)
    assert result.captain and result.striker and result.captain is not result.striker
    assert result.striker.position in (FW, MF)


def test_captain_price_limit():
    squad = _squad(*FULL)
    star = max(squad, key=lambda p: p.season_points)
    star.price = 12_000_000
    rules = LeagueRules(known=True, extras_included=True, captain=SpecialRole(True, max_price=7_000_000))
    result = best_lineup(squad, rules)
    assert star in result.starters and result.captain is not star


def test_club_limit():
    squad = _squad(*FULL)
    for player in squad[2:8]:  # los cinco defensas y un medio
        player.team_id = 99
    rules = LeagueRules(known=True, extras_included=True, captain=SpecialRole(True), max_per_club=3)
    result = best_lineup(squad, rules)
    assert sum(p.team_id == 99 for p in result.starters) == 3 and result.holes == 0


def test_free_league_keeps_the_captain_it_already_had():
    free = LeagueRules(known=True, captain=SpecialRole(True), striker=SpecialRole(True))
    squad = _squad(*FULL)
    assert best_lineup(squad, free).captain is None
    result = best_lineup(squad, free, keep_captain=squad[2].id, keep_striker=squad[12].id)
    assert result.captain is squad[2] and result.striker is squad[12]


def test_captain_criterion_does_not_change_the_expected_points():
    squad = _squad(*FULL)
    chosen = best_lineup(squad, PREMIUM, captain_scores={squad[2].id: 100.0})
    assert chosen.captain is squad[2]
    assert chosen.total_expected_points <= best_lineup(squad, PREMIUM).total_expected_points
