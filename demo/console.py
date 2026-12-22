"""El bot en la consola, con la liga ficticia: los mismos comandos y botones que en Telegram."""
from __future__ import annotations

import html
import os
import re
import sys

from bot.commands import handle_command, with_nav
from bot.polling import press
from bot.telegram_bot import Html
from config.settings import settings
from data.db import init_db
from demo.api import demo_client
from demo.season import remember_season

INTRO = """⚽ Modo demo: una liga inventada. Sin cuenta, sin Telegram y sin conexión a internet.
Son los mismos comandos y botones que en Telegram: escribe /parte, /alineacion, /mercado…
o el número de un botón. /help los explica. Para salir, «salir» o Ctrl+C."""
# Lo que se enseña si no hay teclado (por ejemplo, con docker run sin -it).
TOUR = ("parte", "alineacion", "mercado", "resumen")
QUIT = {"salir", "exit", "quit", "q"}


def _plain(text: str, bold: bool) -> str:
    """Un mensaje de Telegram para la consola: negritas de terminal o nada, y sin entidades HTML."""
    if not isinstance(text, Html):
        return text
    text = re.sub(r"</?b>", lambda m: ("\033[0m" if m[0] == "</b>" else "\033[1m") if bold else "", text)
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def _show(text: str, buttons, bold: bool) -> list[str]:
    """Escribe una respuesta con sus botones numerados. Devuelve lo que hace cada botón."""
    print("\n" + _plain(text, bold))
    actions: list[str] = []
    rows = buttons or []
    if rows and not isinstance(rows[0], list):
        rows = [[button] for button in rows]
    for row in rows:
        labels = []
        for label, data in row:
            actions.append(data)
            labels.append(f"[{len(actions)}] {label}")
        print("  " + "   ".join(labels))
    return actions


def _tour(client, bold: bool) -> None:
    print("\nNo hay teclado: te enseño unas cuantas respuestas.")
    for command in TOUR:
        print(f"\n{'─' * 60}\n> /{command}")
        _show(handle_command("/" + command, client)[0], None, bold)


def run_demo() -> None:
    init_db()
    remember_season()
    client = demo_client()
    bold = sys.stdout.isatty() and "NO_COLOR" not in os.environ
    print(INTRO)
    if not settings.dry_run:
        print("DRY_RUN=false: aquí las acciones se hacen de verdad, pero solo en la liga inventada.")

    text, buttons = handle_command("/menu", client)
    actions = _show(text, buttons, bold)
    typed = None
    while True:
        try:
            typed = input("\n> ").strip()
        except EOFError:
            if typed is None:
                _tour(client, bold)
            return
        except KeyboardInterrupt:
            print()
            return
        if typed.lower() in QUIT:
            return
        if typed.isdigit():
            if 0 < int(typed) <= len(actions):
                text, buttons = press(actions[int(typed) - 1], client)
                actions = _show(text, buttons, bold)
            else:
                print("Aquí no hay ningún botón con ese número.")
        elif typed:
            command = typed.split()[0].lstrip("/").lower()
            text, buttons = handle_command("/" + typed.lstrip("/"), client)
            actions = _show(text, with_nav(command, buttons), bold)
