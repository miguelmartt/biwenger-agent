"""Tests de las automatizaciones con límites: alineación auto y cláusula auto.

Lo importante aquí es que NADA se dispara sin que el usuario lo active con /auto,
y que cuando está activado NO se repite (ni la alineación por jornada, ni la
subida de cláusula por jugador). Son las salvaguardas que evitan sorpresas.
"""
from __future__ import annotations

import dataclasses

import pytest

from core import services
from core.models import Player, Position, TeamState
from core.rules import LeagueRules, SpecialRole
from core.services import market
from data.db import get_setting, init_db, set_setting
from demo.api import MY_TEAM, DemoApi, demo_client


@pytest.fixture()
def real_mode(monkeypatch):
    """Las pruebas corren siempre con DRY_RUN; aquí se mira qué pasa sin él, con un cliente falso."""
    import core.client
    import core.services.lineup as lineup
    for module in (market, lineup, core.client):
        monkeypatch.setattr(module, "settings", dataclasses.replace(module.settings, dry_run=False))


def _p(pid, name, pos, price, last_season=190, clause=None):
    return Player(id=pid, name=name, position=pos, price=price,
                  points_last_season=last_season, clause=clause)


class _Client:
    """Cliente falso que registra las llamadas de escritura (para verificar que
    solo se ejecutan cuando toca)."""

    def __init__(self, mine, balance=5_000_000, owned=None, raise_error=None):
        self._mine = mine
        self._balance = balance
        self._owned = owned or {}
        self._raise_error = raise_error
        self.raised: list[tuple[int, int]] = []
        self.lineups: list[tuple] = []
        self.rules = LeagueRules(known=True)

    def get_league_rules(self):
        return self.rules

    def get_all_players(self):
        return {p.id: p for p in self._mine}

    def get_my_team(self):
        return TeamState(team_id=1, name="Mi Equipo FC", balance=self._balance,
                         player_ids=[p.id for p in self._mine], owned=self._owned)

    def get_player(self, pid):
        return {p.id: p for p in self._mine}[pid]

    def clause_raise_cost(self, pid, new_clause, team=None):
        return self.rules.clause_cost(new_clause - self._owned[pid]["clause"])

    def raise_clause(self, pid, amount, max_cost=None):
        assert max_cost == self.clause_raise_cost(pid, amount)
        self.raised.append((pid, amount))
        if self._raise_error:
            raise self._raise_error

    def set_lineup(self, *args, **kwargs):
        self.lineups.append(args)


def _turn_on_auto_clause():
    from bot.actions import handle_callback
    handle_callback("toggle:auto_clause:on", client=None)


# --------------------------------------------------------------------------- #
# Gating: por defecto TODO está apagado (el bot no actúa sin permiso).
# --------------------------------------------------------------------------- #
def test_auto_lineup_off_by_default():
    init_db()
    client = _Client([_p(1, "A", Position.FORWARD, 1_000_000)])
    assert services.auto_set_lineup(client) is None
    assert client.lineups == []  # no tocó nada


def test_auto_clause_off_by_default():
    init_db()
    catalog = {1: _p(1, "A", Position.FORWARD, 1_000_000)}
    client = _Client([catalog[1]])
    team = client.get_my_team()
    assert services.auto_raise_clauses(client, catalog, team) == []
    assert client.raised == []


# --------------------------------------------------------------------------- #
# El toggle (botón /auto) persiste el ajuste correctamente.
# --------------------------------------------------------------------------- #
def test_toggle_persists_setting():
    init_db()
    from bot.actions import handle_callback

    text, _ = handle_callback("toggle:auto_lineup:on", client=None)
    assert get_setting("auto_lineup") == "on"
    assert "activada" in text

    text, _ = handle_callback("toggle:auto_lineup:off", client=None)
    assert get_setting("auto_lineup") == "off"
    assert "desactivada" in text


# --------------------------------------------------------------------------- #
# Auto-cláusula: cuando está ON, sube la de un crack vulnerable UNA sola vez.
# --------------------------------------------------------------------------- #
def _vulnerable_crack(pid=1, name="Crack"):
    # Crack (5 pts/j) con cláusula muy por debajo de 1.4x su precio -> vulnerable.
    crack = _p(pid, name, Position.FORWARD, 10_000_000, last_season=190)
    return crack, {pid: {"clause": 11_000_000, "price": 10_000_000}}  # 1.1x < 1.4x -> riesgo


