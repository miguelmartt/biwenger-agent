"""Mide el predictor con partidos ya jugados: ¿acierta más que una cuenta sencilla?

Para cada jornada se calcula lo que el agente habría esperado sabiendo SOLO lo de antes (puntos,
partidos y precio de entonces) y se compara con lo que pasó. Usa el código de verdad
(lineup/predictor.py), sin la dificultad del rival, que Biwenger no guarda.

    python tools/backtest.py                    # descarga con tu cuenta (una petición por jugador)
    python tools/backtest.py --players 150
    python tools/backtest.py --data carpeta     # reutiliza lo ya descargado, sin red

Es una herramienta de desarrollo: el agente no la usa. Solo lee datos públicos de LaLiga.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from collections import defaultdict
from math import sqrt
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.models import Player, Position
from core.parsers import report_points
from lineup.optimizer import FORMATIONS
from lineup.predictor import attach_priors, base_per_game, play_chance

FIELDS = "id,name,position,pointsLastSeason,prices,reports(match(date,round),points,status)"
OUT = {"injured", "sanctioned", "suspended", "discarded"}
MIN_HISTORY = 4   # jornadas que se dejan pasar antes de empezar a medir
PAUSE = 1.5       # segundos entre peticiones


def download(folder: Path, limit: int, score_id: int | None) -> int:
    """Guarda el detalle de los jugadores que falten. Devuelve el sistema de puntuación usado."""
    from core.client import COMPETITION, PUBLIC_BASE, BiwengerClient

    client = BiwengerClient()
    score_id = score_id or client.get_league_rules().score_id
    catalog = [p for p in client.get_all_players().values() if p.position != Position.COACH]
    random.Random(1).shuffle(catalog)
    folder.mkdir(parents=True, exist_ok=True)
    for player in catalog[:limit]:
        path = folder / f"{player.id}.json"
        if path.exists():
            continue
        data = client._request("GET", f"{PUBLIC_BASE}/players/{COMPETITION}/{player.id}",
                               params={"lang": "es", "fields": FIELDS})["data"]
        path.write_text(json.dumps(data), encoding="utf-8")
        time.sleep(PAUSE)
    return score_id


def load(folder: Path, score_id: int, positions: dict[int, int] | None = None) -> list[dict]:
    """Los partidos de cada jugador en orden: (fecha, jornada, puntos o None, motivo de no jugar)."""
    players = []
    for path in sorted(folder.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        position = data.get("position") or (positions or {}).get(int(data["id"]))
        if position not in (1, 2, 3, 4):
            continue
        games = []
        for report in data.get("reports") or []:
            match = report.get("match") if isinstance(report, dict) else None
            if not match or not match.get("date"):
                continue
            status = report.get("status")
            games.append((match["date"], (match.get("round") or {}).get("id"), report_points(report, score_id),
                          status.get("status") if isinstance(status, dict) else None))
        players.append({"id": data["id"], "position": Position(position), "games": sorted(games, key=lambda g: g[0]),
                        "prices": sorted(data.get("prices") or []), "last": data.get("pointsLastSeason") or 0})
    return players


def _price_at(prices: list, epoch: int) -> int:
    day = int(time.strftime("%y%m%d", time.gmtime(epoch - 86400)))
    before = [price for when, price in prices if when <= day]
    return int(before[-1]) if before else int(prices[0][1]) if prices else 0


def as_of(raw: dict, index: int) -> Player:
    """El jugador tal como lo habría visto el agente antes de su partido número `index`."""
    past = raw["games"][:index]
    played = [g[2] for g in past if g[2] is not None]
    recent = [g for g in past[-5:] if g[3] not in OUT]
    return Player(
        id=raw["id"], name=str(raw["id"]), position=raw["position"],
        price=_price_at(raw["prices"], raw["games"][index][0]), points_last_season=raw["last"],
        fitness=[int(p) for p in played[-5:]], season_points=int(sum(played)), games_played=len(played),
        starter_rate=sum(g[2] is not None for g in recent) / len(recent) if recent else 1.0,
    )


def v100(player: Player, team_games: int) -> float:
    """La fórmula de la versión 1.0.0: las últimas cinco jornadas, con los pesos que tenía."""
    weights = [0.35, 0.25, 0.18, 0.12, 0.10]
    recent = player.fitness[-5:]
    if recent:
        used = weights[-len(recent):]
        base = sum(p * w for p, w in zip(reversed(recent), used, strict=True)) / sum(used)
    else:
        base = player.points_last_season / 38
    return max(base * (0.6 + 0.4 * min(player.games_played / max(team_games, 1), 1.0)), 0.0)


def rows(players: list[dict]) -> list[dict]:
    """Una fila por jugador disponible y jornada: lo que se esperaba con cada método y lo que hizo."""
    by_round: dict[int, list[tuple[dict, int]]] = defaultdict(list)
    for raw in players:
        for index, game in enumerate(raw["games"]):
            by_round[game[1]].append((raw, index))
    out = []
    for entries in sorted(by_round.values(), key=lambda e: min(r["games"][i][0] for r, i in e)):
        snapshot = [(as_of(raw, i), raw["games"][i], i) for raw, i in entries]
        attach_priors([p for p, _, _ in snapshot])
        for player, (date, round_id, points, status), index in snapshot:
            if index < MIN_HISTORY or status in OUT:  # los lesionados y sancionados se saben antes
                continue
            season = player.season_points / player.games_played if player.games_played else 0.0
            out.append({
                "round": round_id, "date": date, "id": player.id, "position": player.position,
                "actual": points or 0, "played": points is not None,
                "agente": max(base_per_game(player) * play_chance(player), 0.0),
                "v1.0.0": v100(player, index),
                "media de la temporada": max(season, 0.0),
                "media de la temporada × partidos jugados": max(player.season_points / index, 0.0),
            })
    return out


METHODS = ["agente", "v1.0.0", "media de la temporada", "media de la temporada × partidos jugados"]


def errors(data: list[dict], method: str) -> tuple[float, float]:
    diffs = [r[method] - r["actual"] for r in data]
    return sum(map(abs, diffs)) / len(diffs), sqrt(sum(d * d for d in diffs) / len(diffs))


def eleven(squad: list[dict], method: str) -> int:
    """Puntos reales (sin capitán) del mejor once según `method`."""
    lines = {pos: sorted((r for r in squad if r["position"] == pos), key=lambda r: -r[method])
             for pos in (Position.GOALKEEPER, Position.DEFENDER, Position.MIDFIELDER, Position.FORWARD)}
    best, points = -1.0, 0
    for counts in FORMATIONS.values():
        chosen = lines[Position.GOALKEEPER][:1] + [r for pos, n in counts.items() for r in lines[pos][:n]]
        if len(chosen) == 11 and sum(r[method] for r in chosen) > best:
            best, points = sum(r[method] for r in chosen), sum(r["actual"] for r in chosen)
    return points


def elevens(data: list[dict], squads: int) -> tuple[dict[str, float], int]:
    """Media de puntos por jornada del once que elige cada método, con plantillas al azar."""
    by_round: dict[int, list[dict]] = defaultdict(list)
    for r in data:
        by_round[r["round"]].append(r)
    ids = sorted({(r["id"], r["position"]) for r in data})
    rng, n = random.Random(7), 0
    totals: defaultdict[str, float] = defaultdict(float)
    for _ in range(squads):
        squad = set()
        for pos, size in ((1, 2), (2, 7), (3, 7), (4, 4)):
            pool = [i for i, p in ids if p == pos]
            squad |= set(rng.sample(pool, min(size, len(pool))))
        for entries in by_round.values():
            mine = [r for r in entries if r["id"] in squad]
            if len(mine) < 14:
                continue
            n += 1
            for method in METHODS:
                totals[method] += eleven(mine, method)
    return {m: totals[m] / max(n, 1) for m in METHODS}, n


def main() -> None:
    parser = argparse.ArgumentParser(description="Mide el predictor con partidos ya jugados.")
    parser.add_argument("--data", type=Path, default=Path("backtest-data"), help="carpeta con las descargas")
    parser.add_argument("--players", type=int, default=200, help="jugadores que se descargan")
    parser.add_argument("--score", type=int, default=None, help="sistema de puntuación (por defecto, el de tu liga)")
    parser.add_argument("--positions", type=Path, help="JSON {id: posición}, si las descargas no la traen")
    parser.add_argument("--squads", type=int, default=400, help="plantillas al azar para comparar onces")
    parser.add_argument("--no-download", action="store_true", help="no pide nada: usa lo que haya en --data")
    args = parser.parse_args()

    score_id = args.score or 5
    if not args.no_download:
        score_id = download(args.data, args.players, args.score)
    positions = json.loads(args.positions.read_text(encoding="utf-8")) if args.positions else {}
    data = rows(load(args.data, score_id, {int(k): v for k, v in positions.items()}))
    if not data:
        sys.exit("No hay partidos suficientes para medir nada.")

    played = [r for r in data if r["played"]]
    print(f"{len({r['id'] for r in data})} jugadores, {len({r['round'] for r in data})} jornadas, "
          f"{len(data)} predicciones ({len(played)} de jugadores que jugaron)\n")
    means, n = elevens(data, args.squads)
    print(f"{'':42}{'todos':>14}{'si jugó':>16}{'once':>10}")
    print(f"{'':42}{'MAE':>7}{'RMSE':>7}{'MAE':>9}{'RMSE':>7}{'pts/jor':>10}")
    for method in METHODS:
        print(f"{method:42}{errors(data, method)[0]:7.2f}{errors(data, method)[1]:7.2f}"
              f"{errors(played, method)[0]:9.2f}{errors(played, method)[1]:7.2f}{means[method]:10.1f}")
    print(f"\nonce: puntos reales del once que elige cada método, {n} jornadas de {args.squads} plantillas al azar")


if __name__ == "__main__":
    main()
