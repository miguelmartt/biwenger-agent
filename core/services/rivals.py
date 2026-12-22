"""Tus rivales: a quién tiene cada uno, sus movimientos y el resumen diario."""
from __future__ import annotations

import logging

from core.client import BiwengerClient
from core.models import Player
from core.services.squad import _fmt, free_market_players
from lineup.predictor import predict

logger = logging.getLogger(__name__)

# Solo protegemos a jugadores que rinden (no vale la pena blindar a un suplente).
MIN_POINTS_TO_PROTECT = 2.0

# Umbral de puntos esperados para considerar a un jugador un "diferencial" que
# merezca la pena (un jugador flojo que nadie tiene no es una ventaja).
DIFFERENTIAL_MIN_POINTS = 3.0


def _league_ownership_counts(client: BiwengerClient) -> dict[int, int]:
    """Cuántos managers de la liga (tú incluido) tienen a cada jugador.

    Solo lectura de datos de la liga (endpoints confirmados). Sirve para saber
    qué jugadores son 'diferenciales' (pocos los tienen)."""
    counts: dict[int, int] = {}
    for m in client.get_league_managers():
        for pid in client.get_manager_clauses(m["id"]):
            counts[int(pid)] = counts.get(int(pid), 0) + 1
    for pid in client.get_my_team().player_ids:
        counts[int(pid)] = counts.get(int(pid), 0) + 1
    return counts


def _safe_ownership_counts(client: BiwengerClient) -> tuple[dict[int, int], int]:
    """Cuenta cuántos managers tienen a cada jugador, tolerando fallos de red.
    Devuelve ({} , 0) si no se puede (para caer al capitán por puntos sin romper)."""
    try:
        managers = client.get_league_managers()
        counts = _league_ownership_counts(client)
        return counts, len(managers) + 1  # +1 = tú
    except Exception as exc:  # noqa: BLE001
        logger.warning("No pude leer propiedad de la liga (%s); capitán por puntos.", exc)
        return {}, 0