def test_auto_clause_raises_once_when_on(real_mode):
    init_db()
    _turn_on_auto_clause()
    crack, owned = _vulnerable_crack()
    catalog = {1: crack}
    # Subir de 11 M a 20 M: 9 M de subida, que caben en 30 M - 1 M de colchón.
    client = _Client([crack], owned=owned, balance=30_000_000)
    team = client.get_my_team()

    msgs = services.auto_raise_clauses(client, catalog, team)
    assert len(client.raised) == 1
    assert client.raised[0][0] == 1
    assert msgs and "Crack" in msgs[0] and "por 9.000.000€" in msgs[0]

    # Segunda pasada: ya está marcada, no debe repetir.
    msgs2 = services.auto_raise_clauses(client, catalog, team)
    assert client.raised == [(1, 20_000_000)]  # sigue habiendo UNA sola subida
    assert msgs2 == []


def test_auto_clause_left_on_from_an_old_version_is_switched_off():
    # Hasta la 1.0 lo normal es que no gastara nada; ahora sí, así que hay que volver a encenderla.
    init_db()
    set_setting("auto_clause", "on")
    crack, owned = _vulnerable_crack()
    client = _Client([crack], owned=owned, balance=30_000_000)
    (message,) = services.auto_raise_clauses(client, {1: crack}, client.get_my_team())
    assert "vuelve a encenderla tú en /auto" in message
    assert get_setting("auto_clause") == "off" and client.raised == []
    assert services.auto_raise_clauses(client, {1: crack}, client.get_my_team()) == []


def test_auto_clause_simulated_does_not_count_as_done(monkeypatch):
    # Con DRY_RUN lo cuenta como simulado; al pasar a modo real la sube de verdad.
    init_db()
    _turn_on_auto_clause()
    crack, owned = _vulnerable_crack()
    client = _Client([crack], owned=owned, balance=30_000_000)
    (message,) = services.auto_raise_clauses(client, {1: crack}, client.get_my_team())
    assert "MODO PRUEBA" in message and "no he tocado nada" in message
    assert services.auto_raise_clauses(client, {1: crack}, client.get_my_team()) == []

    monkeypatch.setattr(market, "settings", dataclasses.replace(market.settings, dry_run=False))
    set_setting(services.AUTO_CLAUSE_DAY_KEY, "2000-01-01:1")
    (message,) = services.auto_raise_clauses(client, {1: crack}, client.get_my_team())
    assert "He subido" in message


def test_auto_clause_does_nothing_where_clauses_cannot_be_paid():
    init_db()
    _turn_on_auto_clause()
    crack, owned = _vulnerable_crack()
    client = _Client([crack], owned=owned, balance=30_000_000)
    client.rules = LeagueRules(known=True, clause_mode="disabled")
    assert services.auto_raise_clauses(client, {1: crack}, client.get_my_team()) == []


def test_auto_clause_skips_well_protected_player():
    init_db()
    _turn_on_auto_clause()
    # Cláusula alta (3x el precio) -> no es vulnerable, no se toca.
    crack = _p(1, "Blindado", Position.FORWARD, 10_000_000, last_season=190)
    catalog = {1: crack}
    owned = {1: {"clause": 30_000_000, "price": 10_000_000}}
    client = _Client([crack], owned=owned)
    team = client.get_my_team()

    assert services.auto_raise_clauses(client, catalog, team) == []
    assert client.raised == []


def test_auto_clause_respects_balance_minus_margin():
    # 9 M de subida y solo 5 M de saldo (4 M sin el colchón): no se toca.
    init_db()
    _turn_on_auto_clause()
    crack, owned = _vulnerable_crack()
    client = _Client([crack], owned=owned, balance=5_000_000)
    assert services.auto_raise_clauses(client, {1: crack}, client.get_my_team()) == []
    assert client.raised == []
    assert get_setting("autoclause_1") is None  # se vuelve a mirar cuando haya saldo


def test_auto_clause_daily_cap():
    # Dos cracks vulnerables y saldo de sobra: con el tope por defecto (1 al día) solo uno.
    init_db()
    _turn_on_auto_clause()
    a, owned_a = _vulnerable_crack(1, "A")
    b, owned_b = _vulnerable_crack(2, "B")
    client = _Client([a, b], owned={**owned_a, **owned_b}, balance=100_000_000)
    team = client.get_my_team()
    services.auto_raise_clauses(client, {1: a, 2: b}, team)
    services.auto_raise_clauses(client, {1: a, 2: b}, team)  # la pasada de media hora después
    assert len(client.raised) == 1


