"""La competición y sus jornadas: qué se juega, contra quién, qué pasó y cuántos puntos dio.

Tres cosas de la API de Biwenger que explican lo que hay aquí (comprobadas en diciembre de 2026):

  - Una jornada se puede jugar en varias partes («Jornada 8» y, semanas después, «Jornada 8
    (aplazada)»), cada una con su id, y los ids no van en orden cronológico: el orden bueno es el
    de `season.rounds`. Que cada parte puntúe aparte o no lo decide cada liga (ver core/rules.py).
    Si no, todas puntúan con el once de la primera, y ahí suma la clasificación los puntos de la
    jornada entera. Con cada parte llegan los partidos de todas (ver `own_games`).
  - La dificultad de los partidos viene en `activeEvents` mientras la jornada no ha empezado (al
    empezar, Biwenger la quita); la de las siguientes, solo dentro de la jornada anterior (`next`).
  - Los puntos por jugador de `rounds/la-liga/{id}` cambian de una petición a otra, así que no se
    usan. Los buenos son los del detalle de cada jugador, y los de cada mánager salen de la
    clasificación de `rounds/league/{id}`, que es acumulada. De `rounds/la-liga/{id}` sí valen los
    goles, los resultados y los puntos en otra posición.

Lo de LaLiga (jugadores, jornadas y partidos) se pide sin la cuenta, como hace la web de Biwenger; con ella,
solo lo de tu liga.
"""
from __future__ import annotations

import logging
import re
import time

from core.models import LivePlayerEvent, RoundInfo, RoundRow, UpcomingFixture
from core.parsers import (
    _active_difficulty,
    _report_round_id,
    _team_fixtures,
    _team_name_by_id,
    first_kickoff,
    fixtures_from_rounds,
    own_games,
    parse_lineup,
    ref_id,
    report_points,
)
from core.rules import LeagueRules, parse_league_rules
from core.session import API_BASE, PUBLIC_BASE, BiwengerSession, rate_limited

logger = logging.getLogger(__name__)

COMPETITION = "la-liga"
# Los datos de la competición son pesados y varios trabajos los piden seguidos: se reusan un minuto.
COMPETITION_TTL = 60
LEAGUE_ROUND_TTL = 60
# Las reglas de la liga y la dificultad de las próximas jornadas cambian muy poco. Si no se pueden
# leer, se vuelve a intentar a los cinco minutos.
RULES_TTL = 6 * 3600
UPCOMING_TTL = 6 * 3600
RETRY_TTL = 5 * 60
# El horario de la jornada, para saber cada pocos minutos si hay partido sin volver a descargarla.
SCHEDULE_TTL = 30 * 60
# Desde que empieza un partido, el rato en que puede haber novedades.
LIVE_WINDOW = int(2.5 * 3600)
GOAL_EVENTS = (1, 2)  # gol y gol de penalti
# Los partidos de una jornada entera. Con menos, algún equipo no juega: para él cuenta la siguiente.
WHOLE_ROUND = 10


def _round_number(name) -> int:
    """«Jornada 8 (aplazada)» -> 8; 0 si no lleva número."""
    match = re.search(r"(\d+)", str(name or ""))
    return int(match.group(1)) if match else 0


