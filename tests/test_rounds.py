"""Tests de lo que hacía que el bot se quedara «pocho»: qué jornada toca y la versión de la app.

Biwenger cambia la X-Version de su app sin avisar y responde 400 «Old version»; el cliente
debe leer la nueva de su web y seguir solo. Y la jornada fiable sale de activeEvents, no de
rounds/league (que entre jornadas apunta a la terminada o a una aplazada).
"""
from __future__ import annotations

import time

import pytest

import bot.telegram_bot
import core.session
from core.client import BiwengerClient, BiwengerVersionError, detect_app_version
from core.parsers import first_kickoff
from core.rules import LeagueRules
from data.db import get_setting, init_db

DAY = 86_400
COMPETITION = {
    "activeEvents": [
        {"type": "round", "id": 4909, "name": "Jornada 11", "start": 2_000, "games": []},
    ],
    "season": {"rounds": [
        {"id": 4899, "name": "Jornada 9", "status": "finished"},
        {"id": 4900, "name": "Jornada 10", "status": "finished"},
        {"id": 4905, "name": "Jornada 3 (aplazada)", "status": "finished"},
        {"id": 4909, "name": "Jornada 11", "status": "pending"},
        {"id": 4937, "name": "Jornada 7 (aplazada)", "status": "finished"},
    ]},
}


def _client_with(data, rules: LeagueRules | None = None) -> BiwengerClient:
    client = BiwengerClient(app_version="631", league_id="1", team_id="2")
    client._competition_cache = (time.monotonic(), data)
    client._rules_cache = (time.monotonic() + 3600, rules or LeagueRules(known=True))
    return client


def test_active_round_comes_from_active_events():
    client = _client_with(COMPETITION)
    assert client.get_active_round_id() == 4909


def _rounds(*rows) -> dict:
    return {"activeEvents": [], "season": {"rounds": [
        {"id": rid, "name": name, "status": status} for rid, name, status in rows]}}


def test_recent_round_is_the_last_one_with_all_its_parts_played():
    # La 8 se queda a medias hasta que se juega su parte aplazada, semanas después: entonces es la
    # última en completarse, aunque su id y su número sean anteriores.
    rows = [(4907, "Jornada 7", "finished"), (4908, "Jornada 8", "finished"), (4913, "Jornada 9", "finished")]
    assert _client_with(_rounds(*rows, (5202, "Jornada 8 (aplazada)", "pending"))).get_recent_round_id() == 4913
    played = _client_with(_rounds(*rows, (5202, "Jornada 8 (aplazada)", "finished")))
    assert played.get_recent_round_id() == 4908
    assert played.get_round_info(5202).id == 4908 and played.get_round_info(4908).part_ids == (4908, 5202)


def test_each_part_is_a_round_of_its_own_if_the_league_divides_them():
    data = _rounds((4908, "Jornada 8", "finished"), (5202, "Jornada 8 (aplazada)", "finished"))
    client = _client_with(data, LeagueRules(known=True, divided_rounds=True))
    assert [r.id for r in client.get_league_rounds()] == [4908, 5202]
    assert client.get_recent_round_id() == 5202


def test_no_recent_round_before_the_season_starts():
    assert _client_with(_rounds((4899, "Jornada 1", "pending"))).get_recent_round_id() is None


def test_lineup_round_is_not_the_postponed_part_of_another():
    # Mientras se juega el partido aplazado de la 8 cuenta el once de entonces, no el de ahora.
    data = _rounds((4908, "Jornada 8", "finished"), (5202, "Jornada 8 (aplazada)", "active"))
    data["activeEvents"] = [{"type": "round", "id": 5202, "games": []}]
    assert _client_with(data).get_lineup_round() is None
    assert _client_with(data, LeagueRules(known=True, divided_rounds=True)).get_lineup_round()["id"] == 5202
    assert _client_with(COMPETITION).get_lineup_round()["id"] == 4909


def _round(rid: int, name: str, start: float, games: int = 10) -> dict:
    """Una jornada como llega en `next`: cada equipo con la dificultad de su partido."""
    return {"id": rid, "name": name, "games": [
        {"id": rid * 100 + i, "date": int(start), "status": "pending",
         "home": {"id": 2 * i + 1, "name": f"Local {i}", "difficulty": {"rating": rid % 100}},
         "away": {"id": 2 * i + 2, "name": f"Visitante {i}", "difficulty": {"rating": 60}}} for i in range(games)]}


def _season(active: dict, *following: dict, played: tuple = ()) -> tuple[BiwengerClient, list[str]]:
    """Un cliente con esa jornada activa y las siguientes encadenadas por `next`, y lo que va pidiendo."""
    names = [{"id": r["id"], "name": r["name"], "status": status}
             for rounds, status in ((played, "finished"), ((active, *following), "pending")) for r in rounds]
    client = _client_with({
        "activeEvents": [{"type": "round", **active}],
        "season": {"rounds": [{"id": 4908, "name": "Jornada 8", "status": "finished"}, *names]},
        "players": {"7": {"id": 7, "name": "Uno", "position": 4, "teamID": 1, "price": 1_000_000}}, "teams": {},
    })
    asked: list[str] = []

    def request(method, url, **kwargs):
        asked.append(url)
        at = next(i for i, r in enumerate((active, *following)) if r["id"] == int(url.rsplit("/", 1)[1]))
        after = {"next": following[at]} if at < len(following) else {}
        return {"data": {**(active, *following)[at], **after}}

    client._request = request
    return client, asked


