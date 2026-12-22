"""Cliente HTTP no oficial de Biwenger.

Endpoints CONFIRMADOS en vivo inspeccionando una sesión real en
biwenger.as.com. La autenticación y las tres rutas de lectura
(user, market, players) están verificadas devolviendo 200. Las acciones de
escritura (pujar, alinear) están implementadas según la forma documentada por
la comunidad (pablopb3/biwenger-api, jbujalance/biwenger-java-api) y respetan
DRY_RUN: conviene validarlas una vez con una acción pequeña real antes de
confiar en ellas del todo.

## Detalles de autenticación descubiertos
- Base API de la liga:  https://biwenger.as.com/api/v2
- Base datos de LaLiga: https://cf.biwenger.com/api/v2   (público, sin CORS fuera del navegador)
- Login: POST /api/v2/auth/login {email, password} -> {token}  (JWT)
- Headers obligatorios en toda petición autenticada:
    Authorization: Bearer <token>
    X-League:  id de la liga            (p.ej. 123456)
    X-User:    id del EQUIPO en la liga (p.ej. 7654321)  <-- OJO: NO es el id de cuenta
    X-Version: versión actual de la app (p.ej. 631). Si no coincide -> 400 "Old version".
    X-Lang:    "es"
  El id de cuenta NO sirve como X-User: da 401 "Invalid user".
  El X-User correcto es el id del equipo dentro de la liga (viene en el login,
  en lastSession.leagues[].user.id, y lo resuelve auto este cliente).
"""
from __future__ import annotations

import logging
import re

import requests
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from config.settings import settings
from core.redact import register_secret

logger = logging.getLogger(__name__)

API_BASE = "https://biwenger.as.com/api/v2"
CF_BASE = "https://cf.biwenger.com/api/v2"
WEB_URL = "https://biwenger.as.com/"
# La web carga su bundle desde cdn.biwenger.com/app/v<versión>/…: ese número es el X-Version vigente.
APP_VERSION_RE = re.compile(r"cdn\.biwenger\.com/app/v(\d+)")

# Reintentos. Solo se repite lo que no puede hacer nada dos veces:
#  - las lecturas (GET), ante fallos de red, timeouts y errores 5xx/429 de Biwenger;
#  - las escrituras (POST/PUT/DELETE: pujar, pagar una cláusula, vender…), SOLO si la conexión
#    falló antes de mandar nada (DNS, conexión rechazada, timeout al conectar). Si la petición
#    llegó a salir, aunque se corte la respuesta, NO se repite: podría pujar o pagar dos veces.
#  - el login, ante fallos de red y 5xx, pero nunca ante un 4xx (contraseña mal): repetirlo
#    solo acerca el bloqueo de la cuenta.
# Tras el último intento se relanza el error real (no un RetryError que lo esconde).
RETRY_ATTEMPTS = 3
RETRY_WAIT = wait_exponential(multiplier=1, min=1, max=10)
IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS"}


def _connect_failed(exc: BaseException) -> bool:
    """¿Falló la conexión ANTES de enviar la petición? Entonces repetirla es seguro."""
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if not isinstance(exc, requests.exceptions.ConnectionError):
        return False
    reason = exc.args[0] if exc.args else None
    reason = getattr(reason, "reason", reason)  # urllib3 MaxRetryError -> la causa
    return isinstance(reason, (NewConnectionError, ConnectTimeoutError))


def _retryable(method: str, exc: BaseException) -> bool:
    if not isinstance(exc, requests.RequestException):
        return False
    if method.upper() not in IDEMPOTENT_METHODS:
        return _connect_failed(exc)
    if isinstance(exc, requests.HTTPError):
        status = exc.response.status_code if exc.response is not None else 0
        return status >= 500 or status == 429
    return True


class _LoginServerError(RuntimeError):
    """Biwenger respondió 5xx al login: es un fallo suyo, se puede reintentar."""


def _login_retryable(exc: BaseException) -> bool:
    return isinstance(exc, (requests.ConnectionError, requests.Timeout, _LoginServerError))


def detect_app_version(session: requests.Session | None = None) -> str | None:
    """La versión de la app que sirve ahora la web de Biwenger, o None si no se puede leer."""
    try:
        resp = (session or requests).get(
            WEB_URL, timeout=15, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"}
        )
    except requests.RequestException as exc:
        logger.warning("No pude leer la web de Biwenger para ver su versión: %s", exc)
        return None
    match = APP_VERSION_RE.search(resp.text or "")
    return match.group(1) if match else None


