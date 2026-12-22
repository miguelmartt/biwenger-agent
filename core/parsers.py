"""Mapeo del JSON de Biwenger a los modelos. Funciones puras: ni red ni estado."""
from __future__ import annotations

from core.models import Player, Position, UpcomingFixture


def _active_difficulty(data: dict) -> dict[int, dict[int, float]]:
    """Dificultad de cada equipo en los partidos de la jornada activa: {game_id: {team_id: rating}}.

    Biwenger dejó de mandar la dificultad en `nextGames` (ahora solo trae los ids de los
    equipos); sigue viniendo en los partidos de `activeEvents`.
    """
    result: dict[int, dict[int, float]] = {}
    for event in data.get("activeEvents") or []:
        for game in event.get("games") or []:
            for side in ("home", "away"):
                s = game.get(side) or {}
                diff = s.get("difficulty")
                if s.get("id") is not None and isinstance(diff, dict) and diff.get("rating") is not None:
                    result.setdefault(game.get("id"), {})[int(s["id"])] = float(diff["rating"])
    return result


def _game_rating(game: dict, team_id: int, known: dict[int, dict[int, float]] | None) -> float | None:
    """La dificultad de `game` para `team_id`: la que venga en el partido o, si no, la de la jornada activa."""
    side = game.get("home") if (game.get("home") or {}).get("id") == team_id else game.get("away")
    diff = (side or {}).get("difficulty")
    if isinstance(diff, dict) and diff.get("rating") is not None:
        return float(diff["rating"])
    return (known or {}).get(game.get("id"), {}).get(team_id)


def _difficulty_by_team(teams: dict, known: dict[int, dict[int, float]] | None = None) -> dict[int, float]:
    """Mapa teamID -> dificultad (0-100) de su próximo partido, según Biwenger.

    Cada equipo trae `nextGames`; el primero es el próximo. Se toma la dificultad del
    lado que corresponde a este equipo (o la de la jornada activa, ver `_active_difficulty`).
    """
    result: dict[int, float] = {}
    for tid, tdata in (teams or {}).items():
        try:
            team_id = int(tid)
            games = tdata.get("nextGames") or []
            if not games:
                continue
            rating = _game_rating(games[0], team_id, known)
            if rating is not None:
                result[team_id] = rating
        except (ValueError, KeyError, TypeError):
            continue
    return result


def _team_name_by_id(teams: dict) -> dict[int, str]:
    """Mapa teamID -> nombre, para nombrar al rival en el calendario."""
    names: dict[int, str] = {}
    for tid, tdata in (teams or {}).items():
        try:
            names[int(tid)] = tdata.get("name") or str(tid)
        except (ValueError, TypeError):
            continue
    return names


def _team_fixtures(teams: dict, weeks: int,
                   known: dict[int, dict[int, float]] | None = None) -> dict[int, list[UpcomingFixture]]:
    """Convierte `nextGames` de cada equipo en una lista de próximos partidos.

    Para cada partido, determina de qué lado juega este equipo (home/away),
    saca al rival y la dificultad propia de ese partido. Igual que
    `_difficulty_by_team` pero recorriendo TODOS los próximos partidos, no solo
    el primero.
    """
    names = _team_name_by_id(teams)
    result: dict[int, list[UpcomingFixture]] = {}
    for tid, tdata in (teams or {}).items():
        try:
            team_id = int(tid)
        except (ValueError, TypeError):
            continue
        runs: list[UpcomingFixture] = []
        for game in (tdata.get("nextGames") or [])[:weeks]:
            if not isinstance(game, dict):
                continue
            side = "home" if (game.get("home") or {}).get("id") == team_id else "away"
            other = "away" if side == "home" else "home"
            opp = game.get(other) or {}
            rating = _game_rating(game, team_id, known)
            opp_name = opp.get("name") or names.get(opp.get("id"), "?")
            runs.append(
                UpcomingFixture(
                    opponent=opp_name,
                    is_home=(side == "home"),
                    difficulty=float(rating) if rating is not None else None,
                    date=int(game.get("date", 0) or 0),
                )
            )
        if runs:
            result[team_id] = runs
    return result


def _player_from_json(data: dict) -> Player:
    pos_raw = data.get("position", 0)
    try:
        position = Position(int(pos_raw))
    except (ValueError, KeyError):
        position = Position.MIDFIELDER

    return Player(
        id=int(data["id"]),
        name=data.get("name", "?"),
        position=position,
        price=int(data.get("price", 0)),
        price_increment=int(data.get("priceIncrement", 0) or 0),
        status=data.get("status", "ok") or "ok",
        fitness=_extract_fitness(data.get("fitness") or data.get("reports")),
        slug=data.get("slug"),
        team_id=data.get("teamID") or data.get("team"),
        price_history=_extract_prices(data.get("prices")),
    )


def _extract_prices(raw) -> list[tuple[int, int]]:
    """Normaliza el histórico `prices` = [[YYMMDD, precio], ...] a tuplas ordenadas."""
    if not raw or not isinstance(raw, list):
        return []
    out: list[tuple[int, int]] = []
    for item in raw:
        try:
            out.append((int(item[0]), int(item[1])))
        except (ValueError, TypeError, IndexError):
            continue
    out.sort(key=lambda t: t[0])
    return out


def _extract_fitness(raw) -> list[int]:
    """Extrae la lista de puntos por jornada de forma tolerante.

    La API puede devolver `fitness` (lista directa de puntos) o `reports`
    (lista de objetos con `points`). Se normaliza a lista de enteros.
    """
    if not raw:
        return []
    points: list[int] = []
    for item in raw:
        if isinstance(item, (int, float)):
            points.append(int(item))
        elif isinstance(item, dict):
            p = item.get("points")
            if isinstance(p, (int, float)):
                points.append(int(p))
            elif isinstance(p, dict):
                # reports puede traer puntos por sistema de puntuación; usa el "1" (Biwenger)
                val = p.get("1")
                if isinstance(val, (int, float)):
                    points.append(int(val))
    return points


def _report_round_id(report) -> int | None:
    """La jornada de un report del detalle de un jugador. Biwenger la da en match.round
    (antes venía en round) y los partidos que no jugó llegan como [] en vez de un objeto."""
    if not isinstance(report, dict):
        return None
    rnd = (report.get("match") or {}).get("round") or report.get("round") or {}
    return int(rnd["id"]) if isinstance(rnd, dict) and rnd.get("id") is not None else None
