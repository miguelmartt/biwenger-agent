"""Una liga ficticia para probar el agente sin cuenta de Biwenger ni Telegram (main.py --demo)."""
from __future__ import annotations

import os

_BLANK = ("BIWENGER_EMAIL", "BIWENGER_PASSWORD", "BIWENGER_TOKEN", "BIWENGER_LEAGUE_ID", "BIWENGER_USER_ID",
          "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "OWNER_NAME")


def isolate() -> None:
    """Deja el proceso sin credenciales y con la base de datos en memoria, aunque haya un .env de
    verdad al lado. Hay que llamarla antes de importar nada más: la configuración se lee al importarla,
    y lo que ya está en el entorno gana al .env."""
    for name in _BLANK:
        os.environ[name] = ""
    os.environ["DATABASE_URL"] = "sqlite://"
    os.environ.setdefault("DRY_RUN", "true")
