"""Mapeo del JSON de Biwenger a los modelos. Funciones puras: ni red ni estado."""
from __future__ import annotations

from core.models import Fixture, Lineup, Player, Position, UpcomingFixture

# Motivos de no jugar que no dicen nada de si es titular: no cuentan para la titularidad.
_JUSTIFIED_ABSENCES = frozenset({"injured", "sanctioned", "suspended", "discarded"})


def ref_id(value) -> int | None:
    """El id de una referencia de Biwenger, que llega como número o como objeto {"id": …}.
    El capitán era un número hasta que, a mitad de la temporada 2026-27, pasó a ser un objeto."""
    if isinstance(value, dict):
        value = value.get("id")
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value) or None
    except (TypeError, ValueError):
        return None


def parse_lineup(raw) -> Lineup | None:
    """Una alineación de Biwenger, o None si no hay ninguna puesta. Los huecos llegan como null."""
    if not isinstance(raw, dict):
        return None
    slots = [ref_id(slot) for slot in raw.get("playersID") or raw.get("players") or []]
    player_ids = [pid for pid in slots if pid is not None]
    if not player_ids:
        return None
    return Lineup(
        formation=str(raw.get("type") or ""),
        player_ids=player_ids,
        captain_id=ref_id(raw.get("captain")),
        striker_id=ref_id(raw.get("striker")),
        coach_id=ref_id(raw.get("coach")),
        reserve_ids=[ref_id(slot) for slot in raw.get("reservesID") or raw.get("reserves") or []],
        slots=slots,
    )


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
    return (known or {}).get(ref_id(game) or 0, {}).get(team_id)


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

    Para cada partido, determina de qué lado juega este equipo (home/away) y saca al rival y la
    dificultad propia de ese partido.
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
            opp_name = opp.get("name") or names.get(ref_id(opp) or 0, "?")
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


def own_games(rnd: dict | None) -> list[dict]:
    """Los partidos de esa parte de la jornada. Si se juega en varias, Biwenger manda con cada una los de
    todas y en `round` dice de cuál es cada partido; cuando no lo dice, es de la que se ha pedido."""
    return [g for g in (rnd or {}).get("games") or [] if ref_id(g.get("round")) in (None, ref_id(rnd))]


def first_kickoff(rnd: dict | None) -> int:
    """Cuándo empieza el primer partido de una jornada (epoch); 0 si no se sabe."""
    return min((int(g["date"]) for g in (rnd or {}).get("games") or [] if g.get("date")), default=0)


def round_fixtures(rnd: dict | None) -> list[Fixture]:
    """Los partidos de una jornada con la dificultad de cada equipo (y su desglose), que es de donde
    sale el pronóstico de la quiniela."""
    def rating(side: dict) -> float | None:
        return (side.get("difficulty") or {}).get("rating")

    def components(side: dict) -> dict[str, float]:
        detail = side.get("difficulty") or {}
        return {key: float(detail[key][0]) for key in ("standings", "homeAway", "form", "goalDiff")
                if isinstance(detail.get(key), list) and detail[key]}  # formato [valor, peso]

    fixtures: list[Fixture] = []
    for g in (rnd or {}).get("games") or []:
        home, away = g.get("home") or {}, g.get("away") or {}
        fixtures.append(Fixture(
            home=home.get("name", "?"), away=away.get("name", "?"),
            home_difficulty=rating(home), away_difficulty=rating(away), status=g.get("status", ""),
            home_components=components(home), away_components=components(away), date=int(g.get("date", 0) or 0),
        ))
    return fixtures


def fixtures_from_rounds(rounds: list[dict], names: dict[int, str],
                         weeks: int) -> dict[int, list[UpcomingFixture]]:
    """Los próximos partidos de cada equipo a partir de las jornadas que vienen, por fecha. Los que
    ya se han jugado, se están jugando o no tienen fecha no cuentan."""
    result: dict[int, list[UpcomingFixture]] = {}
    seen: set[int] = set()
    for rnd in rounds:
        for game in rnd.get("games") or []:
            if game.get("id") in seen or game.get("status") not in (None, "", "pending", "preview"):
                continue
            seen.add(game.get("id"))
            for side, other in (("home", "away"), ("away", "home")):
                team_id, rival = ref_id(game.get(side)), game.get(other) or {}
                if team_id is None:
                    continue
                result.setdefault(team_id, []).append(UpcomingFixture(
                    opponent=rival.get("name") or names.get(ref_id(rival) or 0, "?"),
                    is_home=side == "home",
                    difficulty=_game_rating(game, team_id, None),
                    date=int(game.get("date", 0) or 0),
                ))
    # Con una jornada puede venir también el partido de otra de sus partes, que se juega semanas después.
    return {team: sorted(run, key=lambda f: f.date or float("inf"))[:weeks] for team, run in result.items()}


