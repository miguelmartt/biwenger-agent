"""El mejor once posible con tu plantilla (programación lineal entera, vía PuLP).

Un único problema lo decide todo a la vez: la formación, quién juega y en qué línea, el capitán y
el ariete. Respeta las reglas de tu liga (formaciones, tope de precio del capitán, jugadores por
club, si se puede jugar fuera de posición). Si no hay once disponibles, antes que dejar un hueco
(Biwenger resta 4 puntos) pone a un lesionado (que suma 0), y lo que falte queda vacío.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import pulp

from core.models import Player, Position
from core.rules import LeagueRules, SpecialRole
from lineup.predictor import goal_chance, predict_all


def _formation(name: str) -> dict[Position, int]:
    defenders, midfielders, forwards = (int(n) for n in name.split("-"))
    return {Position.DEFENDER: defenders, Position.MIDFIELDER: midfielders, Position.FORWARD: forwards}


# Las formaciones de cualquier liga y las que solo valen donde la liga permite alineaciones extra.
FORMATIONS = {name: _formation(name) for name in
              ("4-4-2", "4-3-3", "3-5-2", "3-4-3", "5-3-2", "5-4-1", "4-5-1")}
EXTRA_FORMATIONS = {name: _formation(name) for name in
                    ("3-6-1", "3-3-4", "4-2-4", "4-6-0", "5-2-3", "3-2-5", "5-1-4")}
LINES = (Position.GOALKEEPER, Position.DEFENDER, Position.MIDFIELDER, Position.FORWARD)
EMPTY_SLOT_PENALTY = 4   # lo que Biwenger resta por cada hueco
STRIKER_BONUS = 3        # lo que suma el ariete si marca al menos un gol
UNAVAILABLE_PENALTY = 0.01  # a igualdad de puntos, mejor alguien disponible que un lesionado
SQUAD_SIZE = 11


@dataclass
class LineupResult:
    formation: str
    starters: list[Player]
    # Lo que se espera sumar: titulares, capitán doble, ariete y los huecos restados.
    total_expected_points: float
    captain: Player | None = None
    striker: Player | None = None
    # Los once puestos en el orden que usa Biwenger (portero, defensas, medios y delanteros).
    slots: list[Player | None] = field(default_factory=list)
    line_of: dict[int, Position] = field(default_factory=dict)  # en qué línea juega cada uno

    @property
    def holes(self) -> int:
        return SQUAD_SIZE - len(self.starters)

    @property
    def out_of_position(self) -> list[Player]:
        return [p for p in self.starters if self.line_of[p.id] != p.position]


def _lines_for(player: Player, rules: LeagueRules, extras: bool) -> list[Position]:
    """En qué líneas se le puede poner: la suya y, si la liga lo permite, las alternativas."""
    lines = [player.position] if player.position in LINES else []
    if extras and rules.multi_position:
        lines += [Position(pos) for pos in player.alt_positions if Position(pos) not in lines]
    return lines


def best_lineup(players: list[Player], rules: LeagueRules | None = None, *,
                keep_captain: int | None = None, keep_striker: int | None = None,
                captain_scores: dict[int, float] | None = None) -> LineupResult:
    """El once con más puntos esperados con los jugadores tuyos que hay en `players`.

    En las ligas en las que el capitán, el ariete, las formaciones extra o jugar fuera de posición
    cuestan créditos (dinero real) no se usan: como mucho se mantiene el capitán y el ariete que ya
    tenías (`keep_captain`, `keep_striker`), que no cuesta nada. `captain_scores` cambia el criterio
    para elegir capitán sin tocar los puntos esperados.
    """
    rules = rules or LeagueRules(extras_included=True)
    extras = rules.extras_included
    squad = [p for p in players if p.is_owned_by_me]
    expected = predict_all(squad)
    formations = {**FORMATIONS, **(EXTRA_FORMATIONS if extras and rules.extra_formations else {})}
    places = [(i, line) for i, p in enumerate(squad) for line in _lines_for(p, rules, extras)]

    prob = pulp.LpProblem("once", pulp.LpMaximize)
    formation = {name: prob.add_variable(f"f_{k}", cat="Binary") for k, name in enumerate(formations)}
    plays = {(i, line): prob.add_variable(f"x_{i}_{int(line)}", cat="Binary") for i, line in places}
    holes = {line: prob.add_variable(f"h_{int(line)}", lowBound=0, cat="Integer") for line in LINES}

    def special(name: str, role: SpecialRole, keep: int | None) -> dict:
        """Las variables de capitán o ariete: solo para quien puede serlo en esa línea."""
        return {(i, line): prob.add_variable(f"{name}_{i}_{int(line)}", cat="Binary") for i, line in places
                if role.accepts(squad[i].price, int(line)) and (extras or squad[i].id == keep)
                and not squad[i].is_injured_or_suspended}

    captain = special("c", rules.captain, keep_captain)
    striker = special("s", rules.striker, keep_striker)

    def ep(i: int) -> float:
        return expected[squad[i].id]

    def captain_value(i: int) -> float:
        return (captain_scores or {}).get(squad[i].id, ep(i))

    def value(i: int) -> float:
        return ep(i) - (UNAVAILABLE_PENALTY if squad[i].is_injured_or_suspended else 0.0)

    prob += (pulp.lpSum(x * value(i) for (i, _), x in plays.items())
             + pulp.lpSum(c * captain_value(i) for (i, _), c in captain.items())
             + pulp.lpSum(s * STRIKER_BONUS * goal_chance(squad[i], ep(i)) for (i, _), s in striker.items())
             - EMPTY_SLOT_PENALTY * pulp.lpSum(holes.values()))

    prob += pulp.lpSum(formation.values()) == 1
    for line in LINES:
        size = 1 if line == Position.GOALKEEPER else pulp.lpSum(
            formation[name] * counts[line] for name, counts in formations.items())
        prob += pulp.lpSum(x for (_, at), x in plays.items() if at == line) + holes[line] == size
    by_club: defaultdict[int | None, list] = defaultdict(list)
    for i, player in enumerate(squad):
        mine = [x for (j, _), x in plays.items() if j == i]
        if len(mine) > 1:
            prob += pulp.lpSum(mine) <= 1
        by_club[player.team_id] += mine
        roles = [v for (j, _), v in (*captain.items(), *striker.items()) if j == i]
        if roles:
            prob += pulp.lpSum(roles) <= 1  # no se puede ser capitán y ariete a la vez
    for role in (captain, striker):
        for place, variable in role.items():
            prob += variable <= plays[place]
        if role:
            prob += pulp.lpSum(role.values()) <= 1
    if rules.max_per_club:
        for club, mine in by_club.items():
            if club is not None and len(mine) > rules.max_per_club:
                prob += pulp.lpSum(mine) <= rules.max_per_club

    # HiGHS resuelve en el propio proceso (highspy): sin binario externo ni archivos temporales,
    # así que funciona igual en el contenedor de solo lectura.
    status = prob.solve(pulp.HiGHS(msg=False))
    if pulp.LpStatus[status] != "Optimal":
        raise RuntimeError(f"No he podido calcular el once ({pulp.LpStatus[status]})")

    # Las binarias llegan con la tolerancia del solver (0.9999999 cuenta como sí).
    def chosen(variables: dict) -> list:
        return [key for key, variable in variables.items() if (pulp.value(variable) or 0) > 0.5]

    name = chosen(formation)[0]
    slots: list[Player | None] = []
    line_of: dict[int, Position] = {}
    for line in LINES:
        size = 1 if line == Position.GOALKEEPER else formations[name][line]
        group = sorted((squad[i] for i, at in chosen(plays) if at == line), key=lambda p: -expected[p.id])
        line_of.update({p.id: line for p in group})
        slots += group + [None] * (size - len(group))
    starters = [p for p in slots if p is not None]
    who_captain = next((squad[i] for i, _ in chosen(captain)), None)
    who_striker = next((squad[i] for i, _ in chosen(striker)), None)
    total = sum(expected[p.id] for p in starters) - EMPTY_SLOT_PENALTY * (SQUAD_SIZE - len(starters))
    total += expected[who_captain.id] if who_captain else 0.0
    total += STRIKER_BONUS * goal_chance(who_striker, expected[who_striker.id]) if who_striker else 0.0
    return LineupResult(formation=name, starters=starters, total_expected_points=round(total, 2),
                        captain=who_captain, striker=who_striker, slots=slots, line_of=line_of)
