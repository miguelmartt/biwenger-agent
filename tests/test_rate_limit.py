"""Pedir lo justo a Biwenger y, cuando dice que son demasiadas peticiones (429), parar en vez de insistir."""
from __future__ import annotations

import collections
import dataclasses
import logging
import time
from datetime import datetime, timedelta

import pytest
import requests

from bot.commands import handle_command
from core import services
from core.client import PUBLIC_BASE, BiwengerRateLimited
from core.services import rounds
from core.session import DEFAULT_PAUSE, MAX_PAUSE, PAUSE_KEY
from data.db import add_snipe_target, get_setting, save_predictions, set_setting
from demo.api import MY_TEAM, DemoApi, DemoResponse, demo_client
from scheduler import jobs
from scheduler.health import JobHealth

LAST = 5016


def _watch(client, allowed: int = 1000) -> list[str]:
    """Las fichas de jugador que se le van pidiendo a Biwenger, que a partir de `allowed` contesta 429."""
    real, asked = client._request, []

    def request(method, url, **kwargs):
        if "/players/" in url:
            asked.append(url)
            if len(asked) > allowed:
                response = requests.Response()
                response.status_code = 429
                raise requests.HTTPError("429 Client Error", response=response)
        return real(method, url, **kwargs)

    client._request = request
    return asked


def test_price_histories_are_asked_once_a_day():
    api = DemoApi()
    client = demo_client(api)
    asked = _watch(client)
    services.economy_report(client)
    first = len(asked)
    assert first > 0
    services.economy_report(client)
    services.sell_recommendations(client)
    assert len(asked) == first
    pid = client.get_my_team().player_ids[0]
    api.players[pid]["price"] += 10_000  # un precio nuevo: su histórico de antes ya no vale
    client._competition_cache = None
    services.economy_report(client)
    assert asked[first:] == [asked[0]] and asked[0].endswith(f"/{pid}")


def test_the_market_is_still_shown_without_all_the_histories():
    client = demo_client()
    asked = _watch(client, allowed=2)
    mine = len(client.get_my_team().player_ids)
    assert services.economy_report(client).as_text().startswith("📊")
    assert mine > 3 and len(asked) == 4  # dos que sí y, en cada grupo (los tuyos y el mercado), una que no


def test_summary_says_whose_points_are_missing():
    client = demo_client()
    asked = _watch(client, allowed=5)
    text = rounds.postmatch_message(client)
    assert "no me ha dado los puntos de 6 de tus titulares" in text and len(asked) == 6


def test_learning_goes_on_where_it_stopped():
    api = DemoApi()
    client = demo_client(api)
    save_predictions(LAST, [{"player_id": pid, "base": 4, "difficulty": None, "chance": 1, "predicted": 4.0,
                             "reference": None} for pid in api.lineups[(LAST, MY_TEAM)]["players"]])
    asked = _watch(client, allowed=3)
    assert rounds.record_round_points(client, pause=0) == 3 and len(asked) == 4
    assert rounds.record_round_points(demo_client(api), pause=0) == 8


# --------------------------------------------------------------------------- #
# La pausa que pide Biwenger
# --------------------------------------------------------------------------- #
class _Limited(DemoApi):
    """La liga ficticia con un tope de peticiones por cuenta: al pasarse contesta 429 y a qué hora vuelve."""

    def __init__(self, allowed: int = 0, reset: object = "", closed: bool = False) -> None:
        super().__init__()
        self.allowed, self.reset, self.closed = allowed, reset, closed
        self.asked: list[tuple[str, str, dict]] = []

    def request(self, method, url, headers=None, **kwargs):
        self.asked.append((method, url, headers or {}))
        if url.startswith(PUBLIC_BASE) and self.closed:
            return DemoResponse(403)
        if "Authorization" not in (headers or {}):  # la quitan a propósito las peticiones sin cuenta
            self.allowed -= 1
            if self.allowed < 0:
                response = DemoResponse(429)
                response.headers = {"x-rate-limit-reset": str(self.reset)}
                return response
        return super().request(method, url, **kwargs)

    def with_account(self) -> list[str]:
        return [url for _, url, headers in self.asked if "Authorization" not in headers]