def _split(active: int, start: float, rules: LeagueRules | None = None) -> BiwengerClient:
    """La jornada 23 en dos partes, de dos y de ocho partidos, con la 15 entre medias, y la parte activa
    empieza en `start`. Como en Biwenger (dic 2026): con cualquiera de las dos llegan los diez partidos y en
    `round` dice de cuál es cada uno; en `next`, solo los suyos. En todos marca uno de cada equipo."""
    first = start if active == 4921 else start - 60 * DAY
    games = _round(4921, "Jornada 23", first)["games"]
    late = {"id": 5203, "name": "Jornada 23 (aplazada)", "games": games}
    for i, game in enumerate(games):
        game.update({"round": {"id": 4921, "part": 1}} if i < 2 else
                    {"round": {"id": 5203, "part": 2}, "date": int(first + 60 * DAY)})
        for side in (game["home"], game["away"]):
            side["reports"] = [{"player": {"id": side["id"], "name": "?"}, "events": [{"type": 1, "metadata": 9}]}]
    whole = {"id": 4921, "name": "Jornada 23", "games": games}
    between, after = _round(4913, "Jornada 15", first + 4 * DAY), _round(4922, "Jornada 24", first + 65 * DAY)
    if active == 4921:
        own = {**late, "games": [{k: v for k, v in g.items() if k != "round"} for g in games[2:]]}
        client, _ = _season(whole, between, own, after)
    else:
        client, _ = _season(late, after, played=(whole, between))
    client._rules_cache = (time.monotonic() + 3600, rules or LeagueRules(known=True))
    return client


def test_the_coming_round_is_the_active_one_until_it_starts():
    client, asked = _season(_round(4915, "Jornada 17", time.time() + 3600))
    assert client.get_coming_round()["id"] == client.get_coming_round(for_lineup=True)["id"] == 4915
    assert client.get_all_players()[7].fixture_difficulty == 15
    assert asked == []


@pytest.mark.parametrize("games", [2, 8])
def test_once_a_round_has_started_the_coming_one_is_the_next(games):
    now = time.time()
    # Entre medias se juega lo que quedó aplazado de la 8, que puntúa con el once de entonces.
    late = _round(5202, "Jornada 8 (aplazada)", now + 3600, games)
    client, asked = _season(_round(4915, "Jornada 17", now - 3600), late, _round(4916, "Jornada 18", now + 9000))
    assert client.get_coming_round()["id"] == 5202
    assert client.get_coming_round(for_lineup=True)["id"] == 4916
    assert client.get_next_fixtures()[1].opponent == "Visitante 0"
    assert client.get_all_players()[7].fixture_difficulty == 16  # la de la 18, no la de la aplazada
    assert len(asked) == 2                                       # y se pide una sola vez


def test_the_first_part_is_the_whole_gameweek():
    # El once con el que la empiezas vale para los diez partidos, también los de dentro de dos meses.
    client = _split(4921, time.time() + 3600)
    assert client.get_lineup_round()["id"] == client.get_coming_round()["id"] == 4921
    assert len(client.get_next_fixtures()) == 20
    runs = client.get_team_fixtures(2)  # y el calendario va por fecha: antes la 15 que lo que queda de la 23
    assert len(runs) == 20 and all(len(run) == 2 and run[0].date < run[1].date for run in runs.values())


def test_a_late_part_is_only_its_own_matches():
    # En diciembre de 2026, al jugarse el que faltaba de la 8 se dieron por nuevos los goles de octubre, y la
    # segunda parte de la 23 habría salido «en juego» desde que Biwenger la activase.
    start = time.time() + 3 * DAY
    client = _split(5203, start)
    active = client.get_active_round()
    assert len(active["games"]) == 8 and first_kickoff(active) == int(start)
    assert client.get_coming_round()["id"] == 5203
    client = _split(5203, time.time() - 600)
    assert {e.player_id for e in client.get_my_live_events(list(range(1, 21)))} == set(range(5, 21))


def test_a_late_part_scores_with_the_eleven_of_the_first():
    # Visto en una liga real con la jornada 6 de 2026-27, en tres partes: las tres, con el once de la primera.
    client = _split(5203, time.time() + 3600)
    assert client.get_lineup_round() is None
    assert client.get_coming_round(for_lineup=True)["id"] == 4922


@pytest.mark.parametrize("active, teams", [(4921, 4), (5203, 16)])
def test_if_the_league_divides_the_gameweek_each_part_goes_alone(active, teams):
    client = _split(active, time.time() + 3600, LeagueRules(known=True, divided_rounds=True))
    assert client.get_lineup_round()["id"] == client.get_coming_round(for_lineup=True)["id"] == active
    assert len(client.get_next_fixtures()) == teams