def _player_from_json(data: dict, score_id: int | None = None) -> Player:
    pos_raw = data.get("position", 0)
    try:
        position = Position(int(pos_raw))
    except (ValueError, TypeError):
        position = Position.MIDFIELDER

    # El catálogo trae `fitness` con el partido más reciente PRIMERO; el detalle de un jugador
    # trae `reports` en orden cronológico. Aquí todo queda en orden cronológico.
    recent = data.get("fitness")
    fitness = (_extract_fitness(list(reversed(recent))) if isinstance(recent, list) and recent
               else _extract_fitness(data.get("reports"), score_id))
    return Player(
        id=int(data["id"]),
        name=data.get("name", "?"),
        position=position,
        price=int(data.get("price", 0) or 0),
        price_increment=int(data.get("priceIncrement", 0) or 0),
        status=data.get("status", "ok") or "ok",
        fitness=fitness,
        slug=data.get("slug"),
        team_id=ref_id(data.get("teamID") or data.get("team")),
        price_history=_extract_prices(data.get("prices")),
        points_last_season=int(data.get("pointsLastSeason", 0) or 0),
        season_points=int(data.get("points", 0) or 0) if not isinstance(data.get("points"), dict) else 0,
        games_played=int(data.get("playedHome", 0) or 0) + int(data.get("playedAway", 0) or 0),
        starter_rate=_starter_rate(recent),
        alt_positions=_alt_positions(data.get("altPositions"), position),
    )


def _alt_positions(raw, natural: Position) -> tuple[int, ...]:
    """Las otras posiciones en las que Biwenger deja alinearlo ([3] o [{"id": 3}], según dónde)."""
    ids = (ref_id(item) for item in raw) if isinstance(raw, list) else ()
    return tuple(i for i in ids if i in (1, 2, 3, 4) and i != int(natural))


def _starter_rate(recent) -> float:
    """De sus últimos partidos, cuántos jugó (0-1). Biwenger da los puntos si jugó y, si no, el
    motivo o null. Los que se perdió lesionado o sancionado no cuentan. 1.0 si no hay datos."""
    if not isinstance(recent, list):
        return 1.0
    counted = [item for item in recent if item not in _JUSTIFIED_ABSENCES]
    if not counted:
        return 1.0
    return sum(isinstance(item, (int, float)) for item in counted) / len(counted)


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


def _extract_fitness(raw, score_id: int | None = None) -> list[int]:
    """Extrae la lista de puntos por jornada de forma tolerante.

    La API puede devolver `fitness` (lista directa de puntos) o `reports`
    (lista de objetos con `points`). Se normaliza a lista de enteros.
    """
    if not raw:
        return []
    points: list[int] = []
    for item in raw:
        value = report_points(item, score_id) if isinstance(item, dict) else item
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            points.append(int(value))
    return points


def report_points(report, score_id: int | None = None) -> float | None:
    """Los puntos de un partido con el sistema de puntuación de la liga, o None si no lo jugó.
    El detalle de un jugador los da para todos a la vez: {"1": 2, "2": 5, "5": 4…}."""
    points = report.get("points") if isinstance(report, dict) else None
    if isinstance(points, dict):
        points = points.get(str(score_id)) if score_id and str(score_id) in points else next(
            (points[key] for key in ("5", "1") if points.get(key) is not None), None)
    return points if isinstance(points, (int, float)) and not isinstance(points, bool) else None


def _report_round_id(report) -> int | None:
    """La jornada de un report del detalle de un jugador. Biwenger la da en match.round
    (antes venía en round) y los partidos que no jugó llegan como [] en vez de un objeto."""
    if not isinstance(report, dict):
        return None
    return ref_id((report.get("match") or {}).get("round") or report.get("round"))
