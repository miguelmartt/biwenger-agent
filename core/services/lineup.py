"""El once, el capitán y el ariete: la sugerencia y la alineación automática de /auto."""
from __future__ import annotations

import logging
from dataclasses import dataclass, replace

from config.settings import settings
from core.client import BiwengerClient
from core.models import NO_GAME, Lineup, Player
from core.rules import LeagueRules
from core.services.rivals import _safe_ownership_counts
from core.services.squad import _enrich
from lineup.optimizer import EXTRA_FORMATIONS, LineupResult, best_lineup
from lineup.predictor import predict_all

logger = logging.getLogger(__name__)

# Cuánto pesa ser diferencial al elegir capitán. Es un desempate estratégico
# (capitanear a alguien que casi nadie tiene te hace ganar puestos si peta), NO
# domina sobre los puntos esperados: no capitaneamos a un malo por diferencial.
DIFF_CAPTAIN_WEIGHT = 0.15


def _captain_score(player: Player, expected: float, own_counts: dict[int, int] | None,
                   n_managers: int) -> float:
    if not own_counts or n_managers <= 0:
        return expected
    owned = own_counts.get(int(player.id), 0) / n_managers
    return expected * (1.0 + DIFF_CAPTAIN_WEIGHT * (1.0 - owned))


def best_captain(starters: list[Player], ep_map: dict[int, float],
                 own_counts: dict[int, int] | None = None, n_managers: int = 0):
    """Elige capitán combinando puntos esperados y un pequeño bonus por diferencial
    (si casi nadie más lo tiene, capitanearlo renta más para subir en la liga).

    Sin datos de propiedad, es simplemente el de más puntos esperados."""
    if not starters:
        return None
    return max(starters, key=lambda p: _captain_score(p, ep_map.get(p.id, 0.0), own_counts, n_managers))


@dataclass
class LineupPlan:
    """El once recomendado y lo que hace falta para explicarlo."""
    result: LineupResult
    players: list[Player]             # tu plantilla
    expected: dict[int, float]        # puntos esperados de cada uno
    rules: LeagueRules
    owners: dict[int, int]            # cuántos mánagers de la liga tienen a cada jugador
    current: Lineup | None            # el once que tienes puesto
    # A quién capitanear cuando el agente no puede ponerlo: en una liga gratuita cuesta créditos.
    paid_captain: Player | None = None

    @property
    def captain_is_rare(self) -> bool:
        return bool(self.owners and self.result.captain
                    and self.owners.get(int(self.result.captain.id), 0) <= 1)

    @property
    def paid_note(self) -> str:
        """Por qué no pongo yo a `paid_captain`."""
        return "en tu liga cuesta créditos" if self.rules.known else "no he podido leer las reglas de tu liga"

    @property
    def uses_extras(self) -> bool:
        return self.result.formation in EXTRA_FORMATIONS or bool(self.result.out_of_position)


def safe_rules(client: BiwengerClient) -> LeagueRules:
    """Las reglas de la liga; si no se pueden leer, unas prudentes con `known=False`."""
    try:
        return client.get_league_rules()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Sin las reglas de tu liga (%s)", type(exc).__name__)
        return LeagueRules()


def plan_lineup(client: BiwengerClient, catalog: dict[int, Player] | None = None,
                rules: LeagueRules | None = None, with_rivals: bool = True) -> LineupPlan:
    """El mejor once para la próxima jornada con las reglas de tu liga, sin gastar créditos."""
    catalog = catalog if catalog is not None else client.get_all_players()
    rules = rules or safe_rules(client)
    team = client.get_my_team()
    players = _enrich(client, team.player_ids, catalog, owned=True)
    playing = client.get_next_fixtures() if rules.divided_rounds else {}
    if playing:  # cada parte puntúa sola: quien no juega en ella no suma
        players = [p if p.team_id in playing else replace(p, status=NO_GAME) for p in players]
    expected = predict_all(players)
    owners, managers = _safe_ownership_counts(client) if with_rivals else ({}, 0)
    scores = {p.id: _captain_score(p, expected[p.id], owners, managers) for p in players}
    current = team.lineup
    result = best_lineup(
        players, rules, captain_scores=scores,
        keep_captain=current.captain_id if current else None,
        keep_striker=current.striker_id if current else None,
    )
    paid = None
    if not rules.extras_included:
        eligible = [p for p in result.starters if rules.captain.accepts(p.price, int(result.line_of[p.id]))]
        paid = best_captain(eligible, expected, owners, managers)
        if paid is result.captain:
            paid = None
    return LineupPlan(result, players, expected, rules, owners, current, paid)