def test_auto_clause_failure_is_not_retried_every_run():
    init_db()
    _turn_on_auto_clause()
    crack, owned = _vulnerable_crack()
    client = _Client([crack], owned=owned, balance=30_000_000, raise_error=RuntimeError("404"))
    team = client.get_my_team()
    first = services.auto_raise_clauses(client, {1: crack}, team)
    assert first and "No lo reintentaré" in first[0]
    assert get_setting("autoclause_1") == "failed"
    # Al día siguiente (contador a cero) tampoco se reintenta ese jugador.
    set_setting(services.AUTO_CLAUSE_DAY_KEY, "2000-01-01:1")
    assert services.auto_raise_clauses(client, {1: crack}, team) == []
    assert len(client.raised) == 1


# --------------------------------------------------------------------------- #
# Alineación automática, contra la liga ficticia (demo/api.py)
# --------------------------------------------------------------------------- #
def test_auto_lineup_sets_it_once_per_round(real_mode):
    init_db()
    set_setting("auto_lineup", "on")
    client = demo_client()
    message = services.auto_set_lineup(client)
    assert "He puesto tu alineación óptima" in message
    ((method, path, params, body),) = client._session.writes
    assert (method, path, params) == ("PUT", "/user", {"fields": "*,lineup(date)"})
    lineup = body["lineup"]
    assert len(lineup["playersID"]) == 11 and lineup["captain"] in lineup["playersID"]
    assert lineup["captain"] != lineup["striker"]

    assert services.auto_set_lineup(client) is None  # la misma jornada no se repite
    assert len(client._session.writes) == 1


def test_auto_lineup_keeps_quiet_if_it_is_already_the_best(real_mode):
    init_db()
    set_setting("auto_lineup", "on")
    client = demo_client()
    services.auto_set_lineup(client)
    set_setting("lineup_set_round", "")
    assert "ya es la mejor" in services.auto_set_lineup(client)
    assert len(client._session.writes) == 1


def test_auto_lineup_simulated_does_not_count_as_done(monkeypatch):
    import core.client
    import core.services.lineup as lineup

    init_db()
    set_setting("auto_lineup", "on")
    client = demo_client()
    assert "MODO PRUEBA" in services.auto_set_lineup(client)
    assert client._session.writes == [] and services.auto_set_lineup(client) is None
    for module in (lineup, core.client):  # se pasa a modo real en la misma jornada
        monkeypatch.setattr(module, "settings", dataclasses.replace(module.settings, dry_run=False))
    assert "He puesto" in services.auto_set_lineup(client)


def test_auto_lineup_never_spends_credits_in_a_free_league(real_mode):
    # En una liga gratuita cambiar de capitán o de ariete cuesta créditos: se quedan los de antes.
    init_db()
    set_setting("auto_lineup", "on")
    api = DemoApi(league_type="free")
    before = dict(api.my_lineup)
    message = services.auto_set_lineup(demo_client(api))
    assert "He puesto" in message
    ((_, _, _, body),) = api.writes
    assert body["lineup"].get("captain") in (None, before["captain"])
    assert body["lineup"].get("striker") in (None, before["striker"])
    assert body["lineup"]["type"] in ("4-4-2", "4-3-3", "3-5-2", "3-4-3", "5-3-2", "5-4-1", "4-5-1")


def test_auto_lineup_does_not_act_without_the_league_rules(real_mode):
    init_db()
    set_setting("auto_lineup", "on")
    client = demo_client()
    client.get_league_rules = lambda: LeagueRules()  # no se han podido leer
    with pytest.raises(RuntimeError, match="reglas de tu liga"):
        services.auto_set_lineup(client)
    assert client._session.writes == [] and get_setting("lineup_set_round") is None


def test_if_the_league_divides_the_gameweek_whoever_plays_that_part_goes_first():
    api = DemoApi(late_part=True, settings={"splitRound": "split"})
    playing = [team for game in api.active["games"] for team in (game["home"], game["away"])]
    idle = [team for team in api.strength if team not in playing]
    mine = sorted((p for p in api.players.values() if api.owner.get(p["id"]) == MY_TEAM), key=lambda p: -p["quality"])
    for i, p in enumerate(mine):
        p.update(status="ok", team=idle[i % len(idle)])
    worst = {p["position"]: p for p in mine}  # solo juega el peor de cada línea: aun así, va en el once
    for p, team in zip(worst.values(), playing, strict=True):
        p["team"] = team
    result = services.plan_lineup(demo_client(api)).result
    assert {p["id"] for p in worst.values()} <= {p.id for p in result.starters}
    assert result.captain.team_id in playing and result.striker.team_id in playing and result.holes == 0


def test_captain_respects_the_price_limit_of_the_league():
    rules = LeagueRules(known=True, extras_included=True, captain=SpecialRole(True, max_price=1_000_000))
    client = demo_client()
    client.get_league_rules = lambda: rules
    captain = services.plan_lineup(client).result.captain
    assert captain is None or captain.price <= 1_000_000
