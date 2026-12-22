"""Las escrituras: qué se manda exactamente, que en modo prueba no sale nada y que nunca se gastan
créditos de Biwenger (dinero real). Los cuerpos son los que manda la app web."""
from __future__ import annotations

import dataclasses

import pytest

import core.client
from core.client import CreditsRequired
from core.models import Lineup
from demo.api import MY_TEAM, DemoApi, demo_client


@pytest.fixture()
def real_mode(monkeypatch):
    monkeypatch.setattr(core.client, "settings", dataclasses.replace(core.client.settings, dry_run=False))


def _mine(api: DemoApi) -> int:
    return next(pid for pid, owner in api.owner.items() if owner == MY_TEAM)


def _writes(api: DemoApi) -> list[tuple]:
    return [(method, path, body) for method, path, _params, body in api.writes]


def test_dry_run_sends_nothing():
    api = DemoApi()
    client, mine = demo_client(api), _mine(api)
    clause = api.contract[mine]["clause"]
    client.place_bid(1, 100)
    client.pay_clause(1, 100, owner_id=102)
    client.accept_offer(7)
    client.list_for_sale(mine, 100)
    client.remove_from_sale(mine)
    client.raise_clause(mine, clause + 1_000)
    client.set_lineup(client.get_my_team().lineup)
    assert api.writes == []


def test_bid_and_clause_go_to_offers(real_mode):
    api = DemoApi()
    rival_player, owner = next((pid, m) for pid, m in api.owner.items() if m != MY_TEAM)
    clause = api.contract[rival_player]["clause"]
    client = demo_client(api)
    client.place_bid(321, 1_500_000)
    client.pay_clause(rival_player, clause, owner_id=owner)
    assert _writes(api) == [
        ("POST", "/offers", {"to": None, "type": "purchase", "amount": 1_500_000, "requestedPlayers": [321]}),
        ("POST", "/offers", {"to": owner, "type": "clause", "amount": clause, "requestedPlayers": [rival_player]}),
    ]
    assert rival_player in client.get_my_team().player_ids


def test_sales_and_offers(real_mode):
    api = DemoApi()
    client, mine = demo_client(api), _mine(api)
    client.list_for_sale(mine, 2_000_000)
    client.remove_from_sale(mine)
    client.accept_offer(77)
    assert api.writes == [
        ("POST", "/market", None, {"type": "sell", "player": mine, "price": 2_000_000}),
        ("DELETE", "/market", {"player": mine}, None),
        ("PUT", "/offers/77", None, {"status": "accepted"}),
    ]


def test_raise_clause_sends_the_total_invested(real_mode):
    # Biwenger no recibe la cláusula nueva, sino todo lo que llevas puesto en ese jugador.
    api = DemoApi()
    client, mine = demo_client(api), _mine(api)
    clause = api.contract[mine]["clause"]
    client.raise_clause(mine, clause + 400_000)
    client.raise_clause(mine, clause + 1_000_000)
    assert [body for _, _, body in _writes(api)] == [{"amount": 400_000}, {"amount": 1_000_000}]
    assert client.get_my_team().owned[mine]["clause"] == clause + 1_000_000


def test_raise_clause_costs_what_the_league_says(real_mode):
    api = DemoApi(settings={"clauseIncrement": 2})  # cada euro que pones sube dos
    client, mine = demo_client(api), _mine(api)
    clause = api.contract[mine]["clause"]
    assert client.clause_raise_cost(mine, clause + 1_000_001) == 500_001
    client.raise_clause(mine, clause + 1_000_000, max_cost=500_000)
    assert _writes(api) == [("PUT", f"/owners/player/{mine}/clause", {"amount": 500_000})]
    with pytest.raises(ValueError, match="más de lo previsto"):
        client.raise_clause(mine, clause + 3_000_000, max_cost=500_000)
    assert len(api.writes) == 1


@pytest.mark.parametrize("settings, new_clause, reason", [
    ({"clause": "disabled"}, 100_000_000, "no permite"),
    ({}, 1, "ya está"),
    ({}, 150_000_001, "150"),
])
def test_clause_raises_that_cannot_be_done(real_mode, settings, new_clause, reason):
    api = DemoApi(settings=settings)
    client = demo_client(api)
    with pytest.raises(ValueError, match=reason):
        client.raise_clause(_mine(api), new_clause)
    with pytest.raises(ValueError, match="no está en tu plantilla"):
        client.raise_clause(999_999, 100_000_000)
    assert api.writes == []


def test_lineup_keeps_the_holes_and_the_order(real_mode):
    api = DemoApi()
    client = demo_client(api)
    now = client.get_my_team().lineup
    slots = [*now.slots[:-1], None]
    client.set_lineup(Lineup("4-4-2", [p for p in slots if p], captain_id=slots[1], striker_id=now.slots[-1],
                             reserve_ids=[None, 5]), slots)
    ((method, path, params, body),) = api.writes
    assert (method, path, params) == ("PUT", "/user", {"fields": "*,lineup(date)"})
    # El ariete ya no juega: no se manda.
    assert body == {"lineup": {"type": "4-4-2", "playersID": slots, "reservesID": [None, 5], "captain": slots[1]}}


def test_a_free_league_never_spends_credits(real_mode):
    api = DemoApi(league_type="free")
    client = demo_client(api)
    now = client.get_my_team().lineup
    other = next(p for p in now.player_ids if p not in (now.captain_id, now.striker_id))
    for lineup, extras in ((dataclasses.replace(now, captain_id=other), False),
                           (dataclasses.replace(now, striker_id=other), False), (now, True)):
        with pytest.raises(CreditsRequired):
            client.set_lineup(lineup, uses_extras=extras)
    assert api.writes == []
    client.set_lineup(now)                                        # los mismos de antes no cuestan
    client.set_lineup(dataclasses.replace(now, captain_id=None))  # quitarlo tampoco
    assert len(api.writes) == 2
