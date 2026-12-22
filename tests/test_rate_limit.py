"""Pedir lo justo a Biwenger y, cuando dice que son demasiadas peticiones (429), parar en vez de insistir."""
from __future__ import annotations

import requests

from core import services
from core.services import rounds
from data.db import save_predictions
from demo.api import MY_TEAM, DemoApi, demo_client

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
