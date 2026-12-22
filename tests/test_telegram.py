"""Tests del envío a Telegram: el troceo de mensajes largos, qué se reintenta y qué no (un mensaje
nunca llega dos veces) y si se sabe que ha llegado."""
from __future__ import annotations

import dataclasses
import re

import pytest
import requests
from urllib3.exceptions import MaxRetryError, NewConnectionError

import bot.telegram_bot as telegram
from bot.telegram_bot import TELEGRAM_MAX, Html, _split_html, _split_text, send_message


def test_short_message_single_chunk():
    assert _split_text("hola") == ["hola"]


def test_long_message_split_under_limit():
    text = "\n".join(f"linea {i}" for i in range(2000))  # muy largo
    parts = _split_text(text, limit=1000)
    assert len(parts) > 1
    assert all(len(p) <= 1000 for p in parts)
    # No se pierde contenido (todas las líneas siguen ahí).
    assert "\n".join(parts).count("linea ") == 2000


def test_giant_single_line_is_hard_split():
    parts = _split_text("x" * 2500, limit=1000)
    assert all(len(p) <= 1000 for p in parts)
    assert "".join(parts) == "x" * 2500


def test_long_html_is_split_into_valid_pieces():
    # Al cortar por medio de un <pre>, cada trozo cierra lo que deja abierto y el siguiente lo reabre.
    text = "<b>Tabla</b>\n<pre>" + "\n".join(f"fila {i} &amp; más" for i in range(900)) + "</pre>\n<b>Fin</b>"
    parts = _split_html(text)
    assert len(parts) > 1 and all(len(p) <= TELEGRAM_MAX for p in parts)
    for part in parts:
        opened = []
        for closing, tag in re.findall(r"<(/?)([a-z]+)>", part):
            if closing:
                assert opened.pop() == tag
            else:
                opened.append(tag)
        assert opened == []
    assert "".join(parts).count("fila ") == 900


class _Resp:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code, self._payload, self.text = status, payload or {}, text

    def json(self):
        return self._payload


REFUSED = requests.exceptions.ConnectionError(
    MaxRetryError(None, "/bot", reason=NewConnectionError(None, "Connection refused")))


@pytest.fixture()
def wire(monkeypatch):
    """Telegram de mentira: `wire(respuestas…)` devuelve los envíos y las esperas que se hacen."""
    monkeypatch.setattr(telegram, "settings", dataclasses.replace(
        telegram.settings, telegram_bot_token="1:prueba", telegram_chat_id="1001"))

    def start(*outcomes):
        posts, waits = [], []

        def post(url, json=None, timeout=None):
            posts.append(json)
            outcome = outcomes[min(len(posts), len(outcomes)) - 1]
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        monkeypatch.setattr(telegram.requests, "post", post)
        monkeypatch.setattr(telegram.time, "sleep", waits.append)
        return posts, waits
    return start


def test_message_is_repeated_only_if_it_never_left(wire):
    posts, waits = wire(REFUSED, requests.exceptions.ConnectTimeout("no conecta"), _Resp())
    assert send_message("hola") is True
    assert len(posts) == 3 and waits == [2, 4]


def test_message_that_may_have_arrived_is_not_repeated(wire):
    # Se cortó esperando la respuesta: puede que ya lo tengas. Mejor uno de menos que dos iguales.
    posts, waits = wire(requests.exceptions.ReadTimeout("lento"), _Resp())
    assert send_message("hola") is False
    assert len(posts) == 1 and waits == []


def test_waits_what_telegram_asks_for(wire):
    posts, waits = wire(_Resp(429, {"parameters": {"retry_after": 7}}), _Resp())
    assert send_message("hola") is True
    assert len(posts) == 2 and waits == [7]


def test_does_not_block_the_bot_if_telegram_asks_for_too_long(wire):
    posts, waits = wire(_Resp(429, {"parameters": {"retry_after": 600}}))
    assert send_message("hola") is False
    assert len(posts) == 1 and waits == []


def test_gives_up_after_a_few_server_errors(wire):
    posts, _ = wire(_Resp(502, text="<html>"))
    assert send_message("hola") is False
    assert len(posts) == telegram.SEND_ATTEMPTS


def test_rejected_html_is_sent_as_plain_text(wire):
    posts, _ = wire(_Resp(400, text="Bad Request: can't parse entities"), _Resp())
    assert send_message(Html("<b>Hola</b> &amp; adiós")) is True
    assert posts[0]["parse_mode"] == "HTML"
    assert posts[1]["text"] == "Hola & adiós" and "parse_mode" not in posts[1]


def test_buttons_go_only_in_the_last_piece(wire):
    posts, _ = wire(_Resp())
    assert send_message("\n".join(["línea"] * 2000), [("Menú", "cmd:menu")]) is True
    assert len(posts) > 1
    assert ["reply_markup" in p for p in posts] == [False] * (len(posts) - 1) + [True]


def test_not_configured_is_not_a_delivery():
    assert send_message("hola") is False
