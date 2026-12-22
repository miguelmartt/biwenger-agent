"""Las reglas de cada liga y los ajustes del .env."""
from __future__ import annotations

import pytest

from config.settings import _bool, _int
from core.rules import DEFAULT_SCORE_ID, LeagueRules, SpecialRole, parse_league_rules


def test_without_settings_the_rules_are_prudent():
    for league in ({}, {"settings": None}, {"settings": []}, None):
        rules = parse_league_rules(league)
        assert not rules.known and not rules.extras_included and not rules.extra_formations
        assert rules.score_id == DEFAULT_SCORE_ID


@pytest.mark.parametrize("kind, included", [("premium", True), ("ultra", True), ("free", False), (None, False),
                                            ("algo_nuevo", False)])
def test_only_paid_leagues_include_the_extras(kind, included):
    assert parse_league_rules({"type": kind, "settings": {"clause": "steal"}}).extras_included is included


def test_special_role_limits():
    role = SpecialRole(True, max_price=5_000_000, positions=(2, 3))
    assert role.accepts(5_000_000, 3)
    assert not role.accepts(5_000_001, 3) and not role.accepts(1, 4)
    assert not SpecialRole(False).accepts(1, 2)


def test_captain_limit_comes_in_millions():
    rules = parse_league_rules({"scoreID": 1, "settings": {
        "lineupCaptain": True, "lineupCaptainMaxValue": 7.5, "lineupCaptainPositions": [4, "3"],
        "splitRound": "split"}})
    assert rules.captain == SpecialRole(True, 7_500_000, (4, 3))
    assert rules.score_id == 1 and rules.divided_rounds and not rules.striker.allowed


@pytest.mark.parametrize("mode, increment, cost", [("steal", 1, 300), ("steal", 2, 150), ("steal", 0.7, 429),
                                                   ("steal", 0, None), ("marketValue", 1, None), ("disabled", 1, None)])
def test_clause_cost(mode, increment, cost):
    assert LeagueRules(clause_mode=mode, clause_increment=increment).clause_cost(300) == cost


@pytest.mark.parametrize("value, expected", [
    ("false", False), ("False", False), ("0", False), ("no", False), ("off", False),
    ("true", True), ("si", True), ("", True), ("  ", True), ("flase", True), ("quizá", True),
])
def test_dry_run_is_only_disabled_on_purpose(monkeypatch, value, expected):
    # Vacío o mal escrito se queda en modo prueba: nunca se pasa al real por accidente.
    monkeypatch.setenv("DRY_RUN", value)
    assert _bool("DRY_RUN", True) is expected


def test_amounts_accept_thousands_separators(monkeypatch):
    for value, expected in (("1.500.000", 1_500_000), ("1_500_000", 1_500_000), ("", 1_000_000)):
        monkeypatch.setenv("BUDGET_SAFETY_MARGIN", value)
        assert _int("BUDGET_SAFETY_MARGIN", 1_000_000) == expected
    monkeypatch.setenv("BUDGET_SAFETY_MARGIN", "un millón")
    with pytest.raises(SystemExit, match="BUDGET_SAFETY_MARGIN"):
        _int("BUDGET_SAFETY_MARGIN", 1_000_000)
