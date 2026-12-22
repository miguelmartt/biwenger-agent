"""La memoria de la demo: como si el agente llevara unas jornadas funcionando en la liga ficticia."""
from __future__ import annotations

from core import services
from core.services.rounds import record_round_points
from data.db import add_pending_rival_moves
from demo.api import PLAYED, DemoApi, demo_client
from learning.tuner import retune


def remember_season(rounds: int = 8) -> None:
    """Guarda lo que el agente habría esperado antes de cada una de las últimas `rounds` jornadas, y
    aprende de lo que pasó. Es el mismo código que corre de verdad, jornada a jornada."""
    for played in range(PLAYED - rounds, PLAYED):
        before = demo_client(DemoApi(played=played))
        services.save_predictions_for_round(before)
        services.save_quiniela_for_round(before)
    record_round_points(demo_client(), limit=1000, pause=0)
    retune()
    add_pending_rival_moves(["Peña El Córner fichó a un delantero libre"])
