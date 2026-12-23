"""Pruebas de contrato: el cliente entiende las respuestas de Biwenger tal como llegan.

`tests/fixtures/` tiene respuestas con la forma de las reales (diciembre de 2026), recortadas y con
nombres, ids y cantidades inventados. Las pruebas miran dos cosas: que el cliente saca de ellas los datos
buenos, y que la liga ficticia (demo/api.py) responde con la misma forma. Si Biwenger cambia algo,
se cambia el fixture y aquí se ve qué deja de funcionar, también en el modo demo.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

import pytest

from core.client import API_BASE, PUBLIC_BASE, BiwengerClient
from core.models import Position
from demo.api import DemoApi, DemoResponse

FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))["data"]


class _Recorded:
    """Hace de sesión HTTP: responde a cada ruta con su fixture y apunta lo que se pide."""

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}
        self.calls: list[str] = []
        previous = fixture("round_league")
        for row, before in zip(previous["league"]["standings"], (590, 569, 598), strict=True):
            row["points"] = before
        self.routes = {
            "/account": fixture("account"), "/league": fixture("league"), "/user": fixture("user"),
            "/user/12": fixture("rival"), "/market": fixture("market"),
            "/competitions/la-liga/data": fixture("competition"), "/rounds/la-liga/517": fixture("round"),
            "/rounds/league": fixture("round_league"), "/rounds/league/517": fixture("round_league"),
            "/rounds/league/516": previous, "/players/la-liga/101": fixture("player"),
        }

    def request(self, method: str, url: str, headers: dict | None = None, **_kwargs) -> DemoResponse:
        assert method == "GET"
        public = url.startswith(PUBLIC_BASE)
        path = url.removeprefix(PUBLIC_BASE if public else API_BASE)
        # Lo de LaLiga, sin la cuenta; lo de tu liga, con ella.
        assert public == ("/la-liga/" in path) and public == ("Authorization" in (headers or {})), path
        self.calls.append(path)
        return DemoResponse(200, self.routes[path]) if path in self.routes else DemoResponse(404)


@pytest.fixture()
def client() -> BiwengerClient:
    client = BiwengerClient(app_version="632", league_id="1", team_id="11")
    client._token, client._session = "t", _Recorded()
    return client


# --------------------------------------------------------------------------- #
# Lo que el cliente saca de cada respuesta
# --------------------------------------------------------------------------- #
def test_my_team(client):
    team = client.get_my_team()
    assert (team.name, team.balance, len(team.player_ids)) == ("Mánager 11", 4_250_000, 10)
    assert team.lineup.captain_id == 101 and team.lineup.striker_id == 109  # llegan como {"id": …}
    assert len(team.lineup.player_ids) == 10 and team.lineup.slots[-1] is None  # el hueco no es un jugador
    assert team.lineup.line_of(105) == Position.GOALKEEPER and team.lineup.line_of(110) == Position.FORWARD


def test_captain_as_a_plain_number_still_works(client):
    # Hasta mitad de la temporada 2026-27 el capitán llegaba como número.
    client._session.routes["/user"]["lineup"]["captain"] = 101
    assert client.get_my_team().lineup.captain_id == 101


def test_team_without_lineup(client):
    for empty in (None, {"type": None, "playersID": []}, {"type": "4-4-2", "playersID": [None] * 11}):
        client._session.routes["/user"]["lineup"] = empty
        assert client.get_my_team().lineup is None


def test_league_rules(client):
    rules = client.get_league_rules()
    assert rules.known and rules.extras_included and rules.score_id == 5
    assert rules.captain.accepts(9_000_000, 4) and not rules.captain.accepts(9_000_001, 4)
    assert rules.max_per_club == 4 and rules.multi_position and rules.extra_formations
    assert rules.clauses_payable and rules.clause_cost(1_000_000) == 1_000_000 and not rules.divided_rounds


def test_catalog(client):
    raw, players = fixture("competition")["players"], client.get_all_players()
    assert len(players) == len(raw)
    for pid, player in players.items():
        data = raw[str(pid)]
        played = [p for p in data["fitness"][::-1] if isinstance(p, int)]
        assert player.fitness == played  # del más antiguo al más reciente
        assert player.games_played == data["playedHome"] + data["playedAway"]
        assert player.season_points == data["points"]
        assert player.is_injured_or_suspended == (data["status"] in ("injured", "sanctioned"))
        assert player.is_doubtful == (data["status"] == "doubt")
        assert list(player.alt_positions) == data.get("altPositions", [])


def test_market_tells_free_players_from_teammates(client):
    free, teammate = client.get_market()
    assert (free.player_id, free.price, free.is_from_teammate) == (113, 1_160_000, False)
    assert teammate.is_from_teammate and teammate.seller_name == "Mánager 12"


def test_one_malformed_sale_does_not_hide_the_market(client):
    client._session.routes["/market"]["sales"].insert(0, {"price": None, "player": None})
    assert len(client.get_market()) == 2


def test_rival_clauses_and_their_lock(client):
    clauses = client.get_manager_clauses(12)
    assert clauses[111] == {"clause": 4_500_000, "buy_price": 3_000_000, "locked_until": 0}
    assert clauses[112]["locked_until"] == 1798300000


def test_rival_lineup(client):
    lineup = client.get_manager_lineup(12)
    assert lineup["captain_id"] == 103 and len(lineup["player_ids"]) == 10
    assert client.get_manager_lineup(13) is None  # no puso alineación


def test_player_points_use_the_scoring_of_the_league(client):
    name, by_round = client.get_player_rounds(101)
    reports = {r["match"]["round"]["id"]: r.get("points") for r in fixture("player")["reports"]}
    assert name == "Jugador 101"
    assert by_round == {520: None, 516: reports[516]["5"], 517: reports[517]["5"]}


def test_round_table_is_the_difference_between_two_standings(client):
    table = client.get_round_table(517)
    assert [(r.name, r.points, r.me) for r in table] == [
        ("Mánager 12", 53, False), ("Mánager 11", 50, True), ("Mánager 13", 0, False)]
    assert client.get_round_manager_scores(517) == {"Mánager 12": 53.0, "Mánager 11": 50.0, "Mánager 13": 0.0}


def test_round_table_waits_until_there_are_points(client):
    client._session.routes["/rounds/league/516"] = fixture("round_league")  # aún no se han repartido
    assert client.get_round_table(517) == []


def test_round_details(client):
    results, players = client.get_round_details(517)
    assert (results[0]["home"], results[0]["home_score"], results[0]["pick"]) == ("Club 1", 4, "1")
    assert players[101] == {"goals": 1, "alt": {3: 11}}


def test_calendar_comes_from_the_next_round_once_the_active_one_has_started(client):
    # Con la jornada en marcha Biwenger ya no da la dificultad en activeEvents: sale de `next`.
    fixtures = client.get_team_fixtures(weeks=1)
    following = fixture("round")["next"]["games"][0]
    run = fixtures[following["home"]["id"]]
    assert run[0].is_home and run[0].difficulty == following["home"]["difficulty"]["rating"]


# --------------------------------------------------------------------------- #
# La liga ficticia responde con la misma forma
# --------------------------------------------------------------------------- #
def _paths(value, path: str = "") -> dict[str, set[str]]:
    """La forma de un JSON: qué tipos aparecen en cada ruta («players.<id>.price» -> {número})."""
    found: dict[str, set[str]] = defaultdict(set)
    children: list[tuple[str, object]] = []
    if isinstance(value, dict):
        found[path].add("objeto")
        by_id = bool(value) and all(str(key).isdigit() for key in value)
        children = [(f"{path}.{'<id>' if by_id else key}", child) for key, child in value.items()]
    elif isinstance(value, list):
        found[path].add("lista")
        children = [(f"{path}[]", child) for child in value]
    else:
        found[path].add("nulo" if value is None else "sí/no" if isinstance(value, bool)
                        else "texto" if isinstance(value, str) else "número")
    for child_path, child in children:
        for key, kinds in _paths(child, child_path).items():
            found[key] |= kinds
    return found


@pytest.mark.parametrize("path, name", [
    ("/account", "account"), ("/league", "league"), ("/user", "user"), ("/user/102", "rival"), ("/market", "market"),
    ("/competitions/la-liga/data", "competition"), ("/rounds/la-liga/5016", "round"),
    ("/rounds/la-liga/5108", "round"), ("/rounds/league/5016", "round_league"), ("/players/la-liga/{player}", "player"),
])
def test_demo_league_answers_like_biwenger(path, name):
    api = DemoApi(played=15 if path.endswith("5108") else 16)  # la jornada pedida, la última que se ha jugado
    injured = next(p["id"] for p in api.players.values() if p["reports"][-1]["status"] == "injured")
    answer = api.request("GET", API_BASE + path.format(player=injured)).json()["data"]
    data = fixture(name)
    if name == "competition":
        # La jornada del fixture ya ha empezado y la de la liga ficticia no: los partidos por jugar
        # tienen la forma de los de `next`.
        data["activeEvents"][0]["games"] += fixture("round")["next"]["games"]
    if path.endswith("5108"):  # de una jornada en varias partes, cada partido dice además de cuál es
        for game in data["games"]:
            game["round"] = {"id": 517, "name": "Jornada 17", "short": "J17", "part": 1}
    real = _paths(data)
    wrong = {key: kinds - real.get(key, set()) for key, kinds in _paths(answer).items()}
    assert {key: kinds for key, kinds in wrong.items() if kinds} == {}
