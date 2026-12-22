"""Detector de infracciones del reglamento interno de la liga.

Las reglas concretas viven en `config/league_rules.py` (privado, en .gitignore).
Si ese fichero no existe, el detector queda apagado y no pasa nada. Todo esto es
SOLO lectura y SOLO informa: nunca actúa sobre la liga.

Reglas que comprueba:
- Cláusula por debajo del mínimo del reglamento (por tramos de valor). Fiable.
- Capitán con valor de mercado por encima del tope.
- Más de N jugadores del mismo club en el once.

Las dos últimas miran las alineaciones de la última jornada empezada, y solo si el tope no lo
impone ya Biwenger en los ajustes de la liga: entonces nadie puede pasarse, y un capitán que ha
subido de precio después saldría como infractor sin serlo.
"""
from __future__ import annotations

import importlib
import logging

from core.session import rate_limited

logger = logging.getLogger(__name__)


def _load_rules():
    """Carga config/league_rules.py si existe. Si no, devuelve None (detector off)."""
    try:
        rules = importlib.import_module("config.league_rules")
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, ModuleNotFoundError):  # el fichero está, pero no se puede leer
            logger.warning("No puedo leer config/league_rules.py (%s); el detector queda apagado.", exc)
        return None
    if not getattr(rules, "RULE_CHECK_ENABLED", False):
        return None
    return rules


def _fmt(n) -> str:
    return f"{int(n):,}".replace(",", ".")


def _team_names(catalog) -> dict:
    """team_id -> un nombre representativo (para nombrar el club en los avisos)."""
    names: dict = {}
    for p in catalog.values():
        if p.team_id is not None and p.team_id not in names:
            names[p.team_id] = getattr(p, "team_name", None) or f"equipo {p.team_id}"
    return names


def required_min_clause(vm: int, tiers) -> int:
    """Cláusula mínima exigida por el reglamento para un valor de mercado dado."""
    for upper, mult in tiers:
        if vm <= upper:
            return round(vm * mult)
    return round(vm * tiers[-1][1])


def check_low_clauses(client, catalog, rules) -> list[str]:
    """Jugadores de rivales con la cláusula por debajo del mínimo del reglamento."""
    if not getattr(rules, "CLAUSE_CHECK_ENABLED", True):
        return []  # desactivado: la cláusula base es config de la liga, no del manager
    tiers = getattr(rules, "CLAUSE_MIN_TIERS", None)
    if not tiers:
        return []
    # ¿Ya se exigen cláusulas? (empiezan después de cierta jornada).
    from_round = getattr(rules, "CLAUSE_RULES_FROM_ROUND", 0)
    try:
        current_round = client.get_round_number(client.get_active_round_id())  # nº de jornada, no id
    except Exception:  # noqa: BLE001
        current_round = 0
    if from_round and current_round and current_round <= from_round:
        return []

    # Solo "casos gordos": hueco mínimo (en €) y tope por rival, para no soltar
    # un tocho con toda la plantilla (las cláusulas bajas son sistemáticas).
    min_gap = getattr(rules, "CLAUSE_MIN_GAP", 0)
    max_per_manager = getattr(rules, "CLAUSE_MAX_PER_MANAGER", 0)

    found: list[tuple[int, str]] = []  # (hueco, texto) global, para ordenar
    for m in client.get_league_managers():
        try:
            clauses = client.get_manager_clauses(m["id"])
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sin cláusulas de %s: %s", m.get("name"), exc)
            if rate_limited(exc):
                break
            continue
        manager_hits: list[tuple[int, str]] = []
        for pid, info in clauses.items():
            player = catalog.get(int(pid))
            clause = info.get("clause")
            if player is None or not clause:
                continue
            req = required_min_clause(player.price, tiers)
            gap = req - int(clause)
            if gap <= 0 or gap < min_gap:  # cumple o el hueco es pequeño -> ignora
                continue
            manager_hits.append((gap,
                f"{m['name']}: {player.name} con cláusula {_fmt(clause)}€ "
                f"(mínimo del reglamento {_fmt(req)}€)"))
        manager_hits.sort(key=lambda x: x[0], reverse=True)
        if max_per_manager:
            manager_hits = manager_hits[:max_per_manager]
        found.extend(manager_hits)

    found.sort(key=lambda x: x[0], reverse=True)  # las más flagrantes primero
    return [t for _gap, t in found]


def _enforced_by_biwenger(client, read, limit: int) -> bool:
    """¿La propia liga ya impide pasar de `limit`? `read` saca el tope de sus ajustes (0 = no hay)."""
    try:
        league_limit = read(client.get_league_rules())
    except Exception:  # noqa: BLE001 - si no se sabe, se comprueba
        return False
    return 0 < league_limit <= limit


