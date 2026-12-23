"""El modo demo y las opciones de main.py: que todo responda con la liga ficticia, sin salir a la red
y sin tocar la cuenta ni los datos de quien lo prueba."""
from __future__ import annotations

import dataclasses
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

import core.doctor as doctor
import main
from bot import actions
from bot.commands import HANDLERS, handle_command
from bot.polling import press
from core import __version__
from demo import console
from demo.api import MY_TEAM, DemoApi, demo_client

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def no_network(monkeypatch):
    def refuse(*_args, **_kwargs):
        pytest.fail("la demo no puede salir a la red")
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.mark.parametrize("moment, between_rounds", [
    ({"played": 1}, False), ({}, False), ({}, True), ({"late_part": True}, False)])
def test_every_command_answers(no_network, moment, between_rounds):
    api = DemoApi(**moment)
    api.between_rounds = between_rounds
    client = demo_client(api)
    for command in HANDLERS:
        text, _ = handle_command(command, client)
        assert text and "ha fallado" not in text and "None" not in text, f"{command}: {text}"


def test_console(no_network, monkeypatch, capsys):
    typed = iter(["1", "/liga", "99", "/noexiste", "", "salir", "/no-llega"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(typed))
    console.run_demo()
    out = capsys.readouterr().out
    assert "[1] 📋 Parte" in out                       # el menú, con los botones numerados
    assert "Buenos días" in out and "Clasificación" in out
    assert "ningún botón con ese número" in out and "No conozco ese comando" in out
    assert next(typed) == "/no-llega"
    assert "<b>" not in out and "&amp;" not in out


def test_paying_a_clause_from_the_market_button_to_the_end(no_network, monkeypatch):
    """El camino entero de una acción con dinero: lista, confirmación, compra y segundo clic."""
    for module in (actions, sys.modules["core.client"]):
        monkeypatch.setattr(module, "settings", dataclasses.replace(module.settings, dry_run=False))
    api = DemoApi()
    client = demo_client(api)
    _, buttons = handle_command("/mercado", client)
    ask = next(data for _, data in buttons if data.startswith("ask:c:"))
    player, balance = int(ask.split(":")[2]), api.balance[MY_TEAM]
    text, buttons = press(ask, client)
    assert api.players[player]["name"] in text and api.writes == []
    confirm = next(data for row in buttons for _, data in (row if isinstance(row, list) else [row])
                   if data.startswith("do:"))
    press(confirm, client)
    assert api.owner[player] == MY_TEAM and api.balance[MY_TEAM] < balance
    press(confirm, client)  # el mismo botón no vale dos veces
    assert len(api.writes) == 1


def test_console_without_a_keyboard_shows_a_tour(no_network, monkeypatch, capsys):
    def no_keyboard(prompt=""):
        raise EOFError
    monkeypatch.setattr("builtins.input", no_keyboard)
    monkeypatch.setattr(console, "remember_season", lambda: None)
    console.run_demo()
    out = capsys.readouterr().out
    assert all(f"> /{command}" in out for command in console.TOUR) and "Jornada 16" in out


def _run(*args: str, stdin: str = "", **env: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "main.py", *args], cwd=ROOT, input=stdin, capture_output=True,
                          text=True, encoding="utf-8", timeout=90, env={**os.environ, **env})


def test_demo_ignores_your_account_and_your_data(tmp_path):
    database = tmp_path / "real.db"
    done = _run("--demo", stdin="/parte\n/auto\nsalir\n", DATABASE_URL=f"sqlite:///{database.as_posix()}",
                BIWENGER_TOKEN="secreto", BIWENGER_LEAGUE_ID="999", TELEGRAM_BOT_TOKEN="1:secreto",
                TELEGRAM_CHAT_ID="1", OWNER_NAME="Ana")
    assert done.returncode == 0 and done.stderr == ""
    assert "Buenos días" in done.stdout and "Ana" not in done.stdout and "secreto" not in done.stdout
    assert not database.exists()


def test_version():
    assert _run("--version").stdout.strip() == f"biwenger-agent {__version__}"


def test_evaluate(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["main.py", "--evaluate"])
    monkeypatch.setattr(main, "_setup_logging", lambda level: None)
    monkeypatch.setattr(os, "umask", lambda mask: 0)
    assert main.main() == 0
    assert "Aún no tengo predicciones" in capsys.readouterr().out


