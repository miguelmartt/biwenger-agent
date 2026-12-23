"""El resumen de la jornada: lo que se rompió en diciembre de 2026 (el capitán dejó de llegar como
número) y todo lo que cuenta, contra la liga ficticia, que puntúa como Biwenger."""
from __future__ import annotations

import pytest

from core import services
from core.services import rounds
from data.db import save_predictions, save_quiniela
from demo.api import MY_TEAM, DemoApi, demo_client

LAST = 5016


def test_summary_uses_the_official_points():
    api = DemoApi()
    text = services.postmatch_message(demo_client(api))
    previous = max(r for r in api.totals if r < LAST)
    mine = api.totals[LAST][MY_TEAM] - api.totals[previous][MY_TEAM]
    assert text.startswith(f"📊 Jornada 16 — {mine} puntos")
    assert "🎖️ Capitán" in text and "🎯 Ariete" in text


@pytest.mark.parametrize("played, last", [(16, LAST), (15, 5008)])  # la 8 se completa después de la 15
def test_official_points_match_the_sum_of_the_eleven(played, last):
    # Lo que suman los once con el capitán doble y el ariete es lo que dice la clasificación. Si la jornada
    # se juega en varias partes, el once es el de la primera en todas.
    api = DemoApi(played=played)
    client = demo_client(api)
    table = client.get_round_table(last)
    assert client.get_recent_round_id() == last and len(table) == 8
    for row in table:
        points = client.get_round_player_points(last, row.lineup.player_ids)
        _, details = client.get_round_details(last)
        total = sum(p["points"] or 0 for p in points.values()) + (points[row.lineup.captain_id]["points"] or 0)
        total += 3 if details.get(row.lineup.striker_id, {}).get("goals") else 0
        assert total == row.points


def test_a_postponed_round_counts_when_its_last_part_is_played():
    # La segunda parte de la 8 se juega después de la 15: hasta entonces la 8 no está completa.
    assert demo_client(DemoApi(played=14)).get_recent_round_id() == 5014
    api = DemoApi(played=15)
    client = demo_client(api)
    assert client.get_recent_round_id() == 5008
    assert client.get_round_info(5108).id == 5008
    pid = next(p["id"] for p in api.players.values()
               if any(rep["round"]["id"] == 5108 and rep["points"] for rep in p["reports"]))
    expected = sum(rep["points"]["5"] for rep in api.players[pid]["reports"]
                   if rep["round"]["number"] == 8 and rep["points"])
    assert client.get_round_player_points(5008, [pid])[pid]["points"] == expected


def test_player_out_of_position_shows_what_he_scored_there():
    api = DemoApi()
    client = demo_client(api)
    lineup = api.lineups[(LAST, MY_TEAM)]
    pid = lineup["players"][1]                    # en la línea de defensas…
    api.players[pid].update(position=3, alt=[2])  # …pero es medio
    report = next(r for r in api.players[pid]["reports"] if r["round"]["id"] == LAST)
    report["points"] = {"1": 20, "2": 20, "5": 20}
    text = services.postmatch_message(client)
    assert f"⭐ El mejor: {api.players[pid]['name']} (" in text and "(20 pts)" not in text


def test_summary_without_lineup_or_not_counted():
    api = DemoApi()
    client = demo_client(api)
    table = client.get_round_table(LAST)
    me = next(row for row in table if row.me)
    client.get_round_table = lambda round_id: table
    me.counted = False
    assert "no dio por buena tu alineación" in services.postmatch_message(client)
    me.lineup = None
    assert "No tenías alineación puesta" in services.postmatch_message(client)


def test_summary_with_an_empty_slot():
    api = DemoApi()
    api.lineups[(LAST, MY_TEAM)]["players"][-1] = None
    assert services.postmatch_message(demo_client(api)).startswith("📊 Jornada 16")


def test_summary_before_the_points_and_before_the_season():
    api = DemoApi()
    api.totals[LAST] = dict(api.totals[5108])  # todavía no los han repartido
    client = demo_client(api)
    assert "aún no ha repartido los puntos" in services.postmatch_message(client)
    assert services.pending_summary(client) is None
    client.get_recent_round_id = lambda: None
    assert "Aún no hay ninguna jornada" in services.postmatch_message(client)


def test_each_round_is_summarized_once():
    client = demo_client()
    assert services.pending_summary(client) == LAST
    services.mark_summary_sent(LAST)
    assert services.pending_summary(client) is None


def test_summary_compares_with_what_was_expected():
    api = DemoApi()
    client = demo_client(api)
    eleven = api.lineups[(LAST, MY_TEAM)]["players"]
    save_predictions(LAST, [{"player_id": pid, "base": 4, "difficulty": None, "chance": 1, "predicted": 4.0,
                             "reference": None} for pid in eleven])
    (first, *_), _ = client.get_round_details(LAST)
    save_quiniela(LAST, [(first["home"], first["away"], first["pick"])])
    text = services.postmatch_message(client)
    assert "esperaba 44 puntos" in text and "Quiniela: 1 aciertos de 1" in text


def test_quiniela_counts_every_part_of_the_gameweek():
    client = demo_client(DemoApi(played=15))
    results, _ = client.get_round_details(5008)
    save_quiniela(5008, [(r["home"], r["away"], "?") for r in results])             # al empezar la jornada
    save_quiniela(5108, [(r["home"], r["away"], r["pick"]) for r in results[-2:]])  # antes de lo aplazado
    assert len(results) == 10 and "Quiniela: 2 aciertos de 10" in services.postmatch_message(client)


@pytest.mark.parametrize("broken", ["get_round_details"])
def test_summary_survives_without_the_match_details(broken, monkeypatch):
    client = demo_client()

    def boom(*_args):
        raise RuntimeError("503")
    monkeypatch.setattr(client, broken, boom)
    text = rounds.postmatch_message(client)
    assert "🎖️ Capitán" in text and "Ariete" not in text
