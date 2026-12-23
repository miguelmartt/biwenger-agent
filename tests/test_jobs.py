"""Los trabajos programados, contra la liga ficticia: que ninguno falle y que cada uno actúe solo
cuando toca."""
from __future__ import annotations

import logging

import pytest

from core import services
from data.db import get_setting, get_training_data, pending_actuals, set_setting
from demo.api import DAY, MY_TEAM, DemoApi, demo_client
from scheduler import jobs
from scheduler.health import LABELS


def _world(monkeypatch, api):
    """Esa liga ficticia puesta en los trabajos, y lo que se manda por Telegram."""
    sent: list[str] = []
    monkeypatch.setattr(jobs, "client", demo_client(api))
    monkeypatch.setattr(jobs, "send_message", lambda text, buttons=None: sent.append(str(text)) or True)
    return api, sent


@pytest.fixture()
def world(monkeypatch):
    return _world(monkeypatch, DemoApi())


def _at(monkeypatch, api, seconds_before: float):
    """Pone el reloj a esos segundos del primer partido de la jornada."""
    moment = api.active["start"] - seconds_before
    monkeypatch.setattr(jobs.time, "time", lambda: moment)


def test_every_job_works(world, monkeypatch, caplog):
    monkeypatch.setattr("core.services.rounds.ACTUALS_PAUSE", 0)
    api, sent = world
    scheduler = jobs.build_scheduler()
    assert {job.id for job in scheduler.get_jobs()} == set(LABELS)  # todos saben contar que fallan
    _at(monkeypatch, api, 3600)
    set_setting("auto_lineup", "on")
    with caplog.at_level(logging.WARNING):
        for job in scheduler.get_jobs():
            job.func()
        for extra in (jobs.job_suggest_lineup, jobs.job_economy_report, jobs.job_quiniela):
            extra()
    assert [r.message for r in caplog.records] == []
    assert any(text.startswith("📊 Jornada 16") for text in sent)
    assert any("MODO PRUEBA: pondría tu alineación" in text for text in sent)


def test_summary_is_repeated_until_it_arrives(world, monkeypatch):
    # Si Telegram falla, el resumen no se da por mandado: se intenta en la siguiente pasada.
    _, sent = world
    monkeypatch.setattr(jobs, "send_message", lambda text, buttons=None: False)
    jobs.job_postmatch()
    assert get_setting("last_summary_round") is None
    monkeypatch.setattr(jobs, "send_message", lambda text, buttons=None: sent.append(text) or True)
    jobs.job_postmatch()
    jobs.job_postmatch()
    assert len(sent) == 1 and get_setting("last_summary_round") == "5016"


@pytest.mark.parametrize("between_rounds", [False, True])  # Biwenger puede tardar en activar la siguiente
@pytest.mark.parametrize("before, saved", [(2 * DAY, False), (DAY - 60, True), (600, True), (-60, False)])
def test_predictions_are_saved_the_day_before_the_round(world, monkeypatch, before, saved, between_rounds):
    api, _ = world
    api.between_rounds = between_rounds
    _at(monkeypatch, api, before)
    jobs.job_save_predictions()
    assert bool(pending_actuals()) is saved


@pytest.mark.parametrize("between_rounds", [False, True])
@pytest.mark.parametrize("before, acts", [(5 * 3600, False), (3 * 3600, True), (-60, False)])
def test_auto_lineup_only_acts_before_the_first_game(world, monkeypatch, before, acts, between_rounds):
    api, sent = world
    api.between_rounds = between_rounds
    set_setting("auto_lineup", "on")
    _at(monkeypatch, api, before)
    jobs.job_auto_lineup()
    assert bool(sent) is acts


@pytest.mark.parametrize("split, acts", [("end", False), ("split", True)])
def test_auto_lineup_in_a_late_part(monkeypatch, split, acts):
    # Solo si la liga divide las jornadas: si no, puntúa con el once con el que la empezaste.
    api, sent = _world(monkeypatch, DemoApi(late_part=True, settings={"splitRound": split}))
    set_setting("auto_lineup", "on")
    _at(monkeypatch, api, 3 * 3600)
    jobs.job_auto_lineup()
    assert bool(sent) is acts


def test_live_tracking_in_a_late_part_follows_the_eleven_that_scores(monkeypatch):
    # El que alineaste al empezar la jornada, aunque lo hayas vendido. Ni el que has fichado después, que no
    # puntúa, ni lo que pasó hace semanas en los otros partidos.
    api, sent = _world(monkeypatch, DemoApi(late_part=True))
    sold, other, *eleven = api.lineups[(5008, MY_TEAM)]["players"]
    signed = next(pid for pid, m in api.owner.items() if m == MY_TEAM and pid not in (sold, other, *eleven))
    api.owner[sold] = 102
    for pid, rnd in ((sold, api.active), (signed, api.active), (other, api.rounds[7])):
        game = rnd["games"][0]
        api.players[pid]["team"] = game["home"]
        api.players[pid]["reports"].append({"round": rnd, "game": game, "home": True, "status": "ok", "goals": 1,
                                            "points": {"1": 9, "2": 9, "5": 9}})
    _at(monkeypatch, api, -600)
    jobs.job_live_tracking()
    assert len(sent) == 1 and "GOL" in sent[0] and api.players[sold]["name"] in sent[0]


def test_predictions_get_their_real_points(monkeypatch):
    """El ciclo que en la 1.0 no llegaba a cerrarse: predecir, jugar, apuntar lo real y resumir."""
    before = demo_client(DemoApi(played=15))
    assert services.save_predictions_for_round(before) > 20
    api = DemoApi(played=16)
    after = demo_client(api)
    from core.services.rounds import record_round_points
    done = record_round_points(after, limit=1000, pause=0)
    rows = get_training_data()
    assert done == len(rows) > 20 and pending_actuals() == {}
    for row in rows:
        reports = [r for r in api.players[int(row.player_id)]["reports"] if r["round"]["id"] == 5016]
        assert row.actual == sum(r["points"]["5"] for r in reports if r["points"])
    assert "esperaba" in services.postmatch_message(after)


def test_points_are_asked_little_by_little(monkeypatch):
    services.save_predictions_for_round(demo_client(DemoApi(played=15)))
    waiting = len(pending_actuals())
    from core.services.rounds import record_round_points
    assert record_round_points(demo_client(), limit=5, pause=0) == 5
    assert len(pending_actuals()) == waiting - 5


def test_live_tracking_asks_nothing_without_games(world, monkeypatch):
    api, sent = world
    monkeypatch.setattr(jobs.client, "get_my_team", lambda: pytest.fail("no hay partido: no hace falta"))
    jobs.job_live_tracking()
    assert sent == [] and api.owner[next(p for p, m in api.owner.items() if m == MY_TEAM)] == MY_TEAM