def test_between_two_rounds_the_active_one_is_the_next():
    # Al acabar una jornada, Biwenger se queda sin ninguna activa hasta que activa la siguiente.
    start = time.time() + 3600
    client, asked = _season(_round(4915, "Jornada 17", start - 4 * 86_400), _round(4916, "Jornada 18", start))
    data = client._competition_cache[1]
    data["activeEvents"], data["season"]["rounds"][1]["status"] = [], "finished"
    assert client.get_active_round()["id"] == client.get_lineup_round()["id"] == client.get_active_round_id() == 4916
    assert client.get_all_players()[7].fixture_difficulty == 16
    assert not client.has_live_games(int(start) - 60) and client.has_live_games(int(start) + 60)
    assert [url.rsplit("/", 1)[1] for url in asked] == ["4915"]  # solo la que la trae detrás, y una vez


def test_there_may_be_no_coming_round():
    client, _ = _season(_round(4936, "Jornada 38", time.time() - 3600))
    assert client.get_coming_round() is None and client.get_next_fixtures() == {}
    assert client.get_all_players()[7].fixture_difficulty is None


def test_round_number_reads_the_name_not_the_id():
    client = _client_with(COMPETITION)
    assert client.get_round_number(4909) == 11
    assert client.get_round_number(4900) == 10
    assert client.get_round_number(None) == 0
    assert client.get_round_number(123) == 0


def test_round_points_read_the_round_from_the_match():
    # Forma real del detalle de un jugador (oct 2026): la jornada va en match.round y un
    # partido que no jugó llega como [] (antes rompía con «'list' object has no attribute 'get'»).
    reports = [
        [],
        {"match": {"round": {"id": 4907, "name": "Jornada 9"}}, "points": {"1": 14, "5": 13}},
        {"match": {"round": {"id": 4908, "name": "Jornada 10"}}, "points": {"1": 2, "5": 4}},
    ]
    data = {"data": {"name": "Baena", "reports": reports}}
    client = _client_with(COMPETITION)  # puntuación 5 (media de AS y SofaScore), la de serie
    client._request = lambda method, url, **kwargs: data
    assert client.get_round_player_points(4907, [19547]) == {19547: {"name": "Baena", "points": 13}}
    assert client.get_round_player_points(4909, [19547]) == {19547: {"name": "Baena", "points": None}}

    client = _client_with(COMPETITION, LeagueRules(known=True, score_id=1))  # una liga que puntúa con AS
    client._request = lambda method, url, **kwargs: data
    assert client.get_round_player_points(4907, [19547]) == {19547: {"name": "Baena", "points": 14}}


class _Resp:
    def __init__(self, status: int, text: str = "", payload=None):
        self.status_code = status
        self.text = text
        self._payload = payload
        self.content = b"x" if payload is not None else b""

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


def _versioned_api(client: BiwengerClient, accepted: str):
    """Una API falsa que solo acepta la versión `accepted` y responde 400 «Old version» al resto."""
    calls: list[str | None] = []

    def request(method, url, **kwargs):
        version = client._session.headers.get("X-Version")
        calls.append(version)
        if version != accepted:
            return _Resp(400, '{"status":400,"message":"Old version"}')
        return _Resp(200, payload={"data": {"ok": True}})

    client._session.request = request
    return calls


@pytest.fixture()
def notices(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(bot.telegram_bot, "send_message", lambda text, *a, **k: sent.append(text))
    return sent


def test_old_version_is_detected_adopted_and_remembered(monkeypatch, notices):
    init_db()
    client = BiwengerClient(app_version="631", league_id="1", team_id="2")
    client._token = "t"
    calls = _versioned_api(client, accepted="632")
    monkeypatch.setattr(core.session, "detect_app_version", lambda session=None: "632")

    assert client._request("GET", "https://example.test/api") == {"data": {"ok": True}}
    assert calls[-1] == "632"
    assert get_setting("biwenger_app_version") == "632"
    assert len(notices) == 1 and "632" in notices[0]
    # Otro proceso que arranque después ya usa la versión buena sin preguntar.
    assert BiwengerClient()._app_version == "632"


def test_old_version_without_a_readable_web_fails_loudly(monkeypatch, notices):
    init_db()
    client = BiwengerClient(app_version="631", league_id="1", team_id="2")
    client._token = "t"
    _versioned_api(client, accepted="632")
    monkeypatch.setattr(core.session, "detect_app_version", lambda session=None: None)

    with pytest.raises(BiwengerVersionError):
        client._request("GET", "https://example.test/api")
    assert notices == []


def test_detect_app_version_reads_the_cdn_path():
    class _Session:
        def get(self, url, **kwargs):
            return _Resp(200, '<script src="https://cdn.biwenger.com/app/v632/main.js"></script>')

    assert detect_app_version(_Session()) == "632"
