"""Cliente de Biwenger: tu equipo, el mercado y la liga, y las acciones que puede hacer el agente.

Está repartido para que un cambio en la API de Biwenger se arregle en un solo sitio:
  core/session.py      login, cabeceras, versión de la app y reintentos
  core/competition.py  la competición y las jornadas (solo lectura)
  core/parsers.py      del JSON a los modelos
  core/client.py       tu equipo, el mercado, los rivales y las escrituras

Las escrituras mandan lo mismo que la app web (v632, diciembre de 2026), leído de su propio código.
La única que se ha visto funcionar en una liga real, con la versión 1.0, es la puja en el mercado libre.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import UTC, date, datetime

from config.settings import settings
from core.competition import COMPETITION, CompetitionApi, _standings
from core.models import Lineup, MarketListing, Player, RivalSquad, TeamState
from core.parsers import _player_from_json, parse_lineup, ref_id
from core.redact import describe_error
from core.session import (
    API_BASE,
    PUBLIC_BASE,
    BiwengerAuthError,
    BiwengerRateLimited,
    BiwengerTokenExpired,
    BiwengerVersionError,
    detect_app_version,
    rate_limited,
)

logger = logging.getLogger(__name__)

__all__ = [
    "API_BASE",
    "COMPETITION",
    "PUBLIC_BASE",
    "BiwengerAuthError",
    "BiwengerClient",
    "BiwengerRateLimited",
    "BiwengerTokenExpired",
    "BiwengerVersionError",
    "CreditsRequired",
    "detect_app_version",
]

# Tope de cláusula de Biwenger.
MAX_CLAUSE = 150_000_000
# Leer la liga entera cuesta una petición por rival, y Biwenger las cuenta (core/session.py). Para informar
# valen las plantillas de hace unos minutos, y para seguir un partido, la tuya de hace un rato. Antes de
# gastar dinero se vuelve a leer siempre.
STANDINGS_TTL = 60
SQUADS_TTL = 10 * 60
PLAYERS_TTL = 3_600


class CreditsRequired(RuntimeError):
    """La acción gastaría créditos de Biwenger (dinero real): el agente no la hace nunca."""


class BiwengerClient(CompetitionApi):
    def __init__(self, app_version: str | None = None, league_id: str | None = None,
                 team_id: str | None = None) -> None:
        super().__init__(app_version, league_id, team_id)
        # {jugador: ((día, precio de hoy), histórico)}
        self._price_history_cache: dict[int, tuple[tuple[date, int], list[tuple[int, int]]]] = {}
        self._standings_cache: tuple[float, list[dict]] | None = None     # (caduca, clasificación)
        self._squads_cache: tuple[float, list[RivalSquad]] | None = None  # (caduca, plantillas)
        # {jornada, o 0 para tu plantilla de ahora: (caduca, jugadores)}
        self._players_cache: dict[int, tuple[float, list[int]]] = {}

    # ------------------------------------------------------------------ #
    # Tu equipo
    # ------------------------------------------------------------------ #
    def get_my_team(self) -> TeamState:
        fields = ("*,lineup(type,captain,striker,coach,playersID,reservesID),"
                  "players(id,owner),balance")
        data = self._request("GET", f"{API_BASE}/user", params={"fields": fields})["data"]
        owned = {p["id"]: p.get("owner") or {} for p in data.get("players") or []}
        self._players_cache[0] = (time.monotonic() + PLAYERS_TTL, list(owned))
        return TeamState(
            team_id=int(self._team_id),
            name=data.get("name", ""),
            balance=int(data.get("balance") or 0),
            player_ids=list(owned.keys()),
            lineup=parse_lineup(data.get("lineup")),
            owned=owned,
        )

    def get_my_player_ids(self) -> list[int]:
        """Los ids de tu plantilla, de la última vez que se leyó (lo hace la sincronización cada media hora)."""
        return self._recent_players(0, lambda: self.get_my_team().player_ids)

    def get_active_player_ids(self) -> list[int]:
        """Los jugadores que pueden darte puntos en la jornada activa: tu plantilla o, si es la parte
        aplazada de otra, el once con el que la empezaste, aunque ya no los tengas."""
        active = ref_id(self.get_active_round())
        info = self.get_round_info(active)
        if info is None or info.id == active:
            return self.get_my_player_ids()
        first_part = info.id
        return self._recent_players(first_part, lambda: self._lineup_player_ids(first_part))

    def _lineup_player_ids(self, round_id: int) -> list[int]:
        """Los que tenías alineados en una jornada."""
        mine = next((r for r in _standings(self._league_round(round_id)) if str(ref_id(r)) == str(self._team_id)), {})
        lineup = parse_lineup(mine.get("lineup"))
        return lineup.player_ids if lineup else []

    def _recent_players(self, key: int, read: Callable[[], list[int]]) -> list[int]:
        """Lo que devuelva `read`, y se reusa una hora. Si Biwenger no admite más peticiones, vale lo
        último que se sepa."""
        expires, known = self._players_cache.get(key, (0.0, None))
        if known is not None and time.monotonic() < expires:
            return known
        try:
            found = read()
        except BiwengerRateLimited:
            if known is None:
                raise
            return known
        self._players_cache[key] = (time.monotonic() + PLAYERS_TTL, found)
        return found

    def get_balance(self) -> int:
        data = self._request("GET", f"{API_BASE}/user", params={"fields": "balance"})["data"]
        return int(data.get("balance") or 0)

    def get_offers(self) -> list[dict]:
        """Ofertas recibidas por tus jugadores (otros managers quieren comprarte)."""
        data = self._request("GET", f"{API_BASE}/user", params={"fields": "offers"})["data"]
        return data.get("offers", []) or []

    # ------------------------------------------------------------------ #
    # Jugadores y mercado
    # ------------------------------------------------------------------ #
    def get_market(self) -> list[MarketListing]:
        """Devuelve TODOS los jugadores a la venta (libres y de compañeros).

        Usa `free_market_only()` si solo quieres los del mercado libre (regla del usuario: no
        fichar a los que venden compañeros).
        """
        data = self._request("GET", f"{API_BASE}/market")["data"]
        listings: list[MarketListing] = []
        for sale in data.get("sales") or []:
            try:
                user = sale.get("user") or {}
                listings.append(MarketListing(
                    player_id=int(sale["player"]["id"]),
                    price=int(sale["price"]),
                    until=datetime.fromtimestamp(sale["until"], tz=UTC),
                    seller_id=user.get("id"),
                    seller_name=user.get("name"),
                ))
            except (KeyError, TypeError, ValueError) as exc:  # un anuncio raro no tumba el mercado
                logger.warning("Anuncio del mercado que no entiendo (%s); lo salto.", type(exc).__name__)
        return listings

    def get_player(self, player_id: int, fresh: bool = False) -> Player:
        """Detalle completo de un jugador (nombre, posición, precio, tendencia, puntos). Con `fresh`, el de
        este momento: la copia pública puede ir unos minutos por detrás."""
        data = self._request(
            "GET", f"{API_BASE if fresh else PUBLIC_BASE}/players/{COMPETITION}/{int(player_id)}",
            params={"lang": "es", "fields": "*,prices,reports(match(round),points)"},
        )["data"]
        return _player_from_json(data, self._rules_or_default().score_id)

    def get_price_history(self, player: Player) -> list[tuple[int, int]]:
        """Los precios de un jugador, día a día. Cambian una vez al día: se guardan mientras el de hoy
        siga igual, para no pedir la ficha de cada uno cada vez que se mira el mercado."""
        today = (date.today(), player.price)
        cached = self._price_history_cache.get(player.id)
        if cached is None or cached[0] != today:
            cached = (today, self.get_player(player.id).price_history)
            self._price_history_cache[player.id] = cached
        return cached[1]

    def get_all_players(self) -> dict[int, Player]:
        """Catálogo de LaLiga: precio, puntos, estado, titularidad y dificultad del próximo partido.

        Sale de `competitions/la-liga/data`. Cruza jugadores y equipos para poner a cada uno su próximo
        partido.
        """
        from lineup.predictor import attach_priors  # import local para evitar ciclos

        data = self._competition_data()
        fixtures = self.get_next_fixtures()
        result: dict[int, Player] = {}
        for pid, pdata in (data.get("players") or {}).items():
            try:
                player = _player_from_json(pdata)
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            fixture = fixtures.get(player.team_id or 0)
            player.fixture_difficulty = fixture.difficulty if fixture else None
            result[int(pid)] = player
        attach_priors(list(result.values()))
        return result

    # ------------------------------------------------------------------ #
    # La liga y los rivales
    # ------------------------------------------------------------------ #
    def _league_standings(self) -> list[dict]:
        now = time.monotonic()
        if self._standings_cache and now < self._standings_cache[0]:
            return self._standings_cache[1]
        data = self._request(
            "GET", f"{API_BASE}/league", params={"include": "all", "fields": "*,standings"}
        )["data"]
        rows = data.get("standings") or []
        self._standings_cache = (now + STANDINGS_TTL, rows)
        return rows

    def get_standings(self) -> list[dict]:
        """Clasificación de la liga, por posición: {id, name, points, position, team_value,
        team_value_inc, me}. `me` marca tu equipo."""
        rows = [{
            "id": s.get("id"), "name": s.get("name", "?"),
            "points": int(s.get("points") or 0), "position": int(s.get("position") or 0),
            "team_value": int(s.get("teamValue") or 0), "team_value_inc": int(s.get("teamValueInc") or 0),
            "me": str(s.get("id")) == str(self._team_id),
        } for s in self._league_standings()]
        return sorted(rows, key=lambda r: r["position"] or 999)

    def get_league_managers(self) -> list[dict]:
        """Managers de la liga (id, nombre), excluyéndote a ti."""
        return [{"id": s["id"], "name": s.get("name", "?")} for s in self._league_standings()
                if str(s.get("id")) != str(self._team_id)]

    def get_manager_clauses(self, user_id: int) -> dict[int, dict]:
        """Plantilla de un rival: player_id -> {clause, buy_price, locked_until}.

        Solo lectura: sirve para RECOMENDAR cláusulas rentables. El agente nunca paga una por su
        cuenta (requiere tu confirmación). `locked_until` es hasta cuándo (epoch) no se puede pagar;
        0 si no hay bloqueo.
        """
        data = self._request(
            "GET", f"{API_BASE}/user/{int(user_id)}", params={"fields": "*,players(id,owner)"}
        )["data"]
        disabled = int(data.get("clauseExecutionDisabledUntil") or 0)
        result: dict[int, dict] = {}
        for p in data.get("players") or []:
            owner = p.get("owner") or {}
            result[int(p["id"])] = {
                "clause": owner.get("clause"), "buy_price": owner.get("price"),
                "locked_until": max(int(owner.get("clauseLockedUntil") or 0), disabled),
            }
        return result

    def get_rival_squads(self) -> list[RivalSquad]:
        """Las plantillas de todos tus rivales, para informar: se guardan diez minutos. La que no se pueda
        leer va sin jugadores (None). Para pagar una cláusula, get_manager_clauses, que lee la de ahora."""
        now = time.monotonic()
        if self._squads_cache and now < self._squads_cache[0]:
            return self._squads_cache[1]
        squads = []
        for manager in self.get_league_managers():
            try:
                players = self.get_manager_clauses(manager["id"])
            except Exception as exc:
                if rate_limited(exc):
                    raise
                logger.warning("No pude leer la plantilla de un rival: %s", describe_error(exc))
                players = None
            squads.append(RivalSquad(id=manager["id"], name=manager["name"], players=players))
        self._squads_cache = (now + SQUADS_TTL, squads)
        return squads

    def get_manager_lineup(self, user_id: int) -> dict | None:
        """El once de un rival en la última jornada empezada, o None si no se ve: Biwenger lo enseña
        al empezar la jornada (o cuando diga tu liga)."""
        try:
            rows = _standings(self._league_round(None))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sin las alineaciones de la jornada: %s", type(exc).__name__)
            return None
        row = next((r for r in rows if ref_id(r) == int(user_id)), {})
        lineup = parse_lineup(row.get("lineup"))
        if lineup is None:
            return None
        return {"player_ids": lineup.player_ids, "captain_id": lineup.captain_id,
                "formation": lineup.formation}

    def get_round_manager_scores(self, round_id: int) -> dict[str, float]:
        """Los puntos oficiales de cada mánager en una jornada; {} si aún no los hay."""
        return {row.name: float(row.points) for row in self.get_round_table(round_id)}

    # ------------------------------------------------------------------ #
    # Escrituras: respetan DRY_RUN y no se repiten nunca (ver core/session.py)
    # ------------------------------------------------------------------ #
    def _write(self, action: str, method: str, path: str, params: dict | None = None,
               payload: dict | None = None) -> dict | None:
        if settings.dry_run:
            logger.info("[DRY RUN] %s %s", action, payload if payload is not None else params or path)
            return None
        kwargs = {key: value for key, value in (("params", params), ("json", payload)) if value is not None}
        self._squads_cache = None  # que lo que se acaba de cambiar no salga como estaba
        return self._request(method, f"{API_BASE}{path}", **kwargs)

    def place_bid(self, player_id: int, amount: int, seller_id: int | None = None) -> dict | None:
        """Puja por un jugador del mercado. `seller_id` es quien lo vende (None: mercado libre). Se
        puede retirar desde Biwenger antes del cierre."""
        return self._write("place_bid", "POST", "/offers", payload={
            "to": int(seller_id) if seller_id else None, "type": "purchase",
            "amount": int(amount), "requestedPlayers": [int(player_id)],
        })

    def pay_clause(self, player_id: int, amount: int, owner_id: int | None = None) -> dict | None:
        """Paga la cláusula de un jugador de un rival. Es INMEDIATO e irreversible: solo se llama
        después de tu confirmación."""
        return self._write("pay_clause", "POST", "/offers", payload={
            "to": int(owner_id) if owner_id else None, "type": "clause",
            "amount": int(amount), "requestedPlayers": [int(player_id)],
        })

    def accept_offer(self, offer_id: int) -> dict | None:
        """Acepta una oferta recibida (vende al jugador)."""
        return self._write("accept_offer", "PUT", f"/offers/{int(offer_id)}", payload={"status": "accepted"})

    def list_for_sale(self, player_id: int, price: int) -> dict | None:
        """Pone un jugador TUYO en venta. Es reversible (remove_from_sale) hasta que se venda."""
        return self._write("list_for_sale", "POST", "/market",
                           payload={"type": "sell", "player": int(player_id), "price": int(price)})

    def remove_from_sale(self, player_id: int) -> dict | None:
        """Quita a un jugador tuyo del mercado."""
        return self._write("remove_from_sale", "DELETE", "/market", params={"player": int(player_id)})

    def clause_raise_cost(self, player_id: int, new_clause: int, team: TeamState | None = None) -> int:
        """Lo que cuesta dejar la cláusula de un jugador tuyo en `new_clause`, según tu liga.
        ValueError si no se puede (no es tuyo, la liga no lo permite o ya está ahí)."""
        owner = ((team or self.get_my_team()).owned or {}).get(int(player_id))
        if owner is None:
            raise ValueError("ese jugador no está en tu plantilla")
        raise_by = int(new_clause) - int(owner.get("clause") or 0)
        if raise_by <= 0:
            raise ValueError("la cláusula ya está en esa cantidad o por encima")
        if new_clause > MAX_CLAUSE:
            raise ValueError("Biwenger no admite cláusulas de más de 150 M€")
        cost = self.get_league_rules().clause_cost(raise_by)
        if cost is None:
            raise ValueError("tu liga no permite subir cláusulas pagando")
        return cost

    def raise_clause(self, player_id: int, new_clause: int, max_cost: int | None = None) -> dict | None:
        """Sube la cláusula de un jugador TUYO para blindarlo. Gasta saldo.

        Biwenger no recibe la cláusula nueva, sino el total invertido en ese jugador: lo que ya
        pusiste más lo que cuesta esta subida. Se lee en el momento y, si cuesta más de `max_cost`
        (lo que se te enseñó), no se hace nada.
        """
        team = self.get_my_team()
        cost = self.clause_raise_cost(player_id, new_clause, team)
        if max_cost is not None and cost > max_cost:
            raise ValueError("subirla cuesta ahora más de lo previsto")
        invested = int((team.owned[int(player_id)] or {}).get("invested") or 0)
        return self._write("raise_clause", "PUT", f"/owners/player/{int(player_id)}/clause",
                           payload={"amount": invested + cost})

    def set_lineup(self, lineup: Lineup, slots: list[int | None] | None = None,
                   uses_extras: bool = False) -> dict | None:
        """Pone tu alineación. `slots` son los once puestos en orden (portero, defensas, medios y
        delanteros según la formación), con None en los huecos; por defecto, `lineup.player_ids`.

        En una liga gratuita, cambiar de capitán o de ariete, usar una formación extra o a alguien
        fuera de su posición (`uses_extras`) cuesta créditos, que son dinero real. Aquí se corta
        siempre, venga de donde venga la petición.
        """
        slots = slots if slots is not None else list(lineup.player_ids)
        if not self.get_league_rules().extras_included:
            current = self.get_my_team().lineup or Lineup("", [])
            if uses_extras or lineup.captain_id not in (None, current.captain_id) \
                    or lineup.striker_id not in (None, current.striker_id):
                raise CreditsRequired("esa alineación gastaría créditos de Biwenger")
        payload: dict = {
            "type": lineup.formation,
            "playersID": [int(p) if p else None for p in slots],
            "reservesID": list(lineup.reserve_ids),
        }
        for key, value in (("captain", lineup.captain_id), ("striker", lineup.striker_id)):
            if value and value in slots:
                payload[key] = int(value)
        if lineup.coach_id:
            payload["coach"] = int(lineup.coach_id)
        return self._write("set_lineup", "PUT", "/user", params={"fields": "*,lineup(date)"},
                           payload={"lineup": payload})
