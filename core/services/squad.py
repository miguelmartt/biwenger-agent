"""Tu plantilla y el mercado libre: de ids a jugadores con sus datos."""
from __future__ import annotations

import logging

from bidding.targets import free_market_only
from core.client import BiwengerClient
from core.models import Player
from core.redact import describe_error
from core.session import rate_limited

logger = logging.getLogger(__name__)


def _fmt(n: int) -> str:
    """Formatea un número con puntos de millar (estilo español)."""
    return f"{int(n):,}".replace(",", ".")


def _enrich(client: BiwengerClient, player_ids, catalog: dict[int, Player], owned: bool = False) -> list[Player]:
    players: list[Player] = []
    for pid in player_ids:
        p = catalog.get(pid)
        if p is None:
            try:
                p = client.get_player(pid)
            except Exception as exc:  # noqa: BLE001
                logger.warning("No pude leer el jugador %s: %s", pid, exc)
                continue
        p.is_owned_by_me = owned
        players.append(p)
    return players


def enriched_squad(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> list[Player]:
    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    return _enrich(client, team.player_ids, catalog, owned=True)


def free_market_players(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> list[Player]:
    catalog = catalog if catalog is not None else client.get_all_players()
    # Regla: solo mercado libre, nunca jugadores que venden compañeros de liga.
    free_ids = [listing.player_id for listing in free_market_only(client.get_market())]
    return _enrich(client, free_ids, catalog)


def snapshot_players(client: BiwengerClient) -> list[Player]:
    """Jugadores a guardar en el histórico: tu plantilla + el mercado libre."""
    catalog = client.get_all_players()
    return enriched_squad(client, catalog) + free_market_players(client, catalog)


def _attach_price_history(client: BiwengerClient, players: list[Player]) -> None:
    """Rellena el histórico de precios de cada jugador (detalle individual).

    El catálogo (competition data) NO trae la curva de precios; hay que pedir el
    detalle de cada jugador. Se hace solo para el puñado de jugadores del informe
    de economía (tu plantilla + mercado libre), no para toda LaLiga.
    """
    for p in players:
        if p.price_history:
            continue
        try:
            p.price_history = client.get_price_history(p)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Sin histórico de precios para %s: %s", p.id, describe_error(exc))
            if rate_limited(exc):
                break


def squad_message(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str:
    catalog = catalog if catalog is not None else client.get_all_players()
    team = client.get_my_team()
    players = _enrich(client, team.player_ids, catalog, owned=True)

    lines = [f"👥 {team.name} — saldo: {_fmt(team.balance)} €"]
    by_pos: dict[str, list[Player]] = {}
    for p in players:
        by_pos.setdefault(p.position.label, []).append(p)
    for label in ("GK", "DF", "MF", "FW"):
        group = by_pos.get(label, [])
        if group:
            jugadores = ", ".join(f"{p.name} ({_fmt(p.price)}€)" for p in group)
            lines.append(f"\n{label}: {jugadores}")
    return "\n".join(lines)
