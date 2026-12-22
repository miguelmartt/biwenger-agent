"""Punto de entrada.

  python main.py              arranca el agente: el bot de Telegram y los trabajos programados
  python main.py --demo       lo prueba con una liga ficticia, sin cuenta, sin Telegram y sin red
  python main.py --check      comprueba la configuración, Biwenger y Telegram (solo lee)
  python main.py --evaluate   cuánto acierta el predictor con lo que lleva guardado
  python main.py --once       hace un ciclo (sincronizar, alineación y mercado) y termina
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
import threading

from core import __version__


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Agente para gestionar un equipo de Biwenger desde Telegram.")
    parser.add_argument("--version", action="version", version=f"biwenger-agent {__version__}")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help="prueba el agente con una liga ficticia, sin conexión")
    modes.add_argument("--check", action="store_true", help="comprueba la instalación (solo lee) y termina")
    modes.add_argument("--evaluate", action="store_true", help="dice cuánto acierta el predictor y termina")
    modes.add_argument("--once", action="store_true", help="ejecuta un ciclo manual y termina")
    return parser.parse_args()


def _setup_logging(level: int) -> None:
    """Antes de importar nada que pueda escribir en el log: el filtro que tapa los secretos (el token
    del bot, el token y la contraseña de Biwenger) en todo lo que se registre."""
    from core.redact import install_log_redaction

    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    install_log_redaction()


def run_once() -> None:
    from data.db import init_db
    from scheduler.jobs import job_economy_report, job_suggest_lineup, job_sync_state

    init_db()  # crea las tablas si no existen (en modo scheduler ya lo hace build_scheduler)
    job_sync_state()
    job_suggest_lineup()
    job_economy_report()


def run_agent() -> int:
    from bot.polling import run_polling
    from bot.telegram_bot import send_message
    from config.settings import settings
    from core.session import NO_ACCOUNT, has_account
    from data.db import init_db
    from scheduler.jobs import build_scheduler

    log = logging.getLogger("main")
    # Las tablas (y columnas nuevas) antes de que el bot lea nada de la BD.
    init_db()
    if not has_account():
        log.error("%s Para probarlo sin cuenta: python main.py --demo", NO_ACCOUNT)
        if not (settings.telegram_bot_token and settings.telegram_chat_id):
            return 2
        # Con Telegram listo se puede acabar desde el chat.
        send_message(f"👋 {NO_ACCOUNT} El token también me lo puedes mandar por aquí: /token <tu_token>")
    log.info("Agente Biwenger %s, en modo %s", __version__, "prueba" if settings.dry_run else "real")
    # Bot interactivo (comandos) en un hilo daemon + scheduler en el hilo principal.
    threading.Thread(target=run_polling, daemon=True, name="telegram-polling").start()
    build_scheduler().start()
    return 0


def main() -> int:
    args = _parse_args()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # las consolas de Windows no suelen admitir emojis
            stream.reconfigure(encoding="utf-8", errors="replace")
    # Lo que cree el proceso (la BD SQLite con el token, sus diarios) solo lo lee su dueño.
    os.umask(0o077)

    if args.demo:
        from demo import isolate

        isolate()  # antes de que se lea la configuración: la demo no toca ni tu cuenta ni tus datos
        _setup_logging(logging.ERROR)
        from demo.console import run_demo

        run_demo()
        return 0

    _setup_logging(logging.WARNING if args.check or args.evaluate else logging.INFO)
    from data.db import DatabaseUnavailable

    try:
        return _run(args)
    except DatabaseUnavailable as exc:
        logging.getLogger("main").error("No arranco: %s", exc)
        return 2


def _run(args: argparse.Namespace) -> int:
    if args.check:
        from core.doctor import run_check

        return 0 if run_check() else 1
    if args.evaluate:
        from data.db import init_db
        from learning.tuner import learning_status

        init_db()
        print(learning_status())
        return 0
    if args.once:
        run_once()
        return 0
    return run_agent()


if __name__ == "__main__":
    sys.exit(main())
