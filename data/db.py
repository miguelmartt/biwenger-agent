"""Persistencia de histórico (SQLAlchemy). Biwenger no da histórico largo vía
API, así que guardamos snapshots nosotros mismos desde el primer día.

Todas las consultas van por el ORM con parámetros enlazados (nada de SQL montado con
texto que venga de fuera). Ojo: la tabla `config` guarda en claro el token de Biwenger
renovado con /token, así que el archivo de la BD (y cualquier copia) es un secreto: se
deja legible solo por su dueño (ver `init_db`).
"""
from __future__ import annotations

import logging
import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import Boolean, DateTime, Float, Integer, String, create_engine, inspect, text, update
from sqlalchemy.engine import CursorResult, Result, make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker
from sqlalchemy.pool import StaticPool

from config.settings import settings

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    """Ahora en UTC, sin zona (como el resto de fechas guardadas)."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class PlayerSnapshot(Base):
    """Precio y puntos de un jugador, uno por día: el histórico largo que Biwenger no da."""
    __tablename__ = "player_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[str] = mapped_column(String, index=True)
    name: Mapped[str] = mapped_column(String)
    price: Mapped[int] = mapped_column(Integer)
    price_trend_pct: Mapped[float] = mapped_column(Float)
    points: Mapped[float] = mapped_column(Float, default=0.0)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow, index=True)


class BidLog(Base):
    __tablename__ = "bid_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    player_id: Mapped[str] = mapped_column(String, index=True)
    amount: Mapped[int] = mapped_column(Integer)
    dry_run: Mapped[bool] = mapped_column(default=True)
    placed_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    result: Mapped[str] = mapped_column(String, default="pending")  # pending|won|lost


class PlayerStatusRow(Base):
    """Último estado conocido de cada jugador, para detectar lesiones/sanciones nuevas."""
    __tablename__ = "player_status"

    player_id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String, default="ok")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class SeenLiveEvent(Base):
    """Eventos en vivo ya avisados, para no repetir el mismo gol/asistencia."""
    __tablename__ = "seen_live_events"

    key: Mapped[str] = mapped_column(String, primary_key=True)  # round:player:type:minute
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


class QuinielaPrediction(Base):
    """Pronósticos de quiniela guardados, para evaluarlos tras la jornada."""
    __tablename__ = "quiniela_predictions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    round_id: Mapped[str] = mapped_column(String, index=True)
    home: Mapped[str] = mapped_column(String)
    away: Mapped[str] = mapped_column(String)
    pick: Mapped[str] = mapped_column(String)  # 1 | X | 2


class ConfigKV(Base):
    """Ajustes en caliente (clave/valor). P.ej. el token de Biwenger renovado,
    para poder actualizarlo desde Telegram sin tocar el .env ni reconstruir."""
    __tablename__ = "config"

    key: Mapped[str] = mapped_column(String, primary_key=True)
    value: Mapped[str] = mapped_column(String)


def get_setting(key: str) -> str | None:
    try:
        with get_session() as s:
            row = s.get(ConfigKV, key)
            return row.value if row else None
    except Exception:  # noqa: BLE001 - si la tabla aún no existe, no rompas
        return None


def set_setting(key: str, value: str) -> None:
    with get_session() as s:
        row = s.get(ConfigKV, key)
        if row:
            row.value = value
        else:
            s.add(ConfigKV(key=key, value=value))
        s.commit()


class SeenBargain(Base):
    """Chollos ya avisados (alerta proactiva), para no repetir el mismo aviso."""
    __tablename__ = "seen_bargains"

    player_id: Mapped[str] = mapped_column(String, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


# Un chollo ya avisado se puede volver a avisar pasado este tiempo (si vuelve a salir al mercado).
BARGAIN_MEMORY = timedelta(days=7)


def filter_new_bargains(player_ids):
    """De una lista de ids de chollo, devuelve los que no se han avisado en la última semana y los
    marca."""
    new = []
    with get_session() as s:
        for pid in player_ids:
            row = s.get(SeenBargain, str(pid))
            if row is None:
                s.add(SeenBargain(player_id=str(pid), created_at=_utcnow()))
            elif row.created_at < _utcnow() - BARGAIN_MEMORY:
                row.created_at = _utcnow()
            else:
                continue
            new.append(pid)
        s.commit()
    return new


class SeenSellAlert(Base):
    """Jugadores por los que ya avisamos 'vende ya', para no repetir el aviso.
    Se limpia cuando el jugador deja de estar en riesgo, para poder re-avisar
    si vuelve a caer más adelante."""
    __tablename__ = "seen_sell_alerts"

    player_id: Mapped[str] = mapped_column(String, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


def filter_new_sell_alerts(current_ids):
    """De los jugadores en riesgo de venta AHORA, devuelve los NUEVOS (no avisados)
    y marca; además olvida a los que ya no están en riesgo (para poder re-avisar)."""
    current = {str(i) for i in current_ids}
    new = []
    with get_session() as s:
        existing = {r.player_id for r in s.query(SeenSellAlert).all()}
        for pid in current - existing:
            s.add(SeenSellAlert(player_id=pid))
            new.append(int(pid))
        for pid in existing - current:  # ya no está en riesgo: olvidar
            s.query(SeenSellAlert).filter_by(player_id=pid).delete()
        s.commit()
    return new


class SnipeTarget(Base):
    """Objetivo de auto-puja: un jugador que el bot pujará en el último minuto
    antes del cierre, hasta un tope que autorizó el usuario.

    `listing_until` es el cierre (epoch) del anuncio del mercado en el que lo marcaste: el
    bot solo puja en ESE anuncio. Si el mercado cierra y el jugador vuelve a salir otro día,
    el objetivo ya no vale (pasa a `expired`)."""
    __tablename__ = "snipe_targets"

    player_id: Mapped[str] = mapped_column(String, primary_key=True)
    player_name: Mapped[str] = mapped_column(String)
    max_bid: Mapped[int] = mapped_column(Integer)
    # pending | done | simulated (con DRY_RUN) | error | cancelled | expired
    status: Mapped[str] = mapped_column(String, default="pending")
    result: Mapped[str] = mapped_column(String, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    listing_until: Mapped[int | None] = mapped_column(Integer, nullable=True)


def add_snipe_target(player_id, name, max_bid, listing_until) -> None:
    with get_session() as s:
        row = s.get(SnipeTarget, str(player_id))
        if row:
            row.player_name, row.max_bid, row.status, row.result = name, int(max_bid), "pending", ""
            row.listing_until = int(listing_until)
            row.created_at = _utcnow()
        else:
            s.add(SnipeTarget(player_id=str(player_id), player_name=name, max_bid=int(max_bid),
                              listing_until=int(listing_until)))
        s.commit()


def active_snipe_targets():
    with get_session() as s:
        return s.query(SnipeTarget).filter_by(status="pending").all()


def list_snipe_targets():
    with get_session() as s:
        return s.query(SnipeTarget).order_by(SnipeTarget.created_at.desc()).all()


def mark_snipe(player_id, status, result="") -> None:
    with get_session() as s:
        row = s.get(SnipeTarget, str(player_id))
        if row:
            row.status, row.result = status, result
            s.commit()


def cancel_snipe(player_id) -> bool:
    with get_session() as s:
        row = s.get(SnipeTarget, str(player_id))
        if row and row.status == "pending":
            row.status = "cancelled"
            s.commit()
            return True
    return False


# --------------------------------------------------------------------------- #
# Acciones con dinero pendientes de tu ✅ (fichar, pujar, cláusula, vender, auto-puja)
# --------------------------------------------------------------------------- #
# Cuánto vale un botón de confirmar desde que se pidió (segundos).
PENDING_ACTION_TTL = 10 * 60


class PendingAction(Base):
    """Una acción con dinero que espera tu confirmación. El botón de Telegram solo lleva su
    id (`do:<id>`); los datos (qué, de quién, cuánto) viven aquí, así que el importe no
    viaja en el botón. Vale una sola vez, caduca a los PENDING_ACTION_TTL segundos y, al
    ejecutarla, se comprueba contra Biwenger que nada ha cambiado (los `ref_*`).

    Las acciones que salen del mismo mensaje (los niveles de puja y la auto-puja de un
    jugador) forman un lote: usar o cancelar una invalida las demás."""
    __tablename__ = "pending_actions"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    batch: Mapped[str] = mapped_column(String, index=True)
    mode: Mapped[str] = mapped_column(String)  # f puja · t auto-puja · c cláusula · u subir cláusula · s vender
    player_id: Mapped[int] = mapped_column(Integer)
    player_name: Mapped[str] = mapped_column(String, default="")
    amount: Mapped[int] = mapped_column(Integer)
    owner_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # dueño, si es una cláusula
    ref_price: Mapped[int | None] = mapped_column(Integer, nullable=True)  # precio o cláusula que viste
    ref_until: Mapped[int | None] = mapped_column(Integer, nullable=True)  # cierre del anuncio (pujas)
    cost: Mapped[int | None] = mapped_column(Integer, nullable=True)       # lo que cuesta subir la cláusula
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)
    used: Mapped[bool] = mapped_column(Boolean, default=False)


def create_pending_actions(specs: list[dict]) -> tuple[str, list[str]]:
    """Guarda las acciones de un mensaje como un lote. Devuelve (lote, ids en el mismo orden).
    De paso borra las de hace más de un día, que ya no valen para nada."""
    batch = secrets.token_hex(6)
    ids: list[str] = []
    with get_session() as s:
        s.query(PendingAction).filter(PendingAction.created_at < _utcnow() - timedelta(days=1)).delete()
        for spec in specs:
            action_id = secrets.token_hex(6)
            s.add(PendingAction(id=action_id, batch=batch, created_at=_utcnow(), used=False, **spec))
            ids.append(action_id)
        s.commit()
    return batch, ids


def _affected(result: Result) -> int:
    """Cuántas filas ha cambiado un UPDATE."""
    return cast(CursorResult, result).rowcount


def _expired(action: PendingAction) -> bool:
    return (_utcnow() - action.created_at).total_seconds() > PENDING_ACTION_TTL


def peek_pending_action(action_id: str) -> PendingAction | None:
    """La acción si todavía vale (sin usar y sin caducar), SIN consumirla."""
    with get_session() as s:
        row = s.get(PendingAction, str(action_id))
        if row is None or row.used or _expired(row):
            return None
        return row


def claim_pending_action(action_id: str) -> tuple[str, PendingAction | None]:
    """Consume la acción de forma atómica, antes de hacer nada con ella.

    Devuelve (estado, acción): "ok" si es la primera vez que se usa y no ha caducado;
    "used" si ya se usó o se canceló (un segundo clic, un update repetido); "expired" si
    es más vieja que PENDING_ACTION_TTL (se consume igual, para que no valga nunca más);
    "missing" si no existe. El UPDATE condicional (`used = false`) garantiza que, aunque
    lleguen dos clics a la vez, solo uno la consigue. Invalida también el resto del lote.
    """
    with get_session() as s:
        row = s.get(PendingAction, str(action_id))
        if row is None:
            return "missing", None
        claimed = _affected(s.execute(
            update(PendingAction)
            .where(PendingAction.id == row.id, PendingAction.used.is_(False))
            .values(used=True)
            .execution_options(synchronize_session=False)
        ))
        if claimed != 1:
            s.rollback()
            return "used", None
        s.execute(
            update(PendingAction)
            .where(PendingAction.batch == row.batch, PendingAction.used.is_(False))
            .values(used=True)
            .execution_options(synchronize_session=False)
        )
        s.commit()
        return ("expired" if _expired(row) else "ok"), row


def cancel_pending_batch(batch: str) -> int:
    """Invalida las acciones de un mensaje (botón Cancelar). Devuelve cuántas seguían vivas."""
    with get_session() as s:
        n = _affected(s.execute(
            update(PendingAction)
            .where(PendingAction.batch == str(batch), PendingAction.used.is_(False))
            .values(used=True)
            .execution_options(synchronize_session=False)
        ))
        s.commit()
    return n


# La fórmula del predictor con la que se hizo cada predicción. Solo se comparan y se aprende de las
# hechas con la actual (la 1 es la de la versión 1.0, que no se apuntaba: `model` vacío).
PREDICTION_MODEL = 2


class PredictionLog(Base):
    """Predicción de puntos de un jugador en una jornada, con los ingredientes para recalcularla con
    otros parámetros. Cuando la jornada termina se rellena `actual` (0 si no jugó), y con eso el bot
    mide cuánto acierta y se calibra."""
    __tablename__ = "prediction_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    round_id: Mapped[str] = mapped_column(String, index=True)
    player_id: Mapped[str] = mapped_column(String)
    base: Mapped[float] = mapped_column(Float)                 # puntos por partido que juegue
    difficulty: Mapped[float | None] = mapped_column(Float, nullable=True)
    starter_rate: Mapped[float] = mapped_column(Float, default=1.0)  # solo la usaba la versión 1.0
    predicted: Mapped[float] = mapped_column(Float)
    actual: Mapped[float | None] = mapped_column(Float, nullable=True)
    chance: Mapped[float | None] = mapped_column(Float, nullable=True)      # probabilidad de jugar
    reference: Mapped[float | None] = mapped_column(Float, nullable=True)   # su media de la temporada
    model: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 1 cuando ya no hay nada que mirar: tiene sus puntos o su equipo no jugó esa jornada.
    settled: Mapped[int | None] = mapped_column(Integer, nullable=True)


def save_predictions(round_id, rows) -> int:
    """Guarda las predicciones de una jornada, o las actualiza si ya estaban y aún no se ha jugado.
    Devuelve cuántas ha guardado."""
    n = 0
    with get_session() as s:
        existing = {r.player_id: r for r in s.query(PredictionLog).filter_by(round_id=str(round_id))}
        for r in rows:
            row = existing.get(str(r["player_id"]))
            if row is None:
                row = PredictionLog(round_id=str(round_id), player_id=str(r["player_id"]))
                s.add(row)
            elif row.actual is not None or row.settled:
                continue
            row.base, row.difficulty = float(r["base"]), r["difficulty"]
            row.chance, row.reference = float(r["chance"]), r.get("reference")
            row.predicted, row.model = float(r["predicted"]), PREDICTION_MODEL
            n += 1
        s.commit()
    return n


def pending_actuals() -> dict[int, set[int]]:
    """Las predicciones que esperan sus puntos reales: {jugador: {jornadas}}."""
    waiting: dict[int, set[int]] = {}
    with get_session() as s:
        for row in s.query(PredictionLog).filter_by(actual=None, settled=None, model=PREDICTION_MODEL):
            waiting.setdefault(int(row.player_id), set()).add(int(row.round_id))
    return waiting


def record_actuals(round_id, points_map) -> int:
    """Rellena los puntos reales de una jornada: 0 si no jugó, None si su equipo no jugó esa jornada
    (no hay nada que comparar). Devuelve cuántas predicciones tienen ya sus puntos."""
    n = 0
    with get_session() as s:
        for row in s.query(PredictionLog).filter_by(round_id=str(round_id), actual=None):
            if int(row.player_id) not in points_map:
                continue
            points = points_map[int(row.player_id)]
            row.settled = 1
            if points is not None:
                row.actual = float(points)
                n += 1
        s.commit()
    return n


def get_training_data() -> list[PredictionLog]:
    """Las predicciones de la fórmula actual que ya tienen sus puntos, de la más antigua a la última."""
    with get_session() as s:
        return s.query(PredictionLog).filter(
            PredictionLog.actual.isnot(None), PredictionLog.model == PREDICTION_MODEL,
        ).order_by(PredictionLog.id).all()


def round_predictions(round_id) -> dict[int, float]:
    """{jugador: puntos esperados} de lo que se predijo para una jornada."""
    with get_session() as s:
        return {int(r.player_id): r.predicted for r in s.query(PredictionLog).filter_by(
            round_id=str(round_id), model=PREDICTION_MODEL)}


def save_quiniela(round_id, predictions) -> None:
    """Guarda los pronósticos (home, away, pick) de una jornada, sustituyendo los de esos partidos."""
    with get_session() as s:
        for home, away, pick in predictions:
            s.query(QuinielaPrediction).filter_by(round_id=str(round_id), home=home, away=away).delete()
            s.add(QuinielaPrediction(round_id=str(round_id), home=home, away=away, pick=pick))
        s.commit()


def load_quiniela(round_id) -> dict[str, str]:
    """Devuelve {"Local vs Visitante": pick} de una jornada guardada."""
    with get_session() as s:
        rows = s.query(QuinielaPrediction).filter_by(round_id=str(round_id)).all()
        return {f"{r.home}|{r.away}": r.pick for r in rows}


class RivalRosterRow(Base):
    """Último roster conocido de cada rival, para detectar sus movimientos
    (fichajes/ventas) comparando entre sincronizaciones."""
    __tablename__ = "rival_roster"

    manager_id: Mapped[str] = mapped_column(String, primary_key=True)
    player_id: Mapped[str] = mapped_column(String, primary_key=True)


def detect_rival_moves(current):
    """Compara el roster actual de los rivales con el último guardado y devuelve
    los movimientos nuevos, actualizando el estado.

    `current` es {manager_id: {"name": str, "player_ids": iterable[int]}}.
    Devuelve [(manager_name, added_ids: list[int], removed_ids: list[int])] solo
    para los managers que hayan cambiado algo. La PRIMERA vez (sin estado previo)
    no reporta nada: solo siembra el estado, para no soltar un aviso gigante.
    """
    moves = []
    with get_session() as s:
        had_state = s.query(RivalRosterRow).first() is not None
        for mid, info in current.items():
            mid_s = str(mid)
            prev = {
                r.player_id for r in s.query(RivalRosterRow).filter_by(manager_id=mid_s).all()
            }
            now = {str(pid) for pid in info.get("player_ids", [])}
            added = now - prev
            removed = prev - now
            # Reescribe el roster guardado de este manager.
            s.query(RivalRosterRow).filter_by(manager_id=mid_s).delete()
            for pid in now:
                s.add(RivalRosterRow(manager_id=mid_s, player_id=pid))
            if had_state and (added or removed):
                moves.append((
                    info.get("name", mid_s),
                    [int(x) for x in added],
                    [int(x) for x in removed],
                ))
        s.commit()
    return moves


class PendingRivalMove(Base):
    """Movimientos de rivales detectados durante el día, a la espera del resumen
    diario. Se van acumulando y se vacían cuando se envía el resumen de las 15:00."""
    __tablename__ = "pending_rival_moves"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    text: Mapped[str] = mapped_column(String)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=_utcnow)


def add_pending_rival_moves(texts: list[str]) -> int:
    with get_session() as s:
        for t in texts:
            s.add(PendingRivalMove(text=t))
        s.commit()
    return len(texts)


def get_pending_rival_moves() -> list[str]:
    with get_session() as s:
        rows = s.query(PendingRivalMove).order_by(PendingRivalMove.id).all()
        return [r.text for r in rows]


def clear_pending_rival_moves() -> None:
    with get_session() as s:
        s.query(PendingRivalMove).delete()
        s.commit()


def filter_new_live_events(events):
    """De una lista de LivePlayerEvent, devuelve solo los NUEVOS (no avisados aún)
    y los marca como vistos. Evita repetir el mismo evento cada pocos minutos."""
    new = []
    with get_session() as s:
        for e in events:
            key = f"{e.round_id}:{e.player_id}:{e.event_type}:{e.minute}"
            if s.get(SeenLiveEvent, key) is None:
                s.add(SeenLiveEvent(key=key))
                new.append(e)
        s.commit()
    return new


def _is_sqlite_memory(url: str) -> bool:
    parsed = make_url(url)
    return parsed.get_backend_name() == "sqlite" and parsed.database in (None, "", ":memory:")


def _engine_options(url: str) -> dict:
    if not url.startswith("sqlite"):
        return {}
    # Dos hilos (bot y scheduler) comparten la BD: sin check_same_thread y esperando hasta
    # 30 s si el otro está escribiendo, en vez de fallar con «database is locked».
    options: dict = {"connect_args": {"check_same_thread": False, "timeout": 30}}
    if _is_sqlite_memory(url):
        options["poolclass"] = StaticPool  # en memoria: una sola conexión, la misma BD para todos
    return options


engine = create_engine(settings.database_url, future=True, **_engine_options(settings.database_url))
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)

# Columnas añadidas después de crear su tabla. create_all no toca las tablas que ya existen,
# así que en una BD anterior se añaden con ALTER TABLE (nombres fijos de aquí, nada de fuera).
_ADDED_COLUMNS = {
    "snipe_targets": {"listing_until": "INTEGER"},
    "pending_actions": {"cost": "INTEGER"},
    "prediction_log": {"chance": "FLOAT", "reference": "FLOAT", "model": "INTEGER", "settled": "INTEGER"},
}


def _add_missing_columns() -> None:
    inspector = inspect(engine)
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if not inspector.has_table(table):
                continue
            existing = {c["name"] for c in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
                    logger.info("BD: añadida la columna %s.%s", table, name)


def _restrict_db_file() -> None:
    """El archivo SQLite guarda el token de Biwenger: que solo lo lea y escriba su dueño (0600)."""
    path = make_url(settings.database_url).database
    if not settings.database_url.startswith("sqlite") or _is_sqlite_memory(settings.database_url) or not path:
        return
    try:
        os.chmod(path, 0o600)
    except OSError as exc:
        logger.warning("No he podido restringir los permisos de la BD (%s)", type(exc).__name__)


class DatabaseUnavailable(RuntimeError):
    """La base de datos no se puede abrir o no se puede escribir en ella."""


def init_db() -> None:
    try:
        Base.metadata.create_all(engine)
        _add_missing_columns()
    except OperationalError as exc:
        raise DatabaseUnavailable(f"no puedo usar la base de datos {engine.url.database} ({exc.orig}). Mira "
                                  "DATABASE_URL y los permisos de su carpeta.") from exc
    _restrict_db_file()


def get_session() -> Session:
    return SessionLocal()


# Estados de Biwenger que consideramos "malos" (avisan de que el jugador no rinde).
BAD_STATUSES = {"injured", "sanctioned", "doubt", "suspended", "discarded"}


def detect_status_changes(players):
    """Compara el status actual de cada jugador con el guardado y devuelve los
    que acaban de EMPEORAR (pasar a lesionado/sancionado/duda). Actualiza la BD.

    En la primera vez que ve a un jugador solo lo guarda (no avisa), para no
    disparar alertas de jugadores que ya estaban lesionados de antes.
    """
    changes = []
    with get_session() as s:
        for p in players:
            row = s.get(PlayerStatusRow, str(p.id))
            new_status = p.status or "ok"
            if row is None:
                s.add(PlayerStatusRow(player_id=str(p.id), name=p.name, status=new_status))
                continue
            if row.status != new_status:
                if new_status in BAD_STATUSES and row.status not in BAD_STATUSES:
                    changes.append((p, row.status, new_status))
                row.status = new_status
                row.name = p.name
                row.updated_at = _utcnow()
        s.commit()
    return changes


def save_player_snapshots(players) -> int:
    """Guarda el precio y los puntos de hoy de una lista de Player. Se llama cada media hora: la
    primera vez del día crea la fila y las demás la actualizan. Devuelve cuántas filas creó."""
    now = _utcnow()
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    current = {str(p.id): p for p in players}
    with get_session() as s:
        saved = {row.player_id: row for row in s.query(PlayerSnapshot).filter(
            PlayerSnapshot.captured_at >= today, PlayerSnapshot.player_id.in_(list(current)))}
        for player_id, p in current.items():
            row = saved.get(player_id)
            if row is None:
                row = PlayerSnapshot(player_id=player_id)
                s.add(row)
            row.name, row.price, row.price_trend_pct = p.name, p.price, p.price_trend_pct
            row.points, row.captured_at = float(p.season_points or sum(p.fitness)), now
        s.commit()
    return len(current) - len(saved)