def differentials_message(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str:
    """Tus diferenciales (jugadores buenos que casi nadie más tiene = tu ventaja)
    y gemas libres (buenos jugadores que NADIE tiene y están en el mercado libre).

    Es solo información para decidir: no ficha ni vende nada por su cuenta."""
    catalog = catalog if catalog is not None else client.get_all_players()
    counts = _league_ownership_counts(client)
    team = client.get_my_team()
    mine = set(team.player_ids)

    yours = []
    for pid in mine:
        p = catalog.get(int(pid))
        if p is None:
            continue
        ep = predict(p)
        if counts.get(int(pid), 0) <= 1 and ep >= MIN_POINTS_TO_PROTECT:
            yours.append((p, ep))
    yours.sort(key=lambda x: x[1], reverse=True)

    gems = []
    for p in free_market_players(client, catalog):
        ep = predict(p)
        if counts.get(int(p.id), 0) == 0 and ep >= DIFFERENTIAL_MIN_POINTS:
            gems.append((p, ep))
    gems.sort(key=lambda x: x[1], reverse=True)

    if not yours and not gems:
        return ("🕵️ Sin diferenciales claros ahora mismo: los jugadores buenos "
                "están muy repartidos en tu liga.")

    lines = ["🕵️ Diferenciales (tu ventaja sobre la liga):", ""]
    if yours:
        lines.append("💎 Tuyos (casi nadie más los tiene, protégelos):")
        for p, ep in yours[:5]:
            lines.append(f"  {p.name} ({p.position.label}) — {ep} pts/j esperados")
        lines.append("")
    if gems:
        lines.append("🔓 Libres que NADIE tiene (fichaje sorpresa):")
        for p, ep in gems[:5]:
            lines.append(f"  {p.name} ({p.position.label}) — {ep} pts/j · {_fmt(p.price)}€")
        lines.append("")
    return "\n".join(lines).rstrip()


def rival_moves(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> list[str]:
    """Detecta fichajes/ventas NUEVOS de los rivales desde la última sincronización.

    Con dedup por estado en BD: la primera vez solo siembra el estado (sin avisar),
    y luego solo reporta lo que cambia. Un único aviso por movimiento, sin spam."""
    from data.db import detect_rival_moves

    catalog = catalog if catalog is not None else client.get_all_players()
    current: dict[str, dict] = {}
    for m in client.get_league_managers():
        ids = list(client.get_manager_clauses(m["id"]).keys())
        current[str(m["id"])] = {"name": m.get("name", "?"), "player_ids": ids}

    def _names(ids):
        return ", ".join((catalog[int(i)].name if int(i) in catalog else str(i)) for i in ids)

    messages = []
    for name, added, removed in detect_rival_moves(current):
        parts = []
        if added:
            parts.append(f"fichó a {_names(added)}")
        if removed:
            parts.append(f"soltó a {_names(removed)}")
        if parts:
            messages.append(f"🕵️ Movimiento rival — {name} {' y '.join(parts)}.")
    return messages


def collect_rival_moves(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> int:
    """Detecta los movimientos de rivales y los ACUMULA (no los envía) para el
    resumen diario. Se llama en cada sincronización; el envío es una vez al día."""
    from data.db import add_pending_rival_moves

    moves = rival_moves(client, catalog)  # detecta, actualiza estado y devuelve la lista
    if not moves:
        return 0
    # Guarda el texto limpio (sin el prefijo individual) para el resumen.
    texts = [m.replace("🕵️ Movimiento rival — ", "").rstrip(".") for m in moves]
    add_pending_rival_moves(texts)
    return len(texts)


def refresh_daily_analysis(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> None:
    """Calcula (en segundo plano) las infracciones del reglamento y la zona de
    castigo, y las guarda en caché. Es la parte PESADA (muchas peticiones), por eso
    se hace en un job periódico y NO al pulsar el botón."""
    import json

    from compliance.checker import compliance_lines, punishment_report
    from data.db import set_setting

    catalog = catalog if catalog is not None else client.get_all_players()
    try:
        lines = compliance_lines(client, catalog)
    except Exception as exc:  # noqa: BLE001
        logger.warning("refresh_daily_analysis: infracciones fallaron (%s)", exc)
        lines = []
    set_setting("cache_compliance", json.dumps(lines, ensure_ascii=False))

    try:
        pun = punishment_report(client, catalog) or ""
    except Exception as exc:  # noqa: BLE001
        logger.warning("refresh_daily_analysis: zona de castigo falló (%s)", exc)
        pun = ""
    set_setting("cache_punishment", pun)


def daily_digest(client: BiwengerClient | None = None, catalog: dict[int, Player] | None = None,
                 consume: bool = False) -> str | None:
    """Resumen diario, LEÍDO DE CACHÉ (instantáneo): movimientos de rivales
    acumulados del día + infracciones del reglamento + zona de castigo. Devuelve el
    texto o None si no hay nada.

    - `consume=True` (job de las 15:00): vacía los movimientos acumulados tras leerlos.
    - `consume=False` (botón bajo demanda): solo muestra, no vacía nada.
    """
    import json

    from data.db import (clear_pending_rival_moves, get_pending_rival_moves,
                         get_setting)

    parts: list[str] = []

    moves = get_pending_rival_moves()
    if moves:
        parts.append("🕵️ Movimientos de rivales de hoy:\n" +
                     "\n".join(f"  • {m}" for m in moves))

    try:
        infractions = json.loads(get_setting("cache_compliance") or "[]")
    except Exception:  # noqa: BLE001
        infractions = []
    if infractions:
        shown = infractions[:15]  # las más graves (ya vienen ordenadas)
        body = "\n".join(f"  • {x}" for x in shown)
        extra = len(infractions) - len(shown)
        if extra > 0:
            body += f"\n  …y {extra} más"
        parts.append("🚨 Posibles infracciones del reglamento:\n" + body)

    punishment = get_setting("cache_punishment") or ""
    if punishment:
        parts.append(punishment)

    if consume and moves:
        clear_pending_rival_moves()

    if not parts:
        return None
    return "\n\n".join(parts)
