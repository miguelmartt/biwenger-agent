"""Modelos de datos compartidos por todos los módulos.

Deliberadamente simples (dataclasses) para no acoplar el resto del sistema
a la forma exacta de la respuesta JSON de Biwenger. `client.py` es el único
sitio que debería tener que cambiar si Biwenger cambia su API.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum

# Estados de un jugador (el enum de la app de Biwenger). Con «warned» (apercibido de sanción) o
# «unknown» puede jugar; «doubt» (duda) también, pero no es seguro. Cualquier otro (injured,
# sanctioned, suspended, discarded o uno que Biwenger añada mañana) es que no está disponible.
FIT_STATUSES = frozenset({"ok", "warned", "unknown", ""})
DOUBT = "doubt"
NO_GAME = "nogame"  # lo pone el agente cuando el equipo no juega en esa parte de la jornada
STATUS_LABELS = {
    "injured": ("🤕", "lesionado"),
    "sanctioned": ("🟥", "sancionado"),
    "suspended": ("🟥", "sancionado"),
    "discarded": ("🚫", "descartado"),
    DOUBT: ("⚠️", "en duda"),
    NO_GAME: ("🚫", "sin partido"),
}


class Position(IntEnum):
    """Codificación numérica de posición que usa Biwenger en la API real."""
    GOALKEEPER = 1
    DEFENDER = 2
    MIDFIELDER = 3
    FORWARD = 4
    COACH = 5

    @property
    def label(self) -> str:
        return {1: "GK", 2: "DF", 3: "MF", 4: "FW", 5: "COACH"}[int(self)]


@dataclass
class Player:
    id: int
    name: str
    position: Position
    price: int
    price_increment: int = 0          # variación de precio del último día (€)
    status: str = "ok"                # "ok", "injured", "sanctioned", "doubt", ... (ver FIT_STATUSES)
    # Puntos de sus últimos partidos jugados esta temporada, en orden cronológico (el último, al final).
    fitness: list[int] = field(default_factory=list)
    slug: str | None = None
    team_id: int | None = None
    is_owned_by_me: bool = False
    clause: int | None = None         # cláusula de rescisión si lo tienes tú
    points_last_season: int = 0       # puntos totales de la temporada pasada (baseline al inicio)
    # Dificultad del próximo partido según Biwenger (0-100, ~50 neutral, mayor = más difícil).
    # Mezcla clasificación, local/visitante, forma y diferencia de goles del rival.
    fixture_difficulty: float | None = None
    # Histórico de precios [(YYMMDD, precio), ...] ordenable cronológicamente,
    # para analizar tendencia/momentum en el motor de economía.
    price_history: list[tuple[int, int]] = field(default_factory=list)
    # Titularidad (0-1): de los últimos partidos de su equipo, cuántos ha jugado, sin contar los
    # que se perdió por lesión o sanción. Neutral (1.0) si aún no hay datos.
    starter_rate: float = 1.0
    # Total de la temporada en curso: puntos y partidos jugados.
    season_points: int = 0
    games_played: int = 0
    # Lo que suele puntuar un jugador de su posición y su precio (ver lineup/predictor.py).
    prior_points: float | None = None
    # Otras posiciones en las que Biwenger deja alinearlo (si la liga lo permite).
    alt_positions: tuple[int, ...] = ()

    @property
    def price_trend_pct(self) -> float:
        if not self.price:
            return 0.0
        return round(self.price_increment / self.price * 100, 2)

    @property
    def is_doubtful(self) -> bool:
        return self.status == DOUBT

    @property
    def is_injured_or_suspended(self) -> bool:
        """No está disponible (la duda no cuenta: puede jugar)."""
        return (self.status or "") not in FIT_STATUSES and not self.is_doubtful


@dataclass
class MarketListing:
    """Un jugador a la venta en el mercado.

    `seller` es None si el jugador sale del mercado libre (pool general);
    si tiene valor, lo está vendiendo un manager de la liga -> NO fichar
    (regla del usuario).
    """
    player_id: int
    price: int
    until: datetime
    seller_id: int | None = None
    seller_name: str | None = None

    @property
    def is_from_teammate(self) -> bool:
        return self.seller_id is not None


@dataclass
class Lineup:
    formation: str
    player_ids: list[int]              # sin los huecos
    captain_id: int | None = None
    striker_id: int | None = None      # ariete
    coach_id: int | None = None
    reserve_ids: list[int | None] = field(default_factory=list)  # reservas, con sus huecos
    # Los once puestos en orden (portero, defensas, medios, delanteros), con sus huecos.
    slots: list[int | None] = field(default_factory=list)

    def line_of(self, player_id: int) -> int | None:
        """La posición (1-4) en la que juega, que puede no ser la suya. None si no se sabe."""
        sizes = [int(n) for n in self.formation.split("-") if n.isdigit()]
        if player_id not in self.slots or len(sizes) != 3:
            return None
        index = self.slots.index(player_id)
        return 1 + sum(index > sum(sizes[:n]) for n in range(3))


@dataclass(frozen=True)
class RoundInfo:
    """Una jornada como la cuenta tu liga, con todas sus partes (las aplazadas también)."""
    id: int
    name: str
    number: int                        # «Jornada 8» -> 8; 0 si no lleva número
    part_ids: tuple[int, ...]
    finished: bool


@dataclass
class RoundRow:
    """Lo que hizo un mánager de tu liga en una jornada: puntos oficiales y once."""
    manager_id: int
    name: str
    points: int
    me: bool = False
    lineup: Lineup | None = None
    counted: bool = True               # False si Biwenger no dio por buena la alineación


@dataclass
class TeamState:
    team_id: int
    name: str
    balance: int
    player_ids: list[int]
    lineup: Lineup | None = None
    owned: dict[int, dict] = field(default_factory=dict)  # id -> {price, clause, date}


@dataclass
class RivalSquad:
    """La plantilla de un rival. `players` es None si no se ha podido leer."""
    id: int
    name: str
    players: dict[int, dict] | None  # id -> {clause, buy_price, locked_until}


@dataclass
class Fixture:
    """Un partido de la jornada, con la dificultad que Biwenger da a cada equipo
    (menor = más fácil = favorito) y el desglose de componentes (clasificación,
    local/visitante, forma, goles) para poder reponderar la forma reciente."""
    home: str
    away: str
    home_difficulty: float | None = None
    away_difficulty: float | None = None
    status: str = ""
    home_components: dict[str, float] = field(default_factory=dict)
    away_components: dict[str, float] = field(default_factory=dict)
    date: int = 0  # epoch de inicio del partido


@dataclass
class UpcomingFixture:
    """Un partido futuro de un equipo (para el calendario multi-jornada).

    `difficulty` es la que Biwenger asigna a ESTE equipo en ese partido
    (0-100, ~50 neutral, mayor = más difícil). Sale de `nextGames`."""
    opponent: str
    is_home: bool
    difficulty: float | None = None
    date: int = 0


@dataclass
class LivePlayerEvent:
    """Un evento en vivo de un jugador tuyo (gol, asistencia, tarjeta...)."""
    player_id: int
    player_name: str
    event_type: int      # tipo de Biwenger: 1=gol, 3=asistencia, 7=roja... (live/tracker.py)
    minute: int
    round_id: int