def test_nothing_else_is_asked_until_the_time_biwenger_says():
    reset = int(time.time()) + 8 * 3600
    api = _Limited(reset=reset)
    with pytest.raises(BiwengerRateLimited) as limited:
        demo_client(api).get_balance()
    assert limited.value.until == reset and len(api.asked) == 1  # una vez, sin repetir
    other = demo_client(api)  # el bot y los trabajos tienen cada uno su cliente, y un reinicio empieza otro
    for action in (other.get_market, lambda: other._request("POST", "https://biwenger.as.com/api/v2/offers"),
                   other.get_leagues, other.login):
        with pytest.raises(BiwengerRateLimited, match="hasta las"):
            action()
    assert len(api.asked) == 1 and api.writes == []

    set_setting(PAUSE_KEY, str(int(time.time()) - 1))  # llega la hora
    api.allowed = 5
    assert other.get_balance() > 0


@pytest.mark.parametrize("reset, seconds", [("", DEFAULT_PAUSE), ("raro", DEFAULT_PAUSE), (12, DEFAULT_PAUSE),
                                            (int(time.time()) + 90 * 86_400, MAX_PAUSE)])
def test_a_strange_time_is_not_taken_literally(reset, seconds):
    with pytest.raises(BiwengerRateLimited):
        demo_client(_Limited(reset=reset)).get_balance()
    assert abs(int(get_setting(PAUSE_KEY)) - time.time() - seconds) < 5


def test_public_data_goes_without_the_account_even_during_the_pause():
    set_setting(PAUSE_KEY, str(int(time.time()) + 3600))
    api = _Limited()
    client = demo_client(api)
    assert len(client.get_all_players()) > 300 and client.get_coming_round()["name"] == "Jornada 17"
    assert client.get_player(101).name and client.get_round_results(LAST)
    assert api.with_account() == []
    hidden = {"Authorization", "X-League", "X-User"}
    assert all(url.startswith(PUBLIC_BASE) and hidden <= {k for k, v in headers.items() if v is None}
               for _, url, headers in api.asked)


def test_public_data_has_a_second_door():
    # Cloudflare cierra el paso a algunos servidores: el mismo dato, y también sin cuenta, de la API.
    api = _Limited(closed=True)
    assert demo_client(api).get_round_results(LAST)
    assert [url.split("/api")[0] for _, url, _ in api.asked] == ["https://cf.biwenger.com", "https://biwenger.as.com"]
    assert api.with_account() == []


def test_one_notice_for_every_job_and_one_when_it_is_over():
    sent: list[str] = []
    health = JobHealth(sent.append)
    until = int(time.time()) + 3600
    for second in range(3):
        for job in ("sync_state", "sniper", "daily_report", "token_health"):
            health.on_error(job, BiwengerRateLimited(until + second))
    health.on_success("live_tracking")  # va con datos públicos: no dice nada de la cuenta
    assert len(sent) == 1 and "no admite más peticiones" in sent[0] and "auto-pujas" in sent[0]
    health.on_error("sync_state", BiwengerRateLimited(until + 8 * 3600))
    assert len(sent) == 2  # se ha alargado: hay otra hora que contar
    health.on_success("sync_state")
    health.on_success("sync_state")
    assert len(sent) == 3 and sent[2].startswith("✅")


def test_the_log_keeps_one_line_for_the_whole_pause(caplog):
    log = logging.getLogger("apscheduler.executors.default")  # donde APScheduler apunta los fallos
    for error in (BiwengerRateLimited(int(time.time()) + 3600), RuntimeError("otra cosa")):
        try:
            raise error
        except RuntimeError:
            log.exception("Job raised an exception")
    assert [record.exc_info[1] for record in caplog.records] == [error]


