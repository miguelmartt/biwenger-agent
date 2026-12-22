"""Avisos cuando un trabajo programado deja de funcionar, y cuando vuelve.

Un aviso por cambio, nunca uno por ejecución: si la sincronización con Biwenger falla cada
media hora durante días, llega un mensaje al empezar y otro al volver a funcionar. Los
trabajos que corren cada pocos minutos necesitan dos fallos seguidos (un corte de red
puntual no merece un mensaje). Si caduca el token o Biwenger no admite más peticiones, fallan
todos a la vez: un único aviso.
"""
from __future__ import annotations

import html
import logging
from collections.abc import Callable

from core.client import BiwengerRateLimited, BiwengerTokenExpired
from core.redact import describe_error, explain_error

logger = logging.getLogger(__name__)

LABELS = {
    "sync_state": "sincronizar con Biwenger (precios, lesiones y chollos)",
    "daily_report": "mandarte el parte diario",
    "live_tracking": "seguir tus partidos en directo",
    "save_predictions": "guardar las predicciones de la jornada",
    "postmatch": "preparar el resumen de la jornada",
    "learning": "aprender de la jornada",
    "sniper": "lanzar las auto-pujas",
    "token_health": "comprobar el token",
    "rival_digest": "preparar el resumen de rivales",
    "daily_analysis": "analizar el reglamento",
    "daily_analysis_boot": "analizar el reglamento",
    "auto_lineup": "poner la alineación automática",
}
FREQUENT = {"sniper", "live_tracking"}
ACCOUNT_JOB = "sync_state"  # siempre usa la cuenta: si va bien, Biwenger vuelve a admitir peticiones
EXPIRED = "token"  # el aviso del token caducado: uno solo, aunque fallen todos los trabajos
EXPIRED_MESSAGE = (
    "⚠️ El token de Biwenger ha caducado y estoy parado. Renuévalo sin tocar el servidor: entra en "
    "biwenger.as.com, abre la consola (F12) y copia localStorage.getItem('satellizer_token'); "
    "luego mándame /token &lt;el_token&gt;."
)


class JobHealth:
    def __init__(self, notify: Callable[[str], object]):
        self.notify = notify
        self.failures: dict[str, int] = {}
        self.alerted: set[str] = set()
        self.paused_until = 0  # la hora de la última pausa avisada

    def on_error(self, job_id: str, exc: BaseException) -> None:
        if isinstance(exc, BiwengerRateLimited):
            self._on_pause(exc)
            return
        logger.error("Job %s falló: %s", job_id, describe_error(exc))
        count = self.failures.get(job_id, 0) + 1
        self.failures[job_id] = count
        key = EXPIRED if isinstance(exc, BiwengerTokenExpired) else job_id
        if key in self.alerted or count < (2 if job_id in FREQUENT else 1):
            return
        self.alerted.add(key)
        self._send(EXPIRED_MESSAGE if key == EXPIRED else
                   f"⚠️ No he podido {LABELS.get(job_id, job_id)}: {_short(exc)}\n"
                   "Te aviso cuando vuelva a funcionar.")

    def _on_pause(self, exc: BiwengerRateLimited) -> None:
        if exc.until - self.paused_until < 5 * 60:  # la misma, vista por otro trabajo
            return
        self.paused_until = exc.until
        logger.warning("%s", exc)
        self._send(f"⏸️ {exc}. Hasta entonces no puedo ver tu equipo ni hacer nada con él, tampoco las "
                   "auto-pujas: si tienes algo pendiente, prueba a hacerlo en Biwenger. Después sigo yo solo.")

    def on_success(self, job_id: str) -> None:
        self.failures.pop(job_id, None)
        if self.paused_until and job_id == ACCOUNT_JOB:
            self.paused_until = 0
            self._send("✅ Biwenger vuelve a admitir peticiones de tu cuenta. Sigo con lo mío.")
        if EXPIRED in self.alerted:  # si un trabajo va bien, el token vuelve a valer
            self.alerted.discard(EXPIRED)
            self._send("✅ El token de Biwenger vuelve a funcionar. Sigo con lo mío.")
        if job_id in self.alerted:
            self.alerted.discard(job_id)
            self._send(f"✅ Ya puedo volver a {LABELS.get(job_id, job_id)}.")

    def _send(self, text: str) -> None:
        try:
            self.notify(text)
        except Exception:
            logger.exception("No pude mandar el aviso de salud")


def _short(exc: BaseException) -> str:
    """El error para el aviso de Telegram: sin secretos y escapado (el aviso va en HTML)."""
    text = explain_error(exc)
    text = text if len(text) <= 200 else text[:200] + "…"
    return html.escape(text, quote=False)