def check_expensive_captains(client, catalog, rules) -> list[str]:
    """Rivales que capitanean a un jugador por encima del tope de valor."""
    cap_max = getattr(rules, "CAPTAIN_MAX_VALUE", None)
    if not cap_max or _enforced_by_biwenger(client, lambda r: r.captain.max_price, cap_max):
        return []
    out: list[str] = []
    for m in client.get_league_managers():
        lu = client.get_manager_lineup(m["id"])
        if not lu or not lu.get("captain_id"):
            continue
        cap = catalog.get(int(lu["captain_id"]))
        if cap and cap.price > cap_max:
            out.append(
                f"{m['name']}: capitán {cap.name}, que vale ahora {_fmt(cap.price)}€ "
                f"(tope {_fmt(cap_max)}€)"
            )
    return out


def check_club_limit(client, catalog, rules) -> list[str]:
    """Rivales que alinean más de N jugadores del mismo club en el once."""
    max_per_club = getattr(rules, "MAX_PLAYERS_PER_CLUB", None)
    if not max_per_club or _enforced_by_biwenger(client, lambda r: r.max_per_club, max_per_club):
        return []
    names = _team_names(catalog)
    out: list[str] = []
    for m in client.get_league_managers():
        lu = client.get_manager_lineup(m["id"])
        if not lu:
            continue
        counts: dict = {}
        for pid in lu["player_ids"]:
            p = catalog.get(int(pid))
            if p is None or p.team_id is None:
                continue
            counts[p.team_id] = counts.get(p.team_id, 0) + 1
        for team_id, n in counts.items():
            if n > max_per_club:
                out.append(
                    f"{m['name']}: {n} jugadores del {names.get(team_id, 'mismo club')} "
                    f"en el once (máximo {max_per_club})"
                )
    return out


def compute_punishment(scores: dict, fines_by_position: dict) -> list[tuple]:
    """Zona de castigo: a partir de {nombre: puntos}, asigna las multas por puesto.

    El peor puntuado ocupa el último puesto. En empates dentro de la zona de
    castigo, la suma de las multas de los puestos afectados se reparte a partes
    iguales entre los empatados (reglamento 1.3). Devuelve [(nombre, multa €)].
    """
    if not scores or not fines_by_position:
        return []
    n = len(scores)
    ranked = sorted(scores.items(), key=lambda kv: kv[1])  # ascendente: peor primero
    # Puesto de cada manager: el peor (índice 0) es el puesto n.
    position = {name: n - i for i, (name, _pts) in enumerate(ranked)}

    from collections import defaultdict
    by_points = defaultdict(list)
    for name, pts in ranked:
        by_points[pts].append(name)

    out: list[tuple] = []
    for names in by_points.values():
        occupied = [position[nm] for nm in names]
        fines = [fines_by_position[p] for p in occupied if p in fines_by_position]
        if fines:
            share = round(sum(fines) / len(names), 2)
            for nm in names:
                out.append((nm, share))
    out.sort(key=lambda x: x[1], reverse=True)
    return out


def punishment_report(client, catalog) -> str | None:
    """La zona de castigo de la última jornada completa (quién paga y cuánto), con los puntos
    oficiales. None si está apagada o si Biwenger aún no los ha repartido."""
    rules = _load_rules()
    if rules is None or not getattr(rules, "PUNISHMENT_ENABLED", False):
        return None
    fines = getattr(rules, "PUNISHMENT_BY_POSITION", None)
    if not fines:
        return None
    try:
        round_id = client.get_recent_round_id()  # la que ya tiene puntos
        round_no = client.get_round_number(round_id)
    except Exception:  # noqa: BLE001
        round_id, round_no = None, 0
    if not round_id:
        return None
    # Margen tras el reinicio de la 2ª vuelta: sin sanciones esas jornadas (números de jornada).
    reset = getattr(rules, "RESET_ROUND", 0)
    margin = getattr(rules, "PUNISHMENT_MARGIN_AFTER_RESET", 0)
    if reset and margin and reset <= round_no < reset + margin:
        return None
    try:
        scores = client.get_round_manager_scores(round_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Zona de castigo sin puntos: %s", exc)
        return None
    penalties = compute_punishment(scores, fines)
    if not penalties:
        return None
    lines = [f"💸 Zona de castigo de la jornada {round_no or ''}".rstrip() + ":"]
    for name, fine in penalties:
        lines.append(f"  • {name} paga {fine:g}€")
    return "\n".join(lines)


def compliance_lines(client, catalog) -> list[str]:
    """Todas las infracciones detectadas ahora mismo (lista de textos). Vacía si el
    detector está apagado o no hay nada que reprochar."""
    rules = _load_rules()
    if rules is None:
        return []
    lines: list[str] = []
    for check in (check_low_clauses, check_expensive_captains, check_club_limit):
        try:
            lines.extend(check(client, catalog, rules))
        except Exception as exc:  # noqa: BLE001 - un chequeo no debe tumbar el resto
            logger.warning("Chequeo de reglamento falló (%s): %s", check.__name__, exc)
    return lines