def test_the_bot_says_until_when():
    set_setting(PAUSE_KEY, str(int(time.time()) + 3600))
    text, _ = handle_command("/mercado", demo_client(_Limited()))
    assert text.startswith("⏸️ Biwenger no admite más peticiones") and "Ups" not in text


def test_squads_are_read_again_after_a_change(monkeypatch):
    from core import client as client_module

    monkeypatch.setattr(client_module, "settings", dataclasses.replace(client_module.settings, dry_run=False))
    api = _Limited(allowed=1000)
    client = demo_client(api)
    owner, (pid, info) = next((s.id, item) for s in client.get_rival_squads() for item in s.players.items()
                              if not item[1]["locked_until"])
    asked = len(api.asked)
    client.get_rival_squads()
    assert len(api.asked) == asked  # las de hace un momento valen
    client.pay_clause(pid, info["clause"], owner_id=owner)
    assert all(pid not in squad.players for squad in client.get_rival_squads())


def test_the_daily_digest_keeps_what_it_knew(monkeypatch):
    from data.db import add_pending_rival_moves

    set_setting("cache_compliance", '["Pepe: capitán por encima del tope"]')
    add_pending_rival_moves(["Pepe fichó a Otro"])
    set_setting(PAUSE_KEY, str(int(time.time()) + 3600))
    sent: list[str] = []
    monkeypatch.setattr(jobs, "client", demo_client(_Limited()))
    monkeypatch.setattr(jobs, "send_message", lambda text, *a: sent.append(text) or True)
    jobs.job_rival_digest()
    assert len(sent) == 1 and "Pepe fichó a Otro" in sent[0] and "por encima del tope" in sent[0]


def test_matches_are_followed_with_the_last_known_squad():
    api = _Limited(allowed=1)
    client = demo_client(api)
    mine = client.get_my_team().player_ids
    assert client.get_my_player_ids() == mine and len(api.asked) == 1
    client._players_cache[0] = (0.0, mine)  # ya es de hace rato, y Biwenger no admite más peticiones
    assert client.get_my_player_ids() == mine
    with pytest.raises(BiwengerRateLimited):
        demo_client(api).get_my_player_ids()  # sin haberla leído nunca no hay nada que contar


# --------------------------------------------------------------------------- #
# Lo que gasta el agente
# --------------------------------------------------------------------------- #
def test_matches_and_an_auto_bid_spend_little(monkeypatch):
    """Ocho horas de un sábado con partidos y una auto-puja que cierra a las 20:00, con todos los trabajos a
    su hora. Biwenger admite 500 peticiones por cuenta: la 1.1.0 las gastaba de sobra en este rato."""
    api = _Limited(allowed=10_000)
    friday = datetime.fromtimestamp(api.active["start"], jobs.TZ)
    start = friday.replace(hour=13, minute=0, second=0) + timedelta(days=1)
    clock = [start.timestamp()]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(jobs, "client", demo_client(api))
    monkeypatch.setattr(jobs, "send_message", lambda *a, **k: True)
    api.market_close = int(clock[0]) + 7 * 3600 - 20
    target = api.sales[0]["player"]
    add_snipe_target(target, "Objetivo", api.players[target]["price"], listing_until=api.market_close)

    runs = []
    for job in jobs.build_scheduler().get_jobs():
        at = job.trigger.get_next_fire_time(None, start)
        while job.id != "daily_analysis_boot" and at and at < start + timedelta(hours=8):
            runs.append((at.timestamp(), job.id, job.func))
            at = job.trigger.get_next_fire_time(at, at + timedelta(microseconds=1))
    spent: collections.Counter = collections.Counter()
    for at, name, run in sorted(runs, key=lambda r: r[:2]):
        clock[0], before = at, len(api.with_account())
        run()
        spent[name] += len(api.with_account()) - before

    assert spent["sniper"] == 2, spent         # el mercado y el saldo, justo antes del cierre
    assert spent["live_tracking"] <= 2, spent  # tu plantilla, si aún no se había leído
    assert sum(spent.values()) < 100, spent
