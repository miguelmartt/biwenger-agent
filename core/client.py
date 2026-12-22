"""Cliente de Biwenger: lo que el agente lee y las acciones que puede hacer.

La sesión (login, cabeceras, versión de la app y reintentos) está en `core/session.py` y el
mapeo del JSON a los modelos en `core/parsers.py`: si Biwenger cambia su API, se toca aquí
y en esos dos archivos, y en ningún otro.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone

from config.settings import settings
from core.models import (
    Fixture,
    LivePlayerEvent,
    Lineup,
    MarketListing,
    Player,
    TeamState,
    UpcomingFixture,
)
from core.parsers import (
    _active_difficulty,
    _difficulty_by_team,
    _player_from_json,
    _report_round_id,
    _team_fixtures,
)
from core.session import (
    API_BASE,
    BiwengerAuthError,
    BiwengerSession,
    BiwengerTokenExpired,
    BiwengerVersionError,
    detect_app_version,
)

logger = logging.getLogger(__name__)

__all__ = ["API_BASE", "COMPETITION", "BiwengerAuthError", "BiwengerClient", "BiwengerTokenExpired",
           "BiwengerVersionError", "detect_app_version"]

COMPETITION = "la-liga"
# Los datos de la competición son pesados y varios jobs los piden seguidos: se reusan un minuto.
COMPETITION_TTL = 60


class BiwengerClient(BiwengerSession):
    def __init__(
        self,
        app_version: str | None = None,
        league_id: str | None = None,
        team_id: str | None = None,
    ) -> None:
        super().__init__(app_version, league_id, team_id)
        self._competition_cache: tuple[float, dict] | None = None

    # ------------------------------------------------------------------ #
    # Lectura de estado  (endpoints confirmados)
    # ------------------------------------------------------------------ #
    def get_my_team(self) -> TeamState:
        fields = "*,lineup(type,captain,playersID),players(id,owner),balance"
        data = self._request("GET", f"{API_BASE}/user", params={"fields": fields})["data"]

        owned = {p["id"]: p.get("owner", {}) for p in data.get("players", [])}
        lineup_raw = data.get("lineup") or {}
        lineup = None
        if lineup_raw.get("playersID"):
            lineup = Lineup(
                formation=lineup_raw.get("type", ""),
                player_ids=list(lineup_raw.get("playersID", [])),
                captain_id=lineup_raw.get("captain"),
            )
        return TeamState(
            team_id=int(self._team_id),
            name=data.get("name", ""),
            balance=int(data.get("balance", 0)),
            player_ids=list(owned.keys()),
            lineup=lineup,
            owned=owned,
        )

    def get_balance(self) -> int:
        data = self._request("GET", f"{API_BASE}/user", params={"fields": "balance"})["data"]
        return int(data.get("balance", 0))

    def get_market(self) -> list[MarketListing]:
        """Devuelve TODOS los jugadores a la venta (libres y de compañeros).

        Usa `free_market_only()` abajo si solo quieres los del mercado libre
        (regla del usuario: no fichar a los que venden compañeros).
        """
        data = self._request("GET", f"{API_BASE}/market")["data"]
        listings: list[MarketListing] = []
        for sale in data.get("sales", []):
            user = sale.get("user")
            listings.append(
                MarketListing(
                    player_id=sale["player"]["id"],
                    price=int(sale.get("price", 0)),
                    until=datetime.fromtimestamp(sale["until"], tz=timezone.utc),
                    seller_id=user.get("id") if user else None,
                    seller_name=user.get("name") if user else None,
                )
            )
        return listings

    def get_player(self, player_id: int) -> Player:
        """Detalle completo de un jugador (nombre, posición, precio, tendencia, puntos)."""
        fields = "*,prices,reports(round,points)"
        data = self._request(
            "GET",
            f"{API_BASE}/players/{COMPETITION}/{player_id}",
            params={"lang": "es", "fields": fields},
        )["data"]
        return _player_from_json(data)

    def get_all_players(self) -> dict[int, Player]:
        """Catálogo completo de LaLiga enriquecido (precio, puntos, temporada pasada
        y dificultad del próximo partido).

        Usa `/api/v2/competitions/la-liga/data` en biwenger.as.com (NO cf.biwenger,
        que da 403 tras Cloudflare). Trae `players` (con teamID, pointsLastSeason,
        pointsHome/Away, fitness) y `teams` (con nextGames y la dificultad que
        calcula Biwenger). Cruza ambos para poner a cada jugador la dificultad de
        su próximo partido.
        """
        data = self._competition_data()

        difficulty_by_team = _difficulty_by_team(data.get("teams", {}), _active_difficulty(data))
        raw_players = data.get("players") or {}

        # Titularidad: nº de partidos jugados esta temporada respecto al máximo de
        # la liga (un titular fijo). Al inicio (todos a 0) queda neutral.
        max_games = 0
        for pd in raw_players.values():
            games = int(pd.get("playedHome", 0) or 0) + int(pd.get("playedAway", 0) or 0)
            max_games = max(max_games, games)

        result: dict[int, Player] = {}
        for pid, pdata in raw_players.items():
            try:
                player = _player_from_json(pdata)
            except (KeyError, ValueError):
                continue
            player.points_last_season = int(pdata.get("pointsLastSeason", 0) or 0)
            if player.team_id in difficulty_by_team:
                player.fixture_difficulty = difficulty_by_team[player.team_id]
            games = int(pdata.get("playedHome", 0) or 0) + int(pdata.get("playedAway", 0) or 0)
            player.starter_rate = (games / max_games) if max_games > 0 else 1.0
            result[int(pid)] = player
        return result

    def get_team_fixtures(self, weeks: int = 5) -> dict[int, list[UpcomingFixture]]:
        """Calendario multi-jornada: para cada equipo, sus próximos `weeks` partidos
        con la dificultad que Biwenger asigna a ESE equipo.

        No pide nada nuevo a la API: reutiliza `nextGames` del mismo `data` de la
        competición que ya alimenta el catálogo (dato interno de Biwenger, sin
        webs externas). Es la base del planificador de calendario.
        """
        data = self._competition_data()
        return _team_fixtures(data.get("teams", {}), weeks, _active_difficulty(data))

    def _competition_data(self) -> dict:
        """Datos de LaLiga (jugadores, equipos, temporada y jornada activa), con un minuto de caché."""
        now = time.monotonic()
        if self._competition_cache and now - self._competition_cache[0] < COMPETITION_TTL:
            return self._competition_cache[1]
        data = self._request(
            "GET", f"{API_BASE}/competitions/{COMPETITION}/data", params={"lang": "es", "score": 5}
        )["data"]
        self._competition_cache = (now, data)
        return data

    # ------------------------------------------------------------------ #
    # Jornadas
    # ------------------------------------------------------------------ #
    # OJO: rounds/league NO sirve para saber qué jornada toca: entre jornadas apunta a la ya
    # terminada y a veces a una "Jornada N (aplazada)". La fiable es activeEvents de la competición.
    def get_active_round(self) -> dict | None:
        """La jornada de LaLiga que se está jugando o la siguiente: {id, name, status, start, games}."""
        events = self._competition_data().get("activeEvents") or []
        return next((e for e in events if e.get("type") == "round"), None)

    def get_active_round_id(self) -> int | None:
        active = self.get_active_round()
        return int(active["id"]) if active else self._league_round_id()

    def get_recent_round_id(self, now_epoch: int | None = None) -> int | None:
        """La jornada cuyos puntos tiene sentido mirar: la activa si ya ha empezado; si no, la
        última terminada (sin contar las aplazadas). Para el resumen y el aprendizaje del lunes."""
        now_epoch = now_epoch or int(time.time())
        active = self.get_active_round()
        if active and (active.get("start") or 0) and active["start"] <= now_epoch:
            return int(active["id"])
        active_id = int(active["id"]) if active else None
        rounds = (self._competition_data().get("season") or {}).get("rounds") or []
        done = [int(r["id"]) for r in rounds
                if r.get("status") == "finished" and "aplazad" not in (r.get("name") or "").lower()
                and (active_id is None or int(r["id"]) < active_id)]
        return max(done) if done else self._league_round_id()

    def get_current_round_id(self) -> int | None:
        """Compatibilidad: la jornada activa (la que se juega o viene)."""
        return self.get_active_round_id()

    def get_round_number(self, round_id: int | None) -> int:
        """El número de jornada ("Jornada 11" → 11) de un id interno de Biwenger; 0 si no se sabe.
        Las reglas de la liga hablan de números de jornada, no de ids (4909…)."""
        if not round_id:
            return 0
        active = self.get_active_round() or {}
        rounds = list((self._competition_data().get("season") or {}).get("rounds") or []) + [active]
        name = next((r.get("name") or "" for r in rounds if str(r.get("id")) == str(round_id)), "")
        match = re.search(r"(\d+)", name)
        return int(match.group(1)) if match else 0

    def _league_round_id(self) -> int | None:
        data = self._request("GET", f"{API_BASE}/rounds/league")["data"]
        return (data.get("round") or {}).get("id")

    def get_offers(self) -> list[dict]:
        """Ofertas recibidas por tus jugadores (otros managers quieren comprarte)."""
        data = self._request("GET", f"{API_BASE}/user", params={"fields": "offers"})["data"]
        return data.get("offers", []) or []

    def get_round_fixtures(self) -> list[Fixture]:
        """Partidos de la jornada actual con la dificultad de cada equipo.

        Combina rounds/league (id de la jornada) + rounds/la-liga/{id} (games con
        la dificultad que calcula Biwenger). Base del pronóstico de la quiniela.
        """
        data = self.get_active_round()
        if data is None:
            round_id = self._league_round_id()
            if not round_id:
                return []
            data = self._request(
                "GET", f"{API_BASE}/rounds/{COMPETITION}/{round_id}", params={"lang": "es", "score": 5}
            )["data"]

        def _diff(side: dict):
            d = (side or {}).get("difficulty") or {}
            return d.get("rating")

        def _components(side: dict) -> dict[str, float]:
            d = (side or {}).get("difficulty") or {}
            out: dict[str, float] = {}
            for key in ("standings", "homeAway", "form", "goalDiff"):
                val = d.get(key)
                if isinstance(val, list) and val:  # formato [valor, peso]
                    out[key] = float(val[0])
            return out

        fixtures: list[Fixture] = []
        for g in data.get("games", []) or []:
            home = g.get("home") or {}
            away = g.get("away") or {}
            fixtures.append(
                Fixture(
                    home=home.get("name", "?"),
                    away=away.get("name", "?"),
                    home_difficulty=_diff(home),
                    away_difficulty=_diff(away),
                    status=g.get("status", ""),
                    home_components=_components(home),
                    away_components=_components(away),
                    date=int(g.get("date", 0) or 0),
                )
            )
        return fixtures

    def get_my_live_events(self, my_player_ids: list[int]) -> list[LivePlayerEvent]:
        """Eventos (goles, asistencias, tarjetas...) de TUS jugadores en la jornada activa.

        Salen de rounds/la-liga/{id}: cada partido trae en home/away.reports a sus
        jugadores con sus eventos, y Biwenger los va rellenando mientras se juega. Una
        sola petición para toda la jornada. (El detalle de cada jugador no sirve: no
        incluye la jornada en curso hasta que termina.)
        """
        round_id = self.get_active_round_id()
        if not round_id:
            return []
        data = self._request(
            "GET", f"{API_BASE}/rounds/{COMPETITION}/{round_id}", params={"lang": "es", "score": 5}
        )["data"]
        mine = {int(pid) for pid in my_player_ids}
        events: list[LivePlayerEvent] = []
        for game in data.get("games", []) or []:
            for side in ("home", "away"):
                for report in (game.get(side) or {}).get("reports", []) or []:
                    player = (report.get("player") or {}) if isinstance(report, dict) else {}
                    if player.get("id") is None or int(player["id"]) not in mine:
                        continue
                    for ev in report.get("events", []) or []:
                        events.append(
                            LivePlayerEvent(
                                player_id=int(player["id"]), player_name=player.get("name", "?"),
                                event_type=int(ev.get("type", 0) or 0),
                                minute=int(ev.get("metadata", 0) or 0),
                                round_id=int(round_id),
                            )
                        )
        return events

    def has_live_games(self, now_epoch: int) -> bool:
        """¿Hay algún partido de la jornada en curso ahora mismo? (ventana ~2.5h)."""
        WINDOW = 2.5 * 3600
        for fx in self.get_round_fixtures():
            if fx.date and fx.date <= now_epoch <= fx.date + WINDOW:
                return True
        return False

    def get_round_player_points(self, round_id: int, player_ids: list[int]) -> dict[int, dict]:
        """Puntos (Biwenger) que hicieron unos jugadores en una jornada concreta."""
        out: dict[int, dict] = {}
        for pid in player_ids:
            try:
                data = self._request(
                    "GET", f"{API_BASE}/players/{COMPETITION}/{pid}",
                    params={"lang": "es", "fields": "id,name,reports(match(round),points)"},
                )["data"]
            except Exception as exc:  # noqa: BLE001
                logger.warning("Sin puntos de jornada para %s: %s", pid, exc)
                continue
            pts = None
            for report in data.get("reports", []) or []:
                if _report_round_id(report) == int(round_id):
                    p = report.get("points")
                    pts = p.get("1") if isinstance(p, dict) else p
                    break
            out[int(pid)] = {"name": data.get("name", "?"), "points": pts}
        return out

    def get_round_results(self, round_id: int) -> list[dict]:
        """Resultados reales de los partidos de una jornada ya jugada."""
        data = self._request(
            "GET", f"{API_BASE}/rounds/{COMPETITION}/{round_id}", params={"lang": "es", "score": 5}
        )["data"]
        results = []
        for g in data.get("games", []) or []:
            home, away = g.get("home") or {}, g.get("away") or {}
            hs, as_ = home.get("score"), away.get("score")
            if hs is None or as_ is None:
                continue
            pick = "1" if hs > as_ else ("2" if as_ > hs else "X")
            results.append({"home": home.get("name", "?"), "away": away.get("name", "?"),
                            "home_score": hs, "away_score": as_, "pick": pick})
        return results

    def get_standings(self) -> list[dict]:
        """Clasificación de la liga, por posición: {id, name, points, position, team_value,
        team_value_inc, me}. `me` marca tu equipo."""
        data = self._request(
            "GET", f"{API_BASE}/league", params={"include": "all", "fields": "*,standings"}
        )["data"]
        rows = []
        for s in data.get("standings", []) or []:
            rows.append({
                "id": s.get("id"), "name": s.get("name", "?"),
                "points": int(s.get("points") or 0), "position": int(s.get("position") or 0),
                "team_value": int(s.get("teamValue") or 0), "team_value_inc": int(s.get("teamValueInc") or 0),
                "me": str(s.get("id")) == str(self._team_id),
            })
        return sorted(rows, key=lambda r: r["position"] or 999)

    def get_league_managers(self) -> list[dict]:
        """Managers de la liga (id, nombre), excluyéndote a ti."""
        data = self._request(
            "GET", f"{API_BASE}/league", params={"include": "all", "fields": "*,standings"}
        )["data"]
        managers = []
        for s in data.get("standings", []) or []:
            if str(s.get("id")) != str(self._team_id):
                managers.append({"id": s["id"], "name": s.get("name", "?")})
        return managers

    def get_manager_clauses(self, user_id: int) -> dict[int, dict]:
        """Plantilla de un rival: player_id -> {clause, buy_price}.

        Solo lectura: sirve para RECOMENDAR cláusulas rentables. El agente
        nunca paga una cláusula por su cuenta (requiere tu confirmación).
        """
        data = self._request(
            "GET", f"{API_BASE}/user/{user_id}", params={"fields": "*,players(id,owner)"}
        )["data"]
        result: dict[int, dict] = {}
        for p in data.get("players", []) or []:
            owner = p.get("owner") or {}
            result[int(p["id"])] = {"clause": owner.get("clause"), "buy_price": owner.get("price")}
        return result

    def get_manager_lineup(self, user_id: int) -> dict | None:
        """Alineación (once + capitán) de un rival, en la medida en que Biwenger la
        exponga (normalmente cuando la jornada ha empezado o terminado).

        Best-effort: mismo patrón que la lectura de tu propio equipo, pero sobre
        `/user/{id}`. Devuelve None si Biwenger no la expone (entonces los chequeos
        que dependen de la alineación simplemente se omiten sin romper nada).
        """
        try:
            data = self._request(
                "GET", f"{API_BASE}/user/{user_id}",
                params={"fields": "*,lineup(type,captain,playersID)"},
            )["data"]
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sin alineación del rival %s: %s", user_id, exc)
            return None
        lu = data.get("lineup") or {}
        ids = list(lu.get("playersID") or [])
        if not ids:
            return None
        return {"player_ids": [int(i) for i in ids],
                "captain_id": lu.get("captain"),
                "formation": lu.get("type", "")}

    def get_round_manager_scores(self, round_id: int) -> dict[str, float]:
        """Puntuación (orientativa) de cada manager en una jornada, reconstruida a
        partir de su alineación y los puntos de sus jugadores (capitán x2).

        Best-effort: depende de poder leer las alineaciones de los rivales, que
        Biwenger solo expone cuando la jornada ha empezado/terminado. Devuelve {}
        si no hay datos suficientes. Es ORIENTATIVO (no incluye bonus como el
        ariete): sirve para avisar de la zona de castigo, no como verdad oficial.
        """
        # Recoge (nombre, lineup) de todos los managers: tú + rivales.
        rosters: list[tuple[str, dict]] = []
        try:
            me = self.get_my_team()
            if me.lineup and me.lineup.player_ids:
                rosters.append((me.name, {"player_ids": [int(i) for i in me.lineup.player_ids],
                                          "captain_id": me.lineup.captain_id}))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sin tu alineación para la zona de castigo: %s", exc)
        for m in self.get_league_managers():
            lu = self.get_manager_lineup(m["id"])
            if lu:
                rosters.append((m["name"], lu))

        if len(rosters) < 2:
            return {}

        all_ids = {pid for _, lu in rosters for pid in lu["player_ids"]}
        points = self.get_round_player_points(round_id, list(all_ids))
        if not any((points.get(pid) or {}).get("points") for pid in all_ids):
            return {}  # la jornada aún no tiene puntos (no se ha jugado)

        scores: dict[str, float] = {}
        for name, lu in rosters:
            total = 0.0
            cap = lu.get("captain_id")
            for pid in lu["player_ids"]:
                pts = (points.get(int(pid)) or {}).get("points") or 0
                total += pts * (2 if cap and int(pid) == int(cap) else 1)
            scores[name] = total
        return scores

    # ------------------------------------------------------------------ #
    # Escritura de estado (acciones) — respetan DRY_RUN
    # ------------------------------------------------------------------ #
    def place_bid(self, player_id: int, amount: int, seller_id: int | None = None) -> dict | None:
        """Puja por un jugador del mercado (POST /api/v2/offers).

        Formato confirmado leyendo el propio código de la app de Biwenger:
        type='purchase', requestedPlayers=[id], amount, y user=vendedor (o null
        para el mercado libre general). Las pujas del mercado son CANCELABLES
        antes del cierre, así que una puja de más se puede retirar.
        """
        payload = {
            "type": "purchase",
            "amount": int(amount),
            "requestedPlayers": [int(player_id)],
            "user": int(seller_id) if seller_id else None,
        }
        if settings.dry_run:
            logger.info("[DRY RUN] place_bid %s", payload)
            return None
        return self._request("POST", f"{API_BASE}/offers", json=payload)

    def set_lineup(self, player_ids: list[int], formation: str, captain_id: int | None = None) -> dict | None:
        payload = {
            "type": formation,
            "playersID": [int(p) for p in player_ids],
            "captain": captain_id,
        }
        if settings.dry_run:
            logger.info("[DRY RUN] set_lineup %s", payload)
            return None
        return self._request("POST", f"{API_BASE}/user", json={"lineup": payload})

    def accept_offer(self, offer_id: int) -> dict | None:
        if settings.dry_run:
            logger.info("[DRY RUN] accept_offer(%s)", offer_id)
            return None
        return self._request("POST", f"{API_BASE}/offers/{offer_id}", json={"status": "accepted"})

    def pay_clause(self, player_id: int, amount: int, owner_id: int | None = None) -> dict | None:
        """Paga la cláusula de un jugador de un rival (compra instantánea).

        Es una oferta de type='clause' (POST /api/v2/offers), según el código de
        la app. A diferencia de una puja normal, la cláusula es INMEDIATA e
        irreversible, así que el flujo pide confirmación explícita.
        """
        payload = {
            "type": "clause",
            "amount": int(amount),
            "requestedPlayers": [int(player_id)],
            "user": int(owner_id) if owner_id else None,
        }
        if settings.dry_run:
            logger.info("[DRY RUN] pay_clause %s", payload)
            return None
        return self._request("POST", f"{API_BASE}/offers", json=payload)

    def list_for_sale(self, player_id: int, price: int) -> dict | None:
        """Pone un jugador TUYO en venta en el mercado (POST /api/v2/market).

        `price` es el precio de venta que fijas. Poner en venta es reversible
        (puedes quitarlo con remove_from_sale antes del cierre).
        """
        payload = {"player": int(player_id), "price": int(price)}
        if settings.dry_run:
            logger.info("[DRY RUN] list_for_sale %s", payload)
            return None
        return self._request("POST", f"{API_BASE}/market", json=payload)

    def remove_from_sale(self, player_id: int) -> dict | None:
        """Quita a un jugador tuyo del mercado (DELETE /api/v2/market/{id})."""
        if settings.dry_run:
            logger.info("[DRY RUN] remove_from_sale(%s)", player_id)
            return None
        return self._request("DELETE", f"{API_BASE}/market/{int(player_id)}")

    def raise_clause(self, player_id: int, new_clause: int) -> dict | None:
        """Sube la cláusula de un jugador TUYO para blindarlo (cuesta dinero).

        Endpoint NO validado en vivo (según forma conocida: PUT sobre el jugador
        propio). Se ejecuta solo si DRY_RUN=false y siempre tras confirmación.
        """
        payload = {"player": int(player_id), "clause": int(new_clause)}
        if settings.dry_run:
            logger.info("[DRY RUN] raise_clause %s", payload)
            return None
        return self._request("PUT", f"{API_BASE}/user/players/{int(player_id)}", json=payload)