class CompetitionApi(BiwengerSession):
    """Lo que se lee de la competición y de las jornadas de tu liga."""

    def __init__(self, app_version: str | None = None, league_id: str | None = None,
                 team_id: str | None = None) -> None:
        super().__init__(app_version, league_id, team_id)
        self._competition_cache: tuple[float, dict] | None = None
        self._rules_cache: tuple[float, LeagueRules] | None = None              # (caduca, reglas)
        self._league_rounds_cache: dict[int | None, tuple[float, dict]] = {}
        self._following_cache: tuple[float, tuple, int, list[dict]] | None = None  # (caduca, clave, n, jornadas)
        self._schedule_cache: tuple[float, list[int]] | None = None             # (caduca, inicios)

    # ------------------------------------------------------------------ #
    # Reglas de la liga y datos de la competición
    # ------------------------------------------------------------------ #
    def get_league_rules(self) -> LeagueRules:
        """Las reglas de tu liga (capitán, ariete, formaciones, puntuación…). Se guardan 6 horas."""
        now = time.monotonic()
        if self._rules_cache and now < self._rules_cache[0]:
            return self._rules_cache[1]
        data = self._request(
            "GET", f"{API_BASE}/league", params={"include": "all", "fields": "*,settings"}
        )["data"]
        rules = parse_league_rules(data)
        self._rules_cache = (now + (RULES_TTL if rules.known else RETRY_TTL), rules)
        return rules

    def _rules_or_default(self) -> LeagueRules:
        try:
            return self.get_league_rules()
        except Exception as exc:  # noqa: BLE001 - sin poder leerlas, las últimas o los valores prudentes
            logger.warning("No pude leer las reglas de la liga (%s); uso las %s.", type(exc).__name__,
                           "últimas que leí" if self._rules_cache else "de por defecto")
            return self._rules_cache[1] if self._rules_cache else LeagueRules()

    def _competition_data(self) -> dict:
        """Datos de LaLiga (jugadores, equipos, temporada y jornada activa), con un minuto de caché
        y los puntos en el sistema de tu liga."""
        now = time.monotonic()
        if self._competition_cache and now - self._competition_cache[0] < COMPETITION_TTL:
            return self._competition_cache[1]
        score_id = self._rules_or_default().score_id
        data = self._request(
            "GET", f"{PUBLIC_BASE}/competitions/{COMPETITION}/data", params={"lang": "es", "score": score_id}
        )["data"]
        self._competition_cache = (now, data)
        return data

    def _round_data(self, round_id: int) -> dict:
        """Los partidos de una jornada: resultados, eventos y la jornada siguiente (`next`)."""
        return self._request(
            "GET", f"{PUBLIC_BASE}/rounds/{COMPETITION}/{int(round_id)}", params={"lang": "es"}
        )["data"] or {}

    # ------------------------------------------------------------------ #
    # Qué jornada toca
    # ------------------------------------------------------------------ #
    # OJO: rounds/league NO sirve para saber qué jornada toca: entre jornadas apunta a la ya
    # terminada y a veces a una «Jornada N (aplazada)». La fiable es activeEvents.
    def _active_event(self) -> dict | None:
        """La jornada que Biwenger da por activa. Al acabar una no da ninguna, hasta que activa la otra."""
        events = self._competition_data().get("activeEvents") or []
        active = next((e for e in events if e.get("type") == "round"), None)
        return self._with_its_games(active) if active else None

    def _with_its_games(self, rnd: dict) -> dict:
        """La jornada sin los partidos de sus otras partes. Con la primera se quedan todos, porque tu once
        vale para la jornada entera, salvo que la liga las divida."""
        games = own_games(rnd)
        if len(games) == len(rnd.get("games") or []):
            return rnd
        info = self.get_round_info(ref_id(rnd))
        first_of_many = info is not None and info.id == ref_id(rnd) and len(info.part_ids) > 1
        return rnd if first_of_many else {**rnd, "games": games}

    def get_active_round(self) -> dict | None:
        """La jornada de LaLiga que se está jugando o, entre dos, la que viene: {id, name, games}."""
        return self._active_event() or next(iter(self._following_rounds(None, True, 1)), None)

    def get_active_round_id(self) -> int | None:
        active = self.get_active_round()
        return ref_id(active) if active else self._league_round_id()

    def _league_round_id(self) -> int | None:
        data = self._request("GET", f"{API_BASE}/rounds/league")["data"]
        return ref_id((data or {}).get("round"))

    def _season_rounds(self) -> list[dict]:
        return list((self._competition_data().get("season") or {}).get("rounds") or [])

    def get_league_rounds(self) -> list[RoundInfo]:
        """Las jornadas como las cuenta tu liga, en el orden en que se completan.

        Salvo que la liga divida las jornadas, la parte aplazada (o adelantada) no puntúa aparte:
        la jornada no está terminada hasta que se juega la última de sus partes."""
        divided = self._rules_or_default().divided_rounds
        groups: dict[object, list[tuple[int, dict]]] = {}
        for index, raw in enumerate(self._season_rounds()):
            if ref_id(raw) is None:
                continue
            number = _round_number(raw.get("name"))
            key = ("n", number) if number and not divided else ("id", ref_id(raw))
            groups.setdefault(key, []).append((index, raw))

        rounds: list[tuple[int, RoundInfo]] = []
        for parts in groups.values():
            main = parts[0][1]
            rounds.append((parts[-1][0], RoundInfo(
                id=ref_id(main) or 0,
                name=str(main.get("name") or ""),
                number=_round_number(main.get("name")),
                part_ids=tuple(ref_id(raw) or 0 for _, raw in parts),
                finished=all(raw.get("status") == "finished" for _, raw in parts),
            )))
        return [info for _, info in sorted(rounds, key=lambda item: item[0])]

    def get_round_info(self, round_id: int | None) -> RoundInfo | None:
        """La jornada a la que pertenece un id (el suyo o el de una de sus partes)."""
        return next((r for r in self.get_league_rounds() if round_id in r.part_ids), None)

    def get_recent_round_id(self) -> int | None:
        """La última jornada completa: la que ya tiene puntos. None si aún no hay ninguna."""
        finished = [r.id for r in self.get_league_rounds() if r.finished]
        return finished[-1] if finished else None

    def get_lineup_round(self) -> dict | None:
        """La jornada activa, si tu alineación de ahora cuenta para ella. La parte aplazada de una
        jornada anterior no: puntúa con el once de entonces, salvo que la liga divida jornadas."""
        active = self.get_active_round()
        info = self.get_round_info(ref_id(active)) if active else None
        if active and info and info.id != ref_id(active):
            return None
        return active

    def get_round_number(self, round_id: int | None) -> int:
        """El número de jornada ("Jornada 11" → 11) de un id interno de Biwenger; 0 si no se sabe.
        Las reglas de la liga hablan de números de jornada, no de ids (4909…)."""
        if not round_id:
            return 0
        rounds = [*self._season_rounds(), self._active_event() or {}]
        return next((_round_number(r.get("name")) for r in rounds if ref_id(r) == int(round_id)), 0)

    # ------------------------------------------------------------------ #
    # Calendario y dificultad
    # ------------------------------------------------------------------ #
    def _upcoming_rounds(self, weeks: int) -> list[dict]:
        """La jornada activa y las que le siguen, con sus partidos y su dificultad, hasta juntar
        `weeks` enteras sin empezar."""
        active = self._active_event()
        started = first_kickoff(active) <= time.time()  # a unos equipos ya no les cuenta: hace falta otra
        whole = len(own_games(active)) >= WHOLE_ROUND
        missing = weeks if started or not whole else weeks - 1
        return ([active] if active else []) + (self._following_rounds(active, started, missing) if missing else [])

    def _following_rounds(self, active: dict | None, started: bool, count: int) -> list[dict]:
        """Las jornadas que siguen a la activa. Cada una sale de la anterior, así que cuesta una
        petición por jornada: el resultado se guarda 6 horas."""
        key = (ref_id(active), started)
        now, ttl, cache = time.monotonic(), UPCOMING_TTL, self._following_cache
        if cache and now < cache[0] and cache[1] == key and cache[2] >= count:
            return cache[3]

        chain: list[dict] = []
        last = ref_id(active)
        if last is None:
            finished = [r for r in self._season_rounds() if r.get("status") == "finished"]
            last = ref_id(finished[-1]) if finished else None
        whole = 0
        for _ in range(count + 2):  # tope de peticiones, por si Biwenger encadena partes sueltas
            if whole >= count or not last:
                break
            try:
                following = self._round_data(last).get("next") or {}
            except Exception as exc:  # noqa: BLE001 - mejor un calendario corto que ninguno
                logger.warning("Sin la jornada que sigue a la %s (%s); el calendario se queda corto.",
                               last, type(exc).__name__)
                ttl = RETRY_TTL
                break
            games = following.get("games") or []
            if not games:
                break
            chain.append(following)
            last = ref_id(following)
            whole += len(games) >= WHOLE_ROUND
        self._following_cache = (now + ttl, key, count, chain)
        return chain

    def get_coming_round(self, for_lineup: bool = False) -> dict | None:
        """La próxima jornada sin empezar: la activa hasta que rueda el balón y, desde entonces, la
        siguiente (Biwenger no cambia de jornada activa hasta el día después del último partido).

        Con `for_lineup`, la jornada para la que vale el once que pongas ahora: la parte aplazada de
        otra no lo es, porque puntúa con el once de entonces."""
        for rnd in self._upcoming_rounds(1):
            if first_kickoff(rnd) <= time.time():
                continue
            info = self.get_round_info(ref_id(rnd)) if for_lineup else None
            if info is None or info.id == ref_id(rnd):
                return rnd
        return None

    def get_next_fixtures(self) -> dict[int, UpcomingFixture]:
        """El partido de cada equipo en la jornada para la que vale el once que pongas ahora."""
        rnd = self.get_coming_round(for_lineup=True)
        names = _team_name_by_id(self._competition_data().get("teams") or {})
        return {team: run[0] for team, run in fixtures_from_rounds([rnd] if rnd else [], names, 1).items()}

    def get_team_fixtures(self, weeks: int = 5) -> dict[int, list[UpcomingFixture]]:
        """Los próximos `weeks` partidos de cada equipo, con la dificultad que Biwenger le da a ESE
        equipo. Los equipos traen su siguiente partido; el resto sale de las próximas jornadas."""
        data = self._competition_data()
        teams = data.get("teams") or {}
        listed = _team_fixtures(teams, weeks, _active_difficulty(data))
        complete = bool(listed) and all(
            len(run) >= weeks and run[0].difficulty is not None for run in listed.values())
        if complete:
            return listed
        chained = fixtures_from_rounds(self._upcoming_rounds(weeks), _team_name_by_id(teams), weeks)
        return {team: chained.get(team) or listed[team] for team in {*chained, *listed}}

    # ------------------------------------------------------------------ #
    # En directo
    # ------------------------------------------------------------------ #
    def has_live_games(self, now_epoch: int) -> bool:
        """¿Hay algún partido de la jornada en curso ahora mismo? (ventana de unas 2,5 h).

        Se pregunta cada 5 minutos, así que el horario se guarda media hora: bajar cada vez la
        competición entera, con sus más de 500 jugadores, sería un derroche."""
        now = time.monotonic()
        if not self._schedule_cache or now >= self._schedule_cache[0]:
            active = self.get_active_round() or {}
            starts = [int(g["date"]) for g in active.get("games") or [] if g.get("date")]
            self._schedule_cache = (now + SCHEDULE_TTL, starts)
        return any(start <= now_epoch <= start + LIVE_WINDOW for start in self._schedule_cache[1])

    def get_my_live_events(self, my_player_ids: list[int]) -> list[LivePlayerEvent]:
        """Eventos (goles, asistencias, tarjetas...) de TUS jugadores en la jornada activa.

        Salen de rounds/la-liga/{id}, que Biwenger va rellenando mientras se juega: una sola
        petición para toda la jornada. (El detalle de cada jugador no sirve: no incluye la jornada
        en curso hasta que termina.)
        """
        round_id = self.get_active_round_id()
        if not round_id:
            return []
        mine = {int(pid) for pid in my_player_ids}
        events: list[LivePlayerEvent] = []
        for report in _reports(self._with_its_games(self._round_data(round_id))):
            player = report.get("player") or {}
            if ref_id(player) not in mine:
                continue
            for ev in report.get("events") or []:
                events.append(LivePlayerEvent(
                    player_id=ref_id(player) or 0, player_name=player.get("name", "?"),
                    event_type=int(ev.get("type", 0) or 0),
                    minute=int(ev.get("metadata", 0) or 0),
                    round_id=int(round_id),
                ))
        return events

    # ------------------------------------------------------------------ #
    # Qué pasó en una jornada
    # ------------------------------------------------------------------ #
    def _league_round(self, round_id: int | None) -> dict:
        """`rounds/league/{id}`: la clasificación acumulada hasta esa jornada y el once de cada uno."""
        now = time.monotonic()
        cached = self._league_rounds_cache.get(round_id)
        if cached and now < cached[0]:
            return cached[1]
        url = f"{API_BASE}/rounds/league" + (f"/{int(round_id)}" if round_id else "")
        data = self._request("GET", url)["data"] or {}
        self._league_rounds_cache = {k: v for k, v in self._league_rounds_cache.items() if now < v[0]}
        self._league_rounds_cache[round_id] = (now + LEAGUE_ROUND_TTL, data)
        return data

    def get_round_table(self, round_id: int) -> list[RoundRow]:
        """Los puntos OFICIALES de cada mánager en una jornada, del primero al último, con su once.

        Biwenger da la clasificación acumulada hasta cada jornada: los puntos de una son la
        diferencia con la anterior. Vacío si aún no los ha repartido o si no se puede saber (por
        ejemplo, si la liga puso los puntos a cero entre medias)."""
        order = [ref_id(r) for r in self._season_rounds()]
        if int(round_id) not in order:
            return []
        index = order.index(int(round_id))
        current = _standings(self._league_round(int(round_id)))
        before = {ref_id(row): _points(row) for row in _standings(self._league_round(order[index - 1]))} \
            if index else {}
        rows = [RoundRow(
            manager_id=ref_id(row) or 0, name=str(row.get("name") or "?"),
            points=_points(row) - before.get(ref_id(row), 0),
            me=str(ref_id(row)) == str(self._team_id), lineup=parse_lineup(row.get("lineup")),
            counted=(row.get("lineup") or {}).get("count") is not False,
        ) for row in current]
        if not any(r.points for r in rows):
            return []
        if sum(r.points < 0 for r in rows) > len(rows) / 2:
            logger.warning("La clasificación baja de una jornada a otra: ¿se han reiniciado los puntos?")
            return []
        return sorted(rows, key=lambda r: -r.points)

    def get_round_player_points(self, round_id: int, player_ids: list[int]) -> dict[int, dict]:
        """Puntos que hicieron unos jugadores en una jornada (sumando sus partes), con el sistema de
        puntuación de la liga: {id: {name, points}}. `points` es None si no jugó; el que no aparece es
        que no se ha podido leer."""
        info = self.get_round_info(int(round_id))
        parts = set(info.part_ids) if info else {int(round_id)}
        out: dict[int, dict] = {}
        for pid in player_ids:
            try:
                name, by_round = self.get_player_rounds(int(pid))
            except Exception as exc:  # noqa: BLE001
                logger.warning("Sin puntos de jornada para %s: %s", pid, type(exc).__name__)
                if rate_limited(exc):
                    break
                continue
            played = [by_round[r] for r in parts if by_round.get(r) is not None]
            out[int(pid)] = {"name": name, "points": sum(played) if played else None}
        return out

    def get_player_rounds(self, player_id: int) -> tuple[str, dict[int, float | None]]:
        """(nombre, {jornada: puntos}) de un jugador esta temporada; None en las que no jugó. Una sola
        petición para todas las jornadas. Las que no aparecen es que su equipo no jugaba."""
        data = self._request(
            "GET", f"{PUBLIC_BASE}/players/{COMPETITION}/{int(player_id)}",
            params={"lang": "es", "fields": "id,name,reports(match(round),points)"},
        )["data"] or {}
        score_id = self._rules_or_default().score_id
        by_round: dict[int, float | None] = {}
        for report in data.get("reports") or []:
            round_id = _report_round_id(report)
            if round_id is not None:
                by_round[round_id] = report_points(report, score_id)
        return str(data.get("name") or "?"), by_round

    def get_round_details(self, round_id: int) -> tuple[list[dict], dict[int, dict]]:
        """(resultados, jugadores) de una jornada ya jugada, con una sola petición. De cada jugador,
        sus goles y los puntos que daba en otra posición: {id: {goals, alt}}."""
        data = self._with_its_games(self._round_data(round_id))
        results = []
        for g in data.get("games") or []:
            home, away = g.get("home") or {}, g.get("away") or {}
            hs, as_ = home.get("score"), away.get("score")
            if hs is None or as_ is None:
                continue
            pick = "1" if hs > as_ else ("2" if as_ > hs else "X")
            results.append({"home": home.get("name", "?"), "away": away.get("name", "?"),
                            "home_score": hs, "away_score": as_, "pick": pick})
        players: dict[int, dict] = {}
        for report in _reports(data):
            pid = ref_id(report.get("player"))
            if pid is None:
                continue
            entry = players.setdefault(pid, {"goals": 0, "alt": {}})
            entry["goals"] += sum(1 for e in report.get("events") or [] if e.get("type") in GOAL_EVENTS)
            for pos, alt in (report.get("altPositions") or {}).items():
                if isinstance(alt, dict) and isinstance(alt.get("points"), (int, float)):
                    entry["alt"][int(pos)] = alt["points"]
        return results, players

    def get_round_results(self, round_id: int) -> list[dict]:
        """Resultados reales de los partidos de una jornada ya jugada."""
        return self.get_round_details(round_id)[0]


def _reports(round_data: dict):
    """Los informes de jugador de una jornada (los que no llegan como objeto se saltan)."""
    for game in round_data.get("games") or []:
        for side in ("home", "away"):
            for report in (game.get(side) or {}).get("reports") or []:
                if isinstance(report, dict):
                    yield report


def _standings(league_round: dict) -> list[dict]:
    return [row for row in (league_round.get("league") or {}).get("standings") or []
            if isinstance(row, dict) and ref_id(row) is not None]


def _points(row: dict) -> int:
    return int(row.get("points") or 0)

