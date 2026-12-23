"""Las reglas de TU liga que cambian lo que el agente puede o debe hacer.

Salen de `GET /league` (los ajustes que puso el administrador). Cada liga puntúa con un sistema
distinto, permite unas formaciones u otras, limita el precio del capitán o los jugadores por
club… Si no se pueden leer, `LeagueRules()` da unos valores prudentes con `known=False`: valen
para recomendar, pero ninguna automatización actúa con ellos.

Los nombres de los ajustes son los de la app web de Biwenger (v632, diciembre de 2026).
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

# Sistema de puntuación que Biwenger usa si no se le pide otro (media de AS y SofaScore).
DEFAULT_SCORE_ID = 5
# En estas ligas el capitán, el ariete y las alineaciones extra van incluidos. En las gratuitas
# cada uno cuesta créditos de Biwenger, que se compran con dinero real.
EXTRAS_INCLUDED = frozenset({"premium", "ultra"})
# Única modalidad en la que se puede pagar la cláusula de un jugador que no está en venta.
CLAUSE_STEAL = "steal"


@dataclass(frozen=True)
class SpecialRole:
    """Quién puede ser capitán (o ariete): si la liga lo permite, y los topes que pone."""
    allowed: bool = False
    max_price: int = 0                  # 0 = sin tope
    positions: tuple[int, ...] = ()     # vacío = cualquiera

    def accepts(self, price: int, position: int) -> bool:
        return (self.allowed
                and (not self.max_price or price <= self.max_price)
                and (not self.positions or position in self.positions))


@dataclass(frozen=True)
class LeagueRules:
    known: bool = False                 # ¿se han podido leer?
    score_id: int = DEFAULT_SCORE_ID
    extras_included: bool = False       # capitán, ariete y formaciones extra sin gastar créditos
    captain: SpecialRole = SpecialRole(allowed=True)
    striker: SpecialRole = SpecialRole()
    extra_formations: bool = False
    multi_position: bool = False
    max_per_club: int = 0               # 0 = sin límite
    clause_mode: str = CLAUSE_STEAL
    clause_increment: float = 1.0       # cuánto sube la cláusula por cada euro que pones
    # Una jornada en varias partes: con «split» cada una puntúa como otra jornada, con su once. Con «end»
    # (comprobado en una liga real) puntúa el once de la primera, y así se tratan las demás opciones.
    divided_rounds: bool = False

    @property
    def clauses_payable(self) -> bool:
        return self.clause_mode == CLAUSE_STEAL

    def clause_cost(self, raise_by: int) -> int | None:
        """Lo que cuesta subir una cláusula en `raise_by`, o None si la liga no lo permite."""
        if self.clause_mode != CLAUSE_STEAL or self.clause_increment <= 0:
            return None
        cost = raise_by / self.clause_increment
        return int(cost) + (cost > int(cost))  # hacia arriba, sin decimales


def _number(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _positions(value) -> tuple[int, ...]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, dict)):
        return ()
    return tuple(int(v) for v in value if str(v).isdigit())


def _role(settings: dict, name: str) -> SpecialRole:
    """`name` es «lineupCaptain» o «lineupStriker»; el tope de precio va en millones."""
    return SpecialRole(
        allowed=bool(settings.get(name)),
        max_price=int(_number(settings.get(f"{name}MaxValue")) * 1_000_000),
        positions=_positions(settings.get(f"{name}Positions")),
    )


def parse_league_rules(league: dict) -> LeagueRules:
    """Las reglas a partir de la liga que devuelve Biwenger. Sin ajustes, los valores prudentes."""
    settings = (league or {}).get("settings")
    if not isinstance(settings, dict) or not settings:
        return LeagueRules()
    return LeagueRules(
        known=True,
        score_id=int(_number(league.get("scoreID"), DEFAULT_SCORE_ID)) or DEFAULT_SCORE_ID,
        extras_included=str(league.get("type") or "") in EXTRAS_INCLUDED,
        captain=_role(settings, "lineupCaptain"),
        striker=_role(settings, "lineupStriker"),
        extra_formations=bool(settings.get("lineupAllowExtra")),
        multi_position=bool(settings.get("lineupMultiPos")),
        max_per_club=int(_number(settings.get("lineupMaxClubPlayers"))),
        clause_mode=str(settings.get("clause") or ""),
        clause_increment=_number(settings.get("clauseIncrement")),
        divided_rounds=settings.get("splitRound") == "split",
    )
