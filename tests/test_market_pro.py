"""Tests de las alertas proactivas de chollos y el optimizador de plantilla."""
from __future__ import annotations

from datetime import UTC, datetime

from core.models import MarketListing, Player, Position, TeamState
from core.services import bargain_alerts, clause_opportunities, clause_risks, optimize_squad
from data.db import filter_new_bargains, init_db
from demo.api import MY_TEAM, DemoApi, demo_client


def _p(pid, name, pos, price, last_season=190):
    return Player(id=pid, name=name, position=pos, price=price, points_last_season=last_season)


def test_bargain_dedup_only_new():
    init_db()
    assert set(filter_new_bargains([101, 102])) == {101, 102}  # primera vez: nuevos
    assert filter_new_bargains([101, 102]) == []               # segunda vez: ya avisados
    assert filter_new_bargains([101, 103]) == [103]            # solo el nuevo


def test_bargain_is_announced_again_after_a_week():
    from datetime import timedelta

    from data import db

    assert filter_new_bargains([101]) == [101]
    with db.get_session() as s:
        s.get(db.SeenBargain, "101").created_at -= db.BARGAIN_MEMORY + timedelta(hours=1)
        s.commit()
    assert filter_new_bargains([101]) == [101]  # ha vuelto al mercado días después
    assert filter_new_bargains([101]) == []


class _Client:
    def __init__(self, mine, market, balance):
        self._mine, self._market, self._balance = mine, market, balance

    def get_all_players(self):
        return {p.id: p for p in self._mine + self._market}

    def get_my_team(self):
        return TeamState(team_id=1, name="Test", balance=self._balance,
                         player_ids=[p.id for p in self._mine], owned={})

    def get_market(self):
        return [MarketListing(player_id=p.id, price=p.price,
                              until=datetime.now(UTC), seller_id=None) for p in self._market]

    def get_player(self, pid):
        return {p.id: p for p in self._mine + self._market}[pid]


def test_only_exceptional_bargains_are_announced():
    market = [_p(1, "Ganga", Position.FORWARD, 1_000_000, last_season=152),     # 4 puntos por partido
              _p(2, "Suplente", Position.FORWARD, 150_000, last_season=76),     # 2: barato, pero no rinde
              _p(3, "Caro", Position.FORWARD, 9_000_000, last_season=228)]      # 6 por 9 millones
    text, buttons = bargain_alerts(_Client([], market, balance=20_000_000))
    assert "Ganga" in text and "Suplente" not in text and "Caro" not in text
    assert buttons == [("✅ Fichar Ganga (1000k)", "bid:1:1000000")]
    assert bargain_alerts(_Client([], market, balance=20_000_000)) == (None, None)  # una sola vez


def test_optimize_suggests_upgrade_swap():
    # Tengo un MF flojo; en el mercado hay un MF mejor y asequible -> debe sugerir el swap.
    mine = [_p(1, "MiFlojo", Position.MIDFIELDER, 2_000_000, last_season=76)]     # ~2 pts/j
    market = [_p(2, "Crack", Position.MIDFIELDER, 3_000_000, last_season=228)]    # ~6 pts/j
    out = optimize_squad(_Client(mine, market, balance=5_000_000))
    assert "Crack" in out and "MiFlojo" in out and "Vende" in out


def test_optimize_never_signs_the_same_player_twice():
    mine = [_p(1, "Uno", Position.MIDFIELDER, 2_000_000, last_season=40),
            _p(2, "Dos", Position.MIDFIELDER, 2_000_000, last_season=60)]
    market = [_p(3, "Crack", Position.MIDFIELDER, 3_000_000, last_season=228),
              _p(4, "Bueno", Position.MIDFIELDER, 3_000_000, last_season=190)]
    out = optimize_squad(_Client(mine, market, balance=9_000_000))
    assert out.count("Crack") == 1 and out.count("Bueno") == 1


def test_only_clauses_that_can_be_paid_now_are_suggested():
    client = demo_client()
    catalog = client.get_all_players()
    targets = clause_opportunities(client, catalog, budget=200_000_000, max_items=1000)
    locked = {pid for pid, contract in client._session.contract.items() if contract.get("clauseLockedUntil")}
    rivals = {pid for pid, owner in client._session.owner.items() if owner != MY_TEAM}
    assert locked <= rivals                                   # hay al menos un fichaje reciente…
    assert targets and not locked & {t.player.id for t in targets}  # …y no se propone
    assert not any(t.clause > 1_000_000 for t in
                   clause_opportunities(client, catalog, budget=2_000_000, max_items=1000))
    assert all(t.expected_points >= 2 for t in targets)       # ni a suplentes, por baratos que sean


def test_no_clauses_where_the_league_does_not_allow_paying_them():
    client = demo_client(DemoApi(settings={"clause": "marketValue"}))
    catalog = client.get_all_players()
    assert clause_opportunities(client, catalog, budget=200_000_000) == []
    assert clause_risks(client, catalog, client.get_my_team()) == []


def test_optimize_no_move_when_budget_insufficient():
    mine = [_p(1, "MiFlojo", Position.MIDFIELDER, 1_000_000, last_season=76)]
    market = [_p(2, "Carisimo", Position.MIDFIELDER, 50_000_000, last_season=300)]
    out = optimize_squad(_Client(mine, market, balance=100_000))  # no llega
    assert "No veo mejoras" in out

