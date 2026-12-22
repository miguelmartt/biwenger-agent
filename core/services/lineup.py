"""El once y el capitán: la sugerencia y la alineación automática de /auto."""
from __future__ import annotations

import logging

from core.client import BiwengerClient
from core.models import Player
from core.services.rivals import _safe_ownership_counts
from core.services.squad import _enrich, enriched_squad
from lineup.optimizer import best_lineup
from lineup.predictor import predict

logger = logging.getLogger(__name__)

# Cuánto pesa ser diferencial al elegir capitán. Es un desempate estratégico
# (capitanear a alguien que casi nadie tiene te hace ganar puestos si peta), NO
# domina sobre los puntos esperados: no capitaneamos a un malo por diferencial.
DIFF_CAPTAIN_WEIGHT = 0.15


def best_captain(starters: list[Player], ep_map: dict[int, float],
                 own_counts: dict[int, int] | None = None, n_managers: int = 0):
    """Elige capitán combinando puntos esperados y un pequeño bonus por diferencial
    (si casi nadie más lo tiene, capitanearlo renta más para subir en la liga).

    Sin datos de propiedad, es simplemente el de más puntos esperados."""
    if not starters:
        return None

    def score(p: Player) -> float:
        ep = ep_map.get(p.id, 0.0)
        if own_counts and n_managers > 0:
            frac_owned = own_counts.get(int(p.id), 0) / n_managers
            return ep * (1.0 + DIFF_CAPTAIN_WEIGHT * (1.0 - frac_owned))
        return ep

    return max(starters, key=score)


def lineup_message(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str:
    catalog = catalog if catalog is not None else client.get_all_players()
    players = enriched_squad(client, catalog)
    result = best_lineup(players)
    names = ", ".join(p.name for p in result.starters)

    # Capitán inteligente: puntos esperados + desempate por diferencial.
    ep_map = {p.id: predict(p) for p in result.starters}
    counts, n_mgr = _safe_ownership_counts(client)
    cap = best_captain(result.starters, ep_map, counts, n_mgr) or result.captain

    captain = ""
    if cap:
        extra = ""
        if counts and n_mgr > 0:
            owners = counts.get(int(cap.id), 0)
            if owners <= 1:
                extra = " (¡y casi nadie más lo tiene!)"
        captain = f"\n⭐ Capitán (dobla puntos): {cap.name}{extra}"
    return (
        f"⚽ Alineación sugerida ({result.formation}, "
        f"{result.total_expected_points} pts esperados):\n{names}{captain}"
    )


def auto_set_lineup(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str | None:
    """Si la auto-alineación está activada, pone tu once óptimo (una vez por jornada).
    Riesgo cero: la alineación es reversible. Devuelve el aviso o None."""
    from data.db import get_setting, set_setting

    if get_setting("auto_lineup") != "on":
        return None
    round_id = client.get_current_round_id()
    if str(round_id) == (get_setting("lineup_set_round") or ""):
        return None  # ya la pusimos esta jornada

    catalog = catalog if catalog is not None else client.get_all_players()
    players = _enrich(client, client.get_my_team().player_ids, catalog, owned=True)
    result = best_lineup(players)

    # Capitán inteligente (puntos + diferencial), con fallback al de más puntos.
    ep_map = {p.id: predict(p) for p in result.starters}
    counts, n_mgr = _safe_ownership_counts(client)
    captain = best_captain(result.starters, ep_map, counts, n_mgr) or result.captain

    client.set_lineup(
        [p.id for p in result.starters], result.formation,
        captain.id if captain else None,
    )
    set_setting("lineup_set_round", str(round_id))
    cap = f", capitán {captain.name}" if captain else ""
    return (f"⚽ He puesto tu alineación óptima ({result.formation}{cap}). "
            f"Cámbiala tú si quieres antes del cierre.")
