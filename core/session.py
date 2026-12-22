"""La sesión con Biwenger: login, cabeceras, versión de la app y reintentos.

Biwenger no tiene API pública documentada: esto sale de mirar una sesión real de biwenger.as.com
y del código de su app web.

## Detalles de autenticación
- Base API:  https://biwenger.as.com/api/v2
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
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError

from config.settings import settings
from core.redact import register_secret

logger = logging.getLogger(__name__)

API_BASE = "https://biwenger.as.com/api/v2"
# Jugadores, jornadas y partidos son los mismos para todos: la web se los pide a este servidor, sin cuenta,
# y así no gastan las peticiones que Biwenger admite a cada una.
PUBLIC_BASE = "https://cf.biwenger.com/api/v2"
ACCOUNT_HEADERS = ("Authorization", "X-League", "X-User", "X-Version", "X-Lang")
WEB_URL = "https://biwenger.as.com/"
# La web carga su bundle desde cdn.biwenger.com/app/v<versión>/…: ese número es el X-Version vigente.
APP_VERSION_RE = re.compile(r"cdn\.biwenger\.com/app/v(\d+)")

# Reintentos. Solo se repite lo que no puede hacer nada dos veces:
#  - las lecturas (GET), ante fallos de red, timeouts y errores 5xx de Biwenger (un 429 no: ver más abajo);
#  - las escrituras (POST/PUT/DELETE: pujar, pagar una cláusula, vender…), SOLO si la conexión
#    falló antes de mandar nada (DNS, conexión rechazada, timeout al conectar). Si la petición
#    llegó a salir, aunque se corte la respuesta, NO se repite: podría pujar o pagar dos veces.
#  - el login, ante fallos de red y 5xx, pero nunca ante un 4xx (contraseña mal): repetirlo
#    solo acerca el bloqueo de la cuenta.
# Tras el último intento se relanza el error real (no un RetryError que lo esconde).
RETRY_ATTEMPTS = 3
RETRY_WAIT = wait_exponential(multiplier=1, min=1, max=10)
IDEMPOTENT_METHODS = {"GET", "HEAD", "OPTIONS"}

# Biwenger admite un número de peticiones por cuenta (500, visto en diciembre de 2026). Al pasarse contesta 429
# y da la hora a la que volverá a atender, ocho horas después de la última petición: insistir la retrasa. Así
# que se le hace caso y no se pide nada más hasta entonces. La hora se guarda en la base de datos, que
# comparten el bot y los trabajos y sobrevive a un reinicio.
PAUSE_KEY = "biwenger_paused_until"
DEFAULT_PAUSE = 3_600     # si no dice la hora
MAX_PAUSE = 24 * 3_600    # si la que dice es disparatada
TZ = ZoneInfo("Europe/Madrid")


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
        return status >= 500
    return True


class BiwengerRateLimited(RuntimeError):
    """Biwenger no admite más peticiones de la cuenta hasta `until` (epoch). Lo que se pedía no se ha hecho."""

    def __init__(self, until: int) -> None:
        self.until = until
        end = datetime.fromtimestamp(until, TZ)
        day = "" if end.date() == datetime.now(TZ).date() else f" del {end:%d/%m}"
        super().__init__(f"Biwenger no admite más peticiones de tu cuenta hasta las {end:%H:%M}{day}")


def rate_limited(exc: BaseException) -> bool:
    """¿Dice Biwenger que son demasiadas peticiones? Quien esté pidiendo cosas en bucle debe parar."""
    return (isinstance(exc, BiwengerRateLimited)
            or getattr(getattr(exc, "response", None), "status_code", None) == 429)


def _check_pause() -> None:
    """No deja salir una petición de la cuenta mientras Biwenger no las admita."""
    from data.db import get_setting

    until = int(get_setting(PAUSE_KEY) or 0)
    if until > time.time():
        raise BiwengerRateLimited(until)


def _check_limit(resp) -> None:
    """Si Biwenger contesta que son demasiadas peticiones, apunta hasta cuándo hay que esperar."""
    if resp.status_code != 429:
        return
    now = int(time.time())
    try:
        until = int(resp.headers.get("x-rate-limit-reset") or 0)
    except ValueError:
        until = 0
    until = min(until, now + MAX_PAUSE) if until > now else now + DEFAULT_PAUSE
    try:
        from data.db import set_setting
        set_setting(PAUSE_KEY, str(until))
    except Exception as exc:  # noqa: BLE001 - sin apuntarla se volverá a preguntar, y a esperar
        logger.warning("No pude guardar la pausa que pide Biwenger: %s", type(exc).__name__)
    raise BiwengerRateLimited(until)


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


NO_ACCOUNT = ("Falta tu cuenta de Biwenger en el .env: BIWENGER_EMAIL y BIWENGER_PASSWORD o, si entras con Google, "
              "Facebook o Apple, BIWENGER_TOKEN.")


def has_account() -> bool:
    """¿Hay con qué entrar en Biwenger? Vale el .env o un token guardado con /token."""
    return bool((settings.biwenger_email and settings.biwenger_password) or BiwengerSession._active_token())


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
        # User-Agent de navegador: con el de python-requests, la API de Biwenger devuelve 403.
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
        self._rejected_token: str | None = None  # el token manual que Biwenger ya no acepta
        # La versión detectada y guardada en la BD manda sobre la del .env, que se queda vieja.
        self._app_version = app_version or self._stored_app_version() or settings.biwenger_app_version or "632"
        self._league_id = league_id or settings.biwenger_league_id
        self._team_id = team_id or settings.biwenger_user_id  # X-User = id del equipo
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
        if active and active not in (self._token, self._rejected_token):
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
        except Exception as exc:  # noqa: BLE001 - el aviso es lo de menos: ya está adaptado
            logger.warning("No pude avisar de la versión nueva: %s", type(exc).__name__)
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
        _check_pause()
        resp = self._session.post(
            f"{API_BASE}/auth/login",
            json={"email": settings.biwenger_email, "password": settings.biwenger_password},
            headers={"X-Lang": "es", "X-Version": self._app_version},
            timeout=15,
        )
        _check_limit(resp)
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

        /account devuelve tus ligas y, en cada una, el id de tu equipo (lo que va en X-User). Si
        tienes varias y no has elegido con BIWENGER_LEAGUE_ID, se usa la primera y se avisa.
        """
        if self._league_id and self._team_id:
            return
        leagues = self._account_leagues()
        if not leagues:
            raise BiwengerAuthError("La cuenta no tiene ligas asociadas")
        if self._league_id:
            league = next((lg for lg in leagues if str(lg.get("id")) == str(self._league_id)), None)
            if league is None:
                raise BiwengerAuthError("BIWENGER_LEAGUE_ID no es ninguna de las ligas de tu cuenta")
        else:
            league = leagues[0]
            if len(leagues) > 1:
                logger.warning("Tu cuenta tiene %s ligas y uso la primera: elige otra con "
                               "BIWENGER_LEAGUE_ID (python main.py --check las enseña).", len(leagues))
        self._league_id = str(league["id"])
        self._team_id = self._team_id or str((league.get("user") or {}).get("id"))
        self._session.headers.update(self._base_headers())

    def _account_leagues(self) -> list[dict]:
        # Sin X-League ni X-User: un id equivocado en el .env haría fallar justo lo que lo aclara.
        headers = {**self._base_headers(), "X-League": None, "X-User": None}
        resp = self._ask("GET", f"{API_BASE}/account", headers=headers)
        resp.raise_for_status()
        return (resp.json().get("data") or {}).get("leagues") or []

    def get_leagues(self) -> list[dict]:
        """Las ligas de tu cuenta: [{id, name}]."""
        self._ensure_auth()
        return [{"id": lg.get("id"), "name": lg.get("name", "?")} for lg in self._account_leagues()]

    def context(self) -> tuple[str, str]:
        """(id de la liga, id de tu equipo) con los que se hacen las peticiones."""
        return str(self._league_id or ""), str(self._team_id or "")

    def _ensure_auth(self) -> None:
        if self._token:
            # En modo token manual necesitamos resolver league/team si faltan.
            if self._manual_token and (not self._league_id or not self._team_id):
                self._resolve_context()
            return
        if not has_account():
            raise BiwengerTokenExpired(NO_ACCOUNT)
        self.login()

    def _request(self, method: str, url: str, **kwargs):
        """Una petición a Biwenger, con la política de reintentos de arriba (las escrituras no se repiten
        si la petición llegó a salir). Con la cuenta, salvo las que van a PUBLIC_BASE."""
        return Retrying(
            stop=stop_after_attempt(RETRY_ATTEMPTS), wait=RETRY_WAIT,
            retry=retry_if_exception(lambda exc: _retryable(method, exc)), reraise=True,
        )(self._send, method, url, **kwargs)

    def _ask(self, method: str, url: str, **kwargs):
        """Una petición con la cuenta, si Biwenger las admite ahora."""
        _check_pause()
        resp = self._session.request(method, url, timeout=15, **kwargs)
        _check_limit(resp)
        return resp

    def _send_public(self, url: str, **kwargs):
        """Un dato público, sin la cuenta. Va por Cloudflare, que a algunos servidores les cierra la puerta
        (403): entonces se pide, también sin la cuenta, a la API de siempre."""
        headers = dict.fromkeys(ACCOUNT_HEADERS)  # None: que no salgan las de la sesión
        resp = self._session.request("GET", url, headers=headers, timeout=15, **kwargs)
        if resp.status_code == 403:
            resp = self._session.request("GET", url.replace(PUBLIC_BASE, API_BASE), headers=headers, timeout=15,
                                         **kwargs)
        resp.raise_for_status()
        return resp.json() if resp.content else None

    def _send(self, method: str, url: str, **kwargs):
        if url.startswith(PUBLIC_BASE):
            return self._send_public(url, **kwargs)
        self._sync_token()  # adopta el token si lo renovaste con /token (otra sesión)
        self._sync_app_version()
        self._ensure_auth()
        resp = self._ask(method, url, **kwargs)
        if _old_version(resp) and self._adopt_new_app_version():
            resp = self._ask(method, url, **kwargs)
        if _old_version(resp):
            raise BiwengerVersionError(
                f"Biwenger rechaza X-Version={self._app_version} y no he podido leer la nueva de su web. "
                "Actualiza BIWENGER_APP_VERSION al número de cdn.biwenger.com/app/vXXX."
            )
        if resp.status_code == 401:
            if self._manual_token and settings.biwenger_email and settings.biwenger_password:
                logger.warning("El token de Biwenger ya no vale; entro con el correo y la contraseña.")
                self._rejected_token, self._manual_token = self._token, False
            if self._manual_token:
                # No hay credenciales con las que re-loguear: hay que renovar el token a mano.
                raise BiwengerTokenExpired(
                    "El token de Biwenger (BIWENGER_TOKEN) ha caducado o dejó de ser válido. "
                    "Sácalo de nuevo del navegador (localStorage 'satellizer_token') y mándaselo al bot "
                    "con /token, o ponlo en el .env."
                )
            self._token = None
            self.login()
            resp = self._ask(method, url, **kwargs)
        resp.raise_for_status()
        return resp.json() if resp.content else None