def test_without_account_nor_telegram_it_does_not_start(caplog):
    assert main.run_agent() == 2
    assert "--demo" in caplog.text and "BIWENGER_TOKEN" in caplog.text


def test_without_account_it_can_be_given_from_the_chat(monkeypatch):
    """Con el bot de Telegram listo arranca igual, para poder mandarle el token con /token."""
    import bot.polling
    import bot.telegram_bot
    import config.settings
    import scheduler.jobs

    sent, started = [], []
    ready = dataclasses.replace(config.settings.settings, telegram_bot_token="1:prueba", telegram_chat_id="1")
    monkeypatch.setattr(config.settings, "settings", ready)
    monkeypatch.setattr(bot.telegram_bot, "send_message", lambda text, buttons=None: sent.append(text) or True)
    monkeypatch.setattr(bot.polling, "run_polling", lambda: started.append("bot"))
    monkeypatch.setattr(scheduler.jobs, "build_scheduler",
                        lambda: type("S", (), {"start": lambda self: started.append("trabajos")})())
    assert main.run_agent() == 0
    assert len(sent) == 1 and "/token" in sent[0]
    assert sorted(started) == ["bot", "trabajos"]


def test_unusable_database_is_explained_without_a_traceback(tmp_path):
    missing = (tmp_path / "no" / "existe" / "x.db").as_posix()
    done = _run("--evaluate", DATABASE_URL=f"sqlite:///{missing}")
    assert done.returncode == 2
    assert "DATABASE_URL" in done.stderr and "Traceback" not in done.stderr


# --------------------------------------------------------------------------- #
# --check
# --------------------------------------------------------------------------- #
class _Telegram:
    """Las dos preguntas que hace el chequeo a Telegram."""

    def __init__(self, me=200, chat=200, kind="private"):
        self.answers = {"getMe": (me, {"username": "mi_bot"}), "getChat": (chat, {"type": kind})}
        self.asked: list[str] = []

    def get(self, url, params=None, timeout=None):
        method = url.rsplit("/", 1)[1]
        self.asked.append(method)
        status, result = self.answers[method]
        return type("R", (), {"status_code": status, "json": lambda _self: {"result": result}})()


@pytest.fixture()
def telegram(monkeypatch):
    monkeypatch.setattr(doctor, "settings", dataclasses.replace(
        doctor.settings, telegram_bot_token="1:secreto", telegram_chat_id="1001"))

    def install(**kwargs) -> _Telegram:
        fake = _Telegram(**kwargs)
        monkeypatch.setattr(doctor.requests, "get", fake.get)
        return fake
    return install


def test_check_when_everything_is_fine(telegram, capsys):
    fake, api = telegram(), DemoApi()
    assert doctor.run_check(demo_client(api)) is True
    out = capsys.readouterr().out
    assert "Todo listo" in out and "← la que uso" in out and "@mi_bot" in out and "van incluidos" in out
    assert fake.asked == ["getMe", "getChat"] and api.writes == []  # solo lee
    assert "secreto" not in out


@pytest.mark.parametrize("answers, hint", [({"me": 401}, "@BotFather"), ({"chat": 400}, "Iniciar"),
                                           ({"kind": "group"}, "chat privado")])
def test_check_explains_what_is_wrong_with_telegram(telegram, capsys, answers, hint):
    telegram(**answers)
    assert doctor.run_check(demo_client()) is False
    assert hint in capsys.readouterr().out


def test_check_explains_what_is_wrong_with_biwenger(telegram, capsys):
    telegram()
    client = demo_client()
    client.get_my_team = lambda: (_ for _ in ()).throw(RuntimeError("401 Invalid user"))
    assert doctor.run_check(client) is False
    out = capsys.readouterr().out
    assert "BIWENGER_USER_ID" in out and "Liga de demostración" in out  # aun así enseña tus ligas


def test_check_in_a_free_league_says_that_extras_cost_credits(telegram, capsys):
    telegram()
    assert doctor.run_check(demo_client(DemoApi(league_type="free"))) is True
    assert "cuestan créditos" in capsys.readouterr().out
