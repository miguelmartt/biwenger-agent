"""Comprueba la instalación (python main.py --check): la configuración, Biwenger y Telegram.

Solo lee: no manda mensajes ni cambia nada en Biwenger. Sirve para saber qué falla antes de dejar el
agente funcionando, y para ver los ids de tus ligas si tienes varias.
"""
from __future__ import annotations

import requests

from config.settings import settings
from core import __version__
from core.client import BiwengerClient
from core.models import TeamState
from core.redact import describe_error, redact
from data.db import engine, init_db

OK, WARN, BAD = "✅", "⚠️ ", "❌"


def _euros(amount: int) -> str:
    return f"{amount:,}€".replace(",", ".")


def _say(icon: str, text: str) -> bool:
    print(f"{icon} {text}")
    return icon != BAD


def _check_mode() -> bool:
    if settings.dry_run:
        return _say(OK, "Modo prueba (DRY_RUN=true): las acciones solo se simulan.")
    return _say(OK, "Modo real (DRY_RUN=false): actúa cuando confirmas con el botón. Colchón que no se toca: "
                    f"{_euros(settings.budget_safety_margin)}.")


def _check_database() -> bool:
    try:
        init_db()
    except Exception as exc:  # noqa: BLE001
        return _say(BAD, f"Base de datos: no puedo escribir en {engine.url.database} ({type(exc).__name__}). "
                         "Mira DATABASE_URL y los permisos de la carpeta.")
    return _say(OK, f"Base de datos: {engine.url.database or 'en memoria'}")


def _check_biwenger(client: BiwengerClient) -> bool:
    try:
        leagues = client.get_leagues()
    except Exception as exc:  # noqa: BLE001
        return _say(BAD, f"Biwenger: no puedo entrar en tu cuenta ({describe_error(exc)}). {redact(str(exc))[:200]}")
    team: TeamState | None = None
    try:
        team, rules = client.get_my_team(), client.get_league_rules()
    except Exception as exc:  # noqa: BLE001
        _say(BAD, f"Biwenger: entro en tu cuenta, pero no leo tu equipo ({describe_error(exc)}). Revisa "
                  "BIWENGER_LEAGUE_ID y BIWENGER_USER_ID (el id de tu equipo, no el de tu cuenta), o déjalos vacíos.")
    mine = client.context()[0]
    for league in leagues:
        used = str(league["id"]) == mine
        _say(OK if used else "  ", f"Liga «{league['name']}» · id {league['id']}" + (" ← la que uso" if used else ""))
    if team is None:
        return False
    _say(OK, f"Equipo «{team.name}»: {len(team.player_ids)} jugadores, {_euros(team.balance)} de saldo")
    if not rules.known:
        return _say(WARN, "No he podido leer las reglas de tu liga: el once saldrá sin capitán ni ariete.")
    extras = "van incluidos" if rules.extras_included else "cuestan créditos, así que el agente no los cambia"
    return _say(OK, f"Reglas de la liga leídas. El capitán y el ariete {extras}.")


def _check_telegram() -> bool:
    if not settings.telegram_bot_token or not settings.telegram_chat_id:
        return _say(BAD, "Telegram: faltan TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID en el .env.")
    base = f"https://api.telegram.org/bot{settings.telegram_bot_token}"
    try:
        me = requests.get(f"{base}/getMe", timeout=10)
        if me.status_code != 200:
            return _say(BAD, f"Telegram: el token del bot no vale ({me.status_code}). Sácalo otra vez de @BotFather.")
        chat = requests.get(f"{base}/getChat", params={"chat_id": settings.telegram_chat_id}, timeout=10)
    except requests.RequestException as exc:
        return _say(BAD, f"Telegram: no responde ({describe_error(exc)}).")
    name = (me.json().get("result") or {}).get("username", "?")
    if chat.status_code != 200:
        return _say(BAD, f"Telegram: el bot @{name} funciona, pero no puede escribirte. Ábrelo en Telegram, pulsa "
                         "«Iniciar» y revisa TELEGRAM_CHAT_ID.")
    if (chat.json().get("result") or {}).get("type") != "private":
        return _say(BAD, "Telegram: TELEGRAM_CHAT_ID es de un grupo o canal. El bot solo atiende a un chat privado.")
    return _say(OK, f"Telegram: el bot @{name} puede escribirte")


def run_check(client: BiwengerClient | None = None) -> bool:
    """Hace todas las comprobaciones y las cuenta. True si está todo bien."""
    print(f"Agente Biwenger {__version__}\n")
    ready = _check_mode() & _check_database()
    ready &= _check_biwenger(client or BiwengerClient())
    ready &= _check_telegram()
    print("\nTodo listo." if ready else "\nHay algo que arreglar: mira las líneas con ❌.")
    return ready
