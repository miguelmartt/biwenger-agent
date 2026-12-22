"""Carga de configuración centralizada desde variables de entorno (.env)."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    """Un sí o no del entorno. Vacío o con algo que no se entiende vale el valor por defecto: así un
    DRY_RUN mal escrito deja el modo prueba, nunca el real."""
    value = os.getenv(name, "").strip().lower()
    if value in {"1", "true", "yes", "y", "on", "si", "sí"}:
        return True
    if value in {"0", "false", "no", "n", "off"}:
        return False
    return default


def _int(name: str, default: int) -> int:
    """Un número entero del entorno. Admite separadores de miles (1.000.000 o 1_000_000)."""
    value = os.getenv(name, "").strip()
    if not value:
        return default
    try:
        return int(re.sub(r"[._\s]", "", value))
    except ValueError:
        raise SystemExit(f"{name} tiene que ser un número entero, no «{value}». Revisa el .env.") from None


@dataclass(frozen=True)
class Settings:
    biwenger_email: str = os.getenv("BIWENGER_EMAIL", "")
    biwenger_password: str = os.getenv("BIWENGER_PASSWORD", "")
    # Token de sesión (JWT) para cuentas con login social (Google/Facebook/Apple),
    # que no tienen contraseña propia de Biwenger. Si está puesto, se usa este
    # token directamente y se omite el login por email/contraseña.
    biwenger_token: str = os.getenv("BIWENGER_TOKEN", "")
    biwenger_league_id: str = os.getenv("BIWENGER_LEAGUE_ID", "")
    biwenger_user_id: str = os.getenv("BIWENGER_USER_ID", "")
    biwenger_app_version: str = os.getenv("BIWENGER_APP_VERSION", "")

    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # Opcional: nombre para personalizar el saludo diario. Vacío = saludo genérico.
    owner_name: str = os.getenv("OWNER_NAME", "")

    database_url: str = os.getenv("DATABASE_URL") or "sqlite:///./biwenger.db"

    dry_run: bool = _bool("DRY_RUN", True)
    budget_safety_margin: int = _int("BUDGET_SAFETY_MARGIN", 1_000_000)
    # Tope de subidas de cláusula automáticas (/auto) que se intentan al día, salgan bien o mal.
    auto_clause_max_per_day: int = _int("AUTO_CLAUSE_MAX_PER_DAY", 1)


settings = Settings()