class BiwengerAuthError(RuntimeError):
    """El login falló o el token/headers no son válidos."""


class BiwengerVersionError(RuntimeError):
    """Biwenger rechaza la X-Version por 'Old version' (subió de versión la app)."""


class BiwengerTokenExpired(RuntimeError):
    """El token manual (login social) ha caducado y no hay forma de re-loguear solo."""


def _old_version(resp) -> bool:
    """Biwenger responde 400 «Old version» cuando la X-Version ya no vale."""
    return resp.status_code == 400 and "version" in (resp.text or "").lower()


class BiwengerSession:
    """Sesión autenticada con Biwenger: token, cabeceras, versión de la app y reintentos."""

    def __init__(
        self,
        app_version: str | None = None,
        league_id: str | None = None,
        team_id: str | None = None,
    ) -> None:
        self._session = requests.Session()
        # User-Agent de navegador real: la API de Biwenger (y su CDN cf.biwenger,
        # tras Cloudflare) devuelve 403 a clientes que parecen bots (python-requests).
        self._session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Origin": "https://biwenger.as.com",
                "Referer": "https://biwenger.as.com/",
            }
        )
        # Token manual (login social). Se busca primero en la BD (renovable en
        # caliente vía /token) y si no, en el .env.
        self._token: str | None = self._active_token()
        self._manual_token = bool(self._token)
        # La versión detectada y guardada en la BD manda sobre la del .env, que se queda vieja.
        self._app_version = app_version or self._stored_app_version() or settings.biwenger_app_version or "631"
        self._league_id = league_id or settings.biwenger_league_id
        self._team_id = team_id or settings.biwenger_user_id  # X-User = id del equipo
        self._account_id: int | None = None
        if self._token:
            self._session.headers.update(self._base_headers())

    @staticmethod
    def _active_token() -> str | None:
        """El token vigente: el guardado en la BD (renovado) o, si no, el del .env."""
        try:
            from data.db import get_setting
            db_token = get_setting("biwenger_token")
        except Exception:  # noqa: BLE001
            db_token = None
        register_secret(db_token)  # que nunca salga en un log
        return db_token or settings.biwenger_token or None

    def _sync_token(self) -> None:
        """Si el token de la BD ha cambiado (lo renovaste con /token), lo adopta."""
        active = self._active_token()
        if active and active != self._token:
            self._token = active
            self._manual_token = True
            self._session.headers.update(self._base_headers())

    @staticmethod
    def _stored_app_version() -> str | None:
        try:
            from data.db import get_setting
            return get_setting("biwenger_app_version")
        except Exception:  # noqa: BLE001
            return None

    def _sync_app_version(self) -> None:
        """Si otra sesión (el bot o el scheduler) ya detectó una versión nueva, la adopta."""
        stored = self._stored_app_version()
        if stored and stored != self._app_version:
            self._app_version = stored
            self._session.headers.update(self._base_headers())

    def _adopt_new_app_version(self) -> bool:
        """Biwenger ha rechazado la versión: lee la nueva de su web y la adopta. True si cambió."""
        detected = detect_app_version(self._session)
        if not detected or detected == str(self._app_version):
            return False
        old, self._app_version = self._app_version, detected
        self._session.headers.update(self._base_headers())
        try:
            from data.db import set_setting
            set_setting("biwenger_app_version", detected)
        except Exception as exc:  # noqa: BLE001
            logger.warning("No pude guardar la versión nueva de la app: %s", exc)
        logger.info("Biwenger actualizó su app: X-Version %s -> %s", old, detected)
        try:
            from bot.telegram_bot import send_message
            send_message(f"🔄 Biwenger ha actualizado su app (versión {old} → {detected}). "
                         "Me he adaptado solo; no tienes que hacer nada.")
        except Exception:  # noqa: BLE001
            pass
        return True

    def update_token(self, new_token: str) -> None:
        """Guarda un token nuevo (renovación en caliente desde Telegram)."""
        from data.db import set_setting
        register_secret(new_token)
        set_setting("biwenger_token", new_token.strip())
        self._token = new_token.strip()
        self._manual_token = True
        self._session.headers.update(self._base_headers())

    # ------------------------------------------------------------------ #
    # Autenticación
    # ------------------------------------------------------------------ #
    def login(self) -> None:
        """Login con email y contraseña. Reintenta fallos de red y 5xx, nunca un 4xx."""
        Retrying(
            stop=stop_after_attempt(RETRY_ATTEMPTS), wait=RETRY_WAIT,
            retry=retry_if_exception(_login_retryable), reraise=True,
        )(self._login_once)

    def _login_once(self) -> None:
        resp = self._session.post(
            f"{API_BASE}/auth/login",
            json={"email": settings.biwenger_email, "password": settings.biwenger_password},
            headers={"X-Lang": "es", "X-Version": self._app_version},
            timeout=15,
        )
        if resp.status_code >= 500:
            raise _LoginServerError(f"Login falló ({resp.status_code}): Biwenger no responde bien")
        if resp.status_code != 200:
            raise BiwengerAuthError(f"Login falló ({resp.status_code}): {resp.text[:200]}")

        self._token = resp.json().get("token")
        if not self._token:
            raise BiwengerAuthError("Login OK pero no se recibió token")
        register_secret(self._token)

        self._session.headers.update(self._base_headers())
        # Resolver league_id / team_id automáticamente si no venían en el .env.
        self._resolve_context()
        logger.info(
            "Login OK (league=%s, team=%s, version=%s)",
            self._league_id, self._team_id, self._app_version,
        )

    def _base_headers(self) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json;charset=UTF-8",
            "X-Lang": "es",
            "X-Version": str(self._app_version),
        }
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        if self._league_id:
            headers["X-League"] = str(self._league_id)
        if self._team_id:
            headers["X-User"] = str(self._team_id)
        return headers

    def _resolve_context(self) -> None:
        """Rellena league_id y team_id (X-User) desde /account si faltan.

        /account devuelve las ligas del usuario, y dentro de cada liga el id
        del equipo (que es lo que va en X-User). Solo hace falta si no lo has
        puesto a mano en el .env.
        """
        if self._league_id and self._team_id:
            return
        resp = self._session.get(
            f"{API_BASE}/account",
            headers={k: v for k, v in self._base_headers().items() if k not in ("X-League", "X-User")},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json().get("data", {})
        self._account_id = data.get("account", {}).get("id")
        leagues = data.get("leagues", [])
        if not leagues:
            raise BiwengerAuthError("La cuenta no tiene ligas asociadas")
        league = leagues[0]  # con una sola liga; si hay varias, elige por id en settings
        self._league_id = self._league_id or str(league["id"])
        self._team_id = self._team_id or str(league.get("user", {}).get("id"))
        self._session.headers.update(self._base_headers())

    def _ensure_auth(self) -> None:
        if self._token:
            # En modo token manual necesitamos resolver league/team si faltan.
            if self._manual_token and (not self._league_id or not self._team_id):
                self._resolve_context()
            return
        self.login()

    def _request(self, method: str, url: str, **kwargs):
        """Una petición autenticada a Biwenger, con la política de reintentos de arriba
        (las escrituras no se repiten si la petición llegó a salir)."""
        return Retrying(
            stop=stop_after_attempt(RETRY_ATTEMPTS), wait=RETRY_WAIT,
            retry=retry_if_exception(lambda exc: _retryable(method, exc)), reraise=True,
        )(self._send, method, url, **kwargs)

    def _send(self, method: str, url: str, **kwargs):
        self._sync_token()  # adopta el token si lo renovaste con /token (otra sesión)
        self._sync_app_version()
        self._ensure_auth()
        resp = self._session.request(method, url, timeout=15, **kwargs)
        if _old_version(resp) and self._adopt_new_app_version():
            resp = self._session.request(method, url, timeout=15, **kwargs)
        if _old_version(resp):
            raise BiwengerVersionError(
                f"Biwenger rechaza X-Version={self._app_version} y no he podido leer la nueva de su web. "
                "Actualiza BIWENGER_APP_VERSION al número de cdn.biwenger.com/app/vXXX."
            )
        if resp.status_code == 401:
            if self._manual_token:
                # No hay credenciales con las que re-loguear: hay que renovar el token a mano.
                raise BiwengerTokenExpired(
                    "El token de Biwenger (BIWENGER_TOKEN) ha caducado o dejó de ser válido. "
                    "Sácalo de nuevo del navegador (localStorage 'satellizer_token') y "
                    "actualízalo en el .env."
                )
            self._token = None
            self.login()
            resp = self._session.request(method, url, timeout=15, **kwargs)
        resp.raise_for_status()
        return resp.json() if resp.content else None