def lineup_message(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str:
    plan = plan_lineup(client, catalog)
    result = plan.result
    lines = [f"⚽ Alineación sugerida ({result.formation}, {result.total_expected_points} pts esperados):",
             ", ".join(p.name for p in result.starters)]
    if result.holes:
        lines.append(f"⚠️ Te faltan {result.holes} jugadores para completar el once")
    if result.captain:
        rare = " (¡y casi nadie más lo tiene!)" if plan.captain_is_rare else ""
        lines.append(f"⭐ Capitán (dobla puntos): {result.captain.name}{rare}")
    if plan.paid_captain:
        lines.append(f"⭐ Mejor capitán: {plan.paid_captain.name} ({plan.paid_note})")
    if result.striker:
        lines.append(f"🎯 Ariete (+3 si marca): {result.striker.name}")
    return "\n".join(lines)


def auto_set_lineup(client: BiwengerClient, catalog: dict[int, Player] | None = None) -> str | None:
    """Si la auto-alineación está activada, pone tu once óptimo (una vez por jornada) y lo cuenta.

    Es reversible hasta que empiece la jornada y nunca gasta créditos: en una liga gratuita deja el
    capitán y el ariete que ya tuvieras. Si no se pueden leer las reglas de tu liga no toca nada y
    lo intenta en la siguiente pasada."""
    from data.db import get_setting, set_setting

    if get_setting("auto_lineup") != "on":
        return None
    active = client.get_lineup_round()
    if not active:
        return None  # sin jornada a la vista, o es la parte aplazada de otra: ya no se puede tocar
    done = str(active["id"])
    simulated = f"{done}:dry"  # en modo prueba, para no repetir el aviso; en real no cuenta
    if get_setting("lineup_set_round") in ((done, simulated) if settings.dry_run else (done,)):
        return None

    rules = client.get_league_rules()
    if not rules.known:
        raise RuntimeError("no he podido leer las reglas de tu liga; no toco tu alineación")
    plan = plan_lineup(client, catalog, rules)
    result, current = plan.result, plan.current
    slots = [p.id if p else None for p in result.slots]
    lineup = Lineup(
        formation=result.formation,
        player_ids=[p.id for p in result.starters],
        captain_id=result.captain.id if result.captain else None,
        striker_id=result.striker.id if result.striker else None,
        coach_id=current.coach_id if current else None,
        # Un reserva que ahora es titular deja libre su sitio.
        reserve_ids=[pid if pid not in slots else None for pid in (current.reserve_ids if current else [])],
    )
    detail = result.formation
    if result.captain:
        detail += f", capitán {result.captain.name}"
    if result.striker:
        detail += f", ariete {result.striker.name}"
    if _same_lineup(current, lineup):
        set_setting("lineup_set_round", done)
        return f"⚽ La alineación que tienes puesta ya es la mejor que veo ({detail}). No toco nada."

    client.set_lineup(lineup, slots, uses_extras=plan.uses_extras)
    set_setting("lineup_set_round", simulated if settings.dry_run else done)
    if settings.dry_run:
        return f"🧪 MODO PRUEBA: pondría tu alineación óptima ({detail}), pero no he tocado nada."
    gap = f" Ojo: te faltan {result.holes} jugadores para completar el once." if result.holes else ""
    return f"⚽ He puesto tu alineación óptima ({detail}).{gap} Cámbiala tú si quieres antes del cierre."


def _same_lineup(current: Lineup | None, new: Lineup) -> bool:
    return current is not None and (
        current.formation, set(current.player_ids), current.captain_id, current.striker_id
    ) == (new.formation, set(new.player_ids), new.captain_id, new.striker_id)
