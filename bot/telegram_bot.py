"""Utilidades de Telegram: envío y edición de mensajes (con botones opcionales),
registro del menú de comandos, lectura de updates y respuesta a botones.

Los textos son planos salvo que vengan marcados como `Html(...)`: entonces se envían
con parse_mode HTML (negritas, <code>, <pre>…) y quien los construye escapa los datos.

La URL de la API lleva el token del bot (`/bot<TOKEN>/…`) y requests la copia en el texto
de sus excepciones: aquí los fallos se registran solo con su tipo y su código HTTP, y
`get_updates` lanza un TelegramError limpio en vez de la excepción original.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time

import requests
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from config.settings import settings
from core.redact import describe_error

logger = logging.getLogger(__name__)

API = "https://api.telegram.org"
# Solo mensajes nuevos y clics en botones: ni mensajes editados ni nada más.
ALLOWED_UPDATES = ["message", "callback_query"]


class TelegramError(RuntimeError):
    """Fallo hablando con Telegram, con un texto que no incluye el token. `retry_after`: los
    segundos que Telegram pide esperar, si los dice."""

    def __init__(self, message: str, retry_after: int = 0) -> None:
        super().__init__(message)
        self.retry_after = retry_after


# Un "botón" es (texto_visible, callback_data). Los botones pueden ir como lista plana
# (uno por fila, el formato de siempre) o como lista de filas para ponerlos en cuadrícula.
Button = tuple[str, str]
Buttons = list[Button] | list[list[Button]]


class Html(str):
    """Texto que se envía como HTML de Telegram."""


def grid(buttons: list[Button], columns: int = 2) -> list[list[Button]]:
    """Reparte una lista de botones en filas de `columns`."""
    return [buttons[i:i + columns] for i in range(0, len(buttons), columns)]


def _base() -> str | None:
    if not settings.telegram_bot_token:
        return None
    return f"{API}/bot{settings.telegram_bot_token}"


def _inline_keyboard(buttons: Buttons | None) -> dict | None:
    if not buttons:
        return None
    rows = buttons if isinstance(buttons[0], list) else [[b] for b in buttons]
    return {"inline_keyboard": [[{"text": t, "callback_data": d} for t, d in row] for row in rows]}


# Telegram rechaza mensajes de más de 4096 caracteres; troceamos por debajo.
TELEGRAM_MAX = 4000


_TAG = re.compile(r"<(/?)([a-z]+)[^>]*>")


def _split_html(text: str, limit: int = TELEGRAM_MAX) -> list[str]:
    """Como `_split_text`, pero cada trozo es HTML válido por sí solo: las etiquetas que quedan
    abiertas al cortar (<pre>, <b>…) se cierran y se vuelven a abrir en el siguiente."""
    parts: list[str] = []
    open_tags: list[str] = []
    for chunk in _split_text(text, limit - 100):  # sitio para las etiquetas que se añaden
        start = "".join(f"<{tag}>" for tag in open_tags)
        for closing, tag in _TAG.findall(chunk):
            if not closing:
                open_tags.append(tag)
            elif tag in open_tags:
                open_tags.reverse()
                open_tags.remove(tag)
                open_tags.reverse()
        parts.append(start + chunk + "".join(f"</{tag}>" for tag in reversed(open_tags)))
    return parts


def _split_text(text: str, limit: int = TELEGRAM_MAX) -> list[str]:
    """Parte un texto largo en trozos <= limit, respetando saltos de línea (y, si
    una sola línea es enorme, la corta en crudo)."""
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:  # una línea gigante: córtala en crudo
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        add = (current + "\n" + line) if current else line
        if len(add) > limit:
            chunks.append(current)
            current = line
        else:
            current = add
    if current:
        chunks.append(current)
    return chunks


def _plain(text: str) -> str:
    """HTML → texto plano, por si Telegram rechaza el marcado."""
    return html.unescape(re.sub(r"<[^>]+>", "", text))


# Cuántas veces se intenta un envío, y lo máximo que se espera entre intentos.
SEND_ATTEMPTS = 3
MAX_WAIT = 30


def _retry_after(resp: requests.Response) -> int:
    """Los segundos que Telegram pide esperar tras un 429 (0 si no dice nada)."""
    try:
        return int((resp.json().get("parameters") or {}).get("retry_after") or 0)
    except (AttributeError, TypeError, ValueError):
        return 0


def _never_sent(exc: requests.RequestException) -> bool:
    """¿Falló antes de conectar? Entonces repetir el envío no puede duplicar el mensaje."""
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    reason = exc.args[0] if exc.args else None
    return isinstance(getattr(reason, "reason", reason), (NewConnectionError, ConnectTimeoutError))


def _post(method: str, payload: dict) -> requests.Response | None:
    """Una llamada a Telegram. Se repite si no llegó a salir, si Telegram pide esperar (429) o si
    responde 5xx. Si se cortó a medias no: el mensaje podría llegar dos veces."""
    base = _base()
    if not base:
        return None
    resp = None
    for attempt in range(1, SEND_ATTEMPTS + 1):
        wait = 2 ** attempt
        try:
            resp = requests.post(f"{base}/{method}", json=payload, timeout=10)
            if resp.status_code != 429 and resp.status_code < 500:
                return resp
            wait = _retry_after(resp) or wait
        except requests.RequestException as exc:
            logger.warning("Telegram %s falló: %s", method, describe_error(exc))
            if not _never_sent(exc):
                return None
        if attempt == SEND_ATTEMPTS or wait > MAX_WAIT:
            break
        time.sleep(wait)
    return resp


def _send_with_fallback(method: str, payload: dict, is_html: bool) -> requests.Response | None:
    """Envía; si el HTML no es válido para Telegram, reintenta como texto plano."""
    if is_html:
        payload = {**payload, "parse_mode": "HTML"}
    resp = _post(method, payload)
    if resp is not None and resp.status_code == 400 and is_html and "can't parse entities" in resp.text:
        logger.warning("Telegram rechazó el HTML; lo mando como texto plano")
        payload = {k: v for k, v in payload.items() if k != "parse_mode"}
        payload["text"] = _plain(payload["text"])
        resp = _post(method, payload)
    return resp


def send_message(text: str, buttons: Buttons | None = None) -> bool:
    """Manda un mensaje a tu chat. True si ha llegado entero."""
    if not _base() or not settings.telegram_chat_id:
        logger.warning("Telegram no configurado; mensaje no enviado:\n%s", text)
        return False
    is_html = isinstance(text, Html)
    parts = _split_html(text) if is_html and len(text) > TELEGRAM_MAX else _split_text(text)
    kb = _inline_keyboard(buttons)
    sent = True
    for i, part in enumerate(parts):
        payload = {"chat_id": settings.telegram_chat_id, "text": part,
                   "disable_web_page_preview": True}
        # Los botones solo en el último trozo.
        if kb and i == len(parts) - 1:
            payload["reply_markup"] = kb
        resp = _send_with_fallback("sendMessage", payload, is_html)
        if resp is None or resp.status_code != 200:
            sent = False
            if resp is not None:
                logger.error("Fallo enviando mensaje a Telegram: %s", resp.text[:200])
    return sent


def edit_message(message_id: int, text: str, buttons: Buttons | None = None) -> None:
    """Cambia el texto y los botones de un mensaje ya enviado (el panel no llena el chat).
    Si el texto no cabe en un mensaje, lo manda nuevo."""
    if not _base() or not settings.telegram_chat_id:
        return
    if len(text) > TELEGRAM_MAX:
        send_message(text, buttons)
        return
    payload = {"chat_id": settings.telegram_chat_id, "message_id": message_id, "text": text,
               "disable_web_page_preview": True}
    kb = _inline_keyboard(buttons)
    if kb:
        payload["reply_markup"] = kb
    resp = _send_with_fallback("editMessageText", payload, isinstance(text, Html))
    if resp is not None and resp.status_code != 200 and "message is not modified" not in resp.text:
        logger.warning("No pude editar el mensaje (%s); lo mando nuevo", resp.text[:200])
        send_message(text, buttons)


def send_typing() -> None:
    """«escribiendo…» mientras se calcula algo lento (alineación, mercado)."""
    if settings.telegram_chat_id:
        _post("sendChatAction", {"chat_id": settings.telegram_chat_id, "action": "typing"})


def answer_callback_query(callback_id: str, text: str | None = None) -> None:
    """Confirma a Telegram que recibimos el clic de un botón (quita el 'cargando')."""
    payload = {"callback_query_id": callback_id}
    if text:
        payload["text"] = text
    _post("answerCallbackQuery", payload)


def delete_message(message_id: int | None) -> bool:
    """Borra un mensaje del chat (p. ej. el tuyo con /token <secreto>). True si se borró."""
    if not message_id or not settings.telegram_chat_id:
        return False
    resp = _post("deleteMessage", {"chat_id": settings.telegram_chat_id, "message_id": message_id})
    return resp is not None and resp.status_code == 200


def set_commands(commands: list[tuple[str, str]]) -> None:
    _post("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})


def get_updates(offset: int | None, timeout: int = 30) -> list[dict]:
    """Updates nuevos de Telegram. Con offset=-1 devuelve solo el último y Telegram olvida
    todos los anteriores (así se descarta lo acumulado mientras el bot estaba parado)."""
    base = _base()
    if not base:
        return []
    try:
        resp = requests.get(
            f"{base}/getUpdates",
            params={"offset": offset, "timeout": timeout, "allowed_updates": json.dumps(ALLOWED_UPDATES)},
            timeout=timeout + 10,
        )
    except requests.RequestException as exc:
        raise TelegramError(f"getUpdates falló: {describe_error(exc)}") from None
    if resp.status_code != 200:
        raise TelegramError(f"getUpdates respondió {resp.status_code}", _retry_after(resp))
    return resp.json().get("result", []) or []
