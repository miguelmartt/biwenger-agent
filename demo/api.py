"""Una API de Biwenger de mentira, en memoria: una liga ficticia a mitad de temporada.

Responde con la misma forma que la de verdad (comprobada en diciembre de 2026), así que el agente
funciona entero encima de ella sin tocar la red. La usan el modo demo y las pruebas del cliente.
Equipos, jugadores y mánagers son inventados; el azar es fijo, así que siempre sale la misma liga.
"""
from __future__ import annotations

import json
import random
import time
from datetime import UTC, datetime, timedelta
from math import exp
from typing import cast
from urllib.parse import urlparse

import requests

LEAGUE_ID, MY_TEAM = 1, 101
MY_NAME = "Tu equipo"
RIVALS = ["Peña El Córner", "Los del Bar", "Fuera de Juego FC", "Tiki y Taka", "La Contra", "Rebote Largo",
          "Segunda Jugada"]
CLUBS = ["Faro Norte", "Real Brisa", "CD Encinar", "Costa Clara", "Puerto Viejo", "Sierra Alta", "Unión Ribera",
         "Atlético Molino", "Dunas CF", "Racing Olivar", "SD Tramontana", "Vega Baja", "Isla Grande", "Cabo Rojo",
         "Pinar FC", "Llanura", "Ciudad Lince", "Monteluz", "Bahía Sur", "Torre Almena"]
SURNAMES = ["Almendro", "Barranco", "Cierzo", "Dehesa", "Escarcha", "Fresno", "Garúa", "Higuera", "Islote", "Jara",
            "Lentisco", "Marejada", "Nogal", "Olmo", "Páramo", "Quejigo", "Retama", "Solana", "Tomillo", "Umbría",
            "Ventisca", "Yedra", "Zarza", "Arroyo", "Bruma", "Cañada", "Duna", "Enebro", "Risco", "Vaguada"]
SQUAD = {1: 2, 2: 7, 3: 7, 4: 5}  # porteros, defensas, medios y delanteros de cada club
SEASON_ROUNDS, PLAYED = 38, 16
DAY, HOUR = 86_400, 3_600
# A cuántas horas del primer partido empieza cada uno: de viernes por la noche a lunes.
KICKOFFS = (0, 17, 19.25, 21.5, 24, 41, 43.25, 45.5, 48, 72)

SETTINGS = {
    "lineupCaptain": True, "lineupCaptainMaxValue": 9, "lineupCaptainPositions": 0,
    "lineupStriker": True, "lineupStrikerMaxValue": 0, "lineupStrikerPositions": 0,
    "lineupAllowExtra": True, "lineupMultiPos": True, "lineupMaxClubPlayers": 4,
    "clause": "steal", "clauseIncrement": 1, "splitRound": "end",
}


class DemoResponse:
    """Lo justo de una respuesta de requests."""

    def __init__(self, status: int, data=None) -> None:
        self.status_code = status
        self.text = json.dumps({"status": status, "data": data})
        self.content = self.text.encode()

    def json(self):
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} Error", response=cast(requests.Response, self))


class DemoApi:
    """Hace de `requests.Session` para el cliente. `writes` guarda las escrituras que recibe.

    `played` son las jornadas ya jugadas: con otro número sale la misma liga en otro momento de la
    temporada. La siguiente empieza siempre mañana; con `late_part`, lo que empieza mañana es la parte
    aplazada de la 8, entre la 15 y la 16."""

    def __init__(self, now: float | None = None, league_type: str = "premium", settings: dict | None = None,
                 played: int = PLAYED, seed: int = 17, late_part: bool = False) -> None:
        self.headers: dict[str, str] = {}
        self.rng = random.Random(seed)
        self.now = int(now or time.time())
        self.played = 15 if late_part else played
        self.late_part = late_part
        self.league_type = league_type
        self.settings = {**SETTINGS, **(settings or {})}
        self.writes: list[tuple[str, str, dict | None, dict | None]] = []
        self.between_rounds = False  # con True, como al acabar una jornada: ninguna activa todavía
        self._build_players()
        self._build_rounds()
        self._play_season()
        # Azar aparte: quién tiene a quién no depende de cuántas jornadas se hayan jugado.
        self.rng = random.Random(seed + 1)
        self._build_league()

    # ------------------------------------------------------------------ #
    # La liga ficticia
    # ------------------------------------------------------------------ #
    def _build_players(self) -> None:
        rng = self.rng
        self.strength = {t: rng.gauss(0, 1) for t in range(1, len(CLUBS) + 1)}
        self.players: dict[int, dict] = {}
        names = [f"{initial}. {surname}" for initial in "ABCDEFGIJLMNPRSTV" for surname in SURNAMES]
        rng.shuffle(names)
        for team in self.strength:
            pid = team * 100
            for position, size in SQUAD.items():
                quality = sorted((3.4 + 0.5 * self.strength[team] + rng.gauss(0, 1.3) + (position == 4) * 0.4
                                  for _ in range(size)), reverse=True)
                regulars = {1: 1, 2: 4, 3: 4, 4: 2}[position]
                for order, level in enumerate(quality):
                    pid += 1
                    self.players[pid] = {
                        "id": pid, "name": names.pop(), "team": team,
                        "position": position, "quality": max(level, 0.5),
                        "plays": 0.92 if order < regulars else 0.35,
                        "alt": [position + rng.choice((-1, 1))] if position in (2, 3) and rng.random() < 0.3 else [],
                        "price": max(int(150_000 * exp(0.62 * max(level, 0.5)) * (1 if order < regulars else 0.6)),
                                     150_000),
                        "status": "ok", "reports": [], "last": int(max(level, 0.5) * rng.uniform(18, 34)),
                    }
                    self.players[pid]["alt"] = [a for a in self.players[pid]["alt"] if a in (2, 3, 4)]

    def _build_rounds(self) -> None:
        """El calendario. La jornada 8 se juega en dos partes, la segunda después de la 15, y sus ids
        no van en orden: como en la temporada real."""
        teams, pairs = list(self.strength), []
        for n in range(SEASON_ROUNDS):
            half = [(teams[i], teams[-1 - i]) for i in range(len(teams) // 2)]
            pairs.append([(b, a) if (n + i) % 2 else (a, b) for i, (a, b) in enumerate(half)])
            teams.insert(1, teams.pop())
        first = self._kickoff() + (2 * DAY if self.late_part else 0)
        self.rounds: list[dict] = []
        for n, games in enumerate(pairs, start=1):
            start = first + (n - self.played - 1) * 7 * DAY
            self.rounds.append({"id": 5000 + n, "name": f"Jornada {n}", "short": f"J{n}", "number": n,
                                "start": start, "games": self._games(5000 + n, games, start)})
        delayed = self.rounds[7]["games"][-2:]
        self.rounds[7]["games"] = self.rounds[7]["games"][:-2]
        start = self.rounds[14]["start"] + 5 * DAY  # entre semana
        for i, game in enumerate(delayed):
            game.update(date=start + 2 * i * HOUR, round=5108)
        self.rounds.insert(15, {"id": 5108, "name": "Jornada 8 (aplazada)", "short": "J8", "number": 8, "part": 2,
                                "start": start, "games": delayed})
        self.active = self.rounds[15] if self.late_part else next(
            r for r in self.rounds if r["number"] == self.played + 1)
        for r in self.rounds:
            r["status"] = "finished" if r["start"] < self.active["start"] else "pending"

    def _kickoff(self) -> int:
        """La próxima jornada empieza mañana a las 20:00 UTC."""
        tomorrow = datetime.fromtimestamp(self.now, UTC) + timedelta(days=1)
        return int(tomorrow.replace(hour=20, minute=0, second=0, microsecond=0).timestamp())

    def _games(self, round_id: int, pairs: list[tuple[int, int]], start: int) -> list[dict]:
        return [{"id": round_id * 100 + i, "date": start + int(KICKOFFS[i] * HOUR), "round": round_id,
                 "home": home, "away": away, "score": None} for i, (home, away) in enumerate(pairs)]

    def _play_season(self) -> None:
        rng = self.rng
        out: dict[int, int] = {}  # jugador -> jornadas que le quedan de baja
        for r in (r for r in self.rounds if r["status"] == "finished"):
            for game in r["games"]:
                goals = {}
                for side, team, rival in (("home", game["home"], game["away"]), ("away", game["away"], game["home"])):
                    goals[side] = 0
                    for p in (p for p in self.players.values() if p["team"] == team):
                        report = {"round": r, "game": game, "home": side == "home", "points": None,
                                  "goals": 0, "status": "ok"}
                        p["reports"].append(report)
                        if out.get(p["id"], 0) > 0:
                            out[p["id"]] -= 1
                            report["status"] = "injured"
                            continue
                        if rng.random() < 0.025:
                            out[p["id"]] = rng.randint(1, 4)
                        if rng.random() > p["plays"]:
                            continue
                        scored = rng.random() < {1: 0, 2: 0.03, 3: 0.07, 4: 0.16}[p["position"]] * p["quality"] / 3.5
                        level = p["quality"] + (0.3 if side == "home" else -0.3) - 0.4 * self.strength[rival]
                        points = round(min(max(rng.gauss(level, 2.6), -3), 14)) + 3 * scored
                        report.update(goals=int(scored), points={
                            "1": points + rng.randint(-2, 2), "2": points + rng.randint(-1, 1), "5": points})
                        goals[side] += int(scored)
                game["score"] = (goals["home"], goals["away"])
        for pid, left in out.items():
            if left:
                self.players[pid]["status"] = rng.choice(("injured", "injured", "doubt", "sanctioned"))

    def _prices(self, p: dict) -> list[list[int]]:
        """El precio de cada día, con su racha: el último es el actual."""
        if "prices" in p:
            return p["prices"]
        rng, price, days = random.Random(p["id"]), p["price"], []
        drift = rng.gauss(0, 0.008)
        for back in range(45):
            day = datetime.fromtimestamp(self.now - back * DAY, UTC)
            days.append([int(day.strftime("%y%m%d")), int(price)])
            price = max(price / (1 + drift + rng.gauss(0, 0.004)), 150_000)
        p["prices"] = days[::-1]
        return p["prices"]

    def _build_league(self) -> None:
        rng = self.rng
        self.managers = {MY_TEAM: MY_NAME, **{102 + i: name for i, name in enumerate(RIVALS)}}
        self.balance = {m: rng.randint(2, 18) * 1_000_000 for m in self.managers}
        self.balance[MY_TEAM] = 12_500_000
        pool = {pos: [p["id"] for p in self.players.values() if p["position"] == pos] for pos in SQUAD}
        for ids in pool.values():
            ids.sort(key=lambda p: self.players[p]["quality"] * self.players[p]["plays"] * rng.uniform(0.75, 1.25))
        self.owner: dict[int, int] = {}
        self.contract: dict[int, dict] = {}
        for position, size in ((1, 2), (2, 7), (3, 7), (4, 4)):
            for _ in range(size):
                for manager in rng.sample(list(self.managers), len(self.managers)):
                    pid = pool[position].pop()
                    paid = int(self.players[pid]["price"] * rng.uniform(0.7, 1.1))
                    self.owner[pid] = manager
                    self.contract[pid] = {"date": self.now - rng.randint(10, 100) * DAY, "price": paid,
                                          "clause": int(max(paid, self.players[pid]["price"]) * rng.uniform(1.05, 2.2))}
        recent = next(pid for pid, m in self.owner.items() if m != MY_TEAM)
        self.contract[recent]["clauseLockedUntil"] = self.now + 5 * DAY
        close = datetime.fromtimestamp(self.now, UTC).replace(hour=4, minute=0, second=0, microsecond=0)
        self.market_close = int(close.timestamp()) + (DAY if close.timestamp() <= self.now else 0)
        free = [pid for ids in pool.values() for pid in ids[-6:]]
        self.sales = [{"player": pid, "user": None} for pid in rng.sample(free, 12)]
        seller = next(pid for pid, m in self.owner.items() if m == 103)
        self.sales.append({"player": seller, "user": 103})
        self.lineups: dict[tuple[int, int], dict] = {}
        self.totals: dict[int, dict[int, int]] = {}
        running = dict.fromkeys(self.managers, 0)
        for r in (r for r in self.rounds if r["status"] == "finished"):
            # Una jornada partida se reparte al acabar la última parte, con el once de la primera y sumada ahí.
            main, *late = self._parts(r)
            complete = all(part["status"] == "finished" for part in (main, *late))
            for m in self.managers:
                self.lineups[(r["id"], m)] = self.lineups.get((main["id"], m)) or self._pick(m, r)
                running[m] += self._score(r, self.lineups[(r["id"], m)]) if r is main and complete else 0
            self.totals[r["id"]] = dict(running)
        self.my_lineup = dict(self.lineups[(self._finished()[-1]["id"], MY_TEAM)])

    def _finished(self) -> list[dict]:
        return [r for r in self.rounds if r["status"] == "finished"]

    def _parts(self, r: dict) -> list[dict]:
        return [other for other in self.rounds if other["number"] == r["number"]]

    def _pick(self, manager: int, r: dict) -> dict:
        """Un 4-4-2 razonable, con algún despiste."""
        rng = random.Random(manager * 10_000 + r["id"])
        mine = [self.players[pid] for pid, owner in self.owner.items() if owner == manager]
        chosen = []
        for position, size in ((1, 1), (2, 4), (3, 4), (4, 2)):
            line = sorted((p for p in mine if p["position"] == position),
                          key=lambda p: -p["quality"] * p["plays"] * rng.uniform(0.7, 1.3))
            chosen += line[:size]
        cheap = [p for p in chosen if p["price"] <= 9_000_000] or chosen
        captain = max(cheap, key=lambda p: p["quality"])["id"]
        striker = next(p["id"] for p in chosen[::-1] if p["id"] != captain)
        return {"type": "4-4-2", "captain": captain, "striker": striker, "players": [p["id"] for p in chosen]}

    def _round_reports(self, pid: int, number: int) -> list[dict]:
        return [rep for rep in self.players[pid]["reports"] if rep["round"]["number"] == number]

    def _score(self, r: dict, lineup: dict) -> int:
        """La puntuación oficial: la suma de los once, el capitán doble y 3 más si marca el ariete."""
        total = 0
        for pid in lineup["players"]:
            reports = [rep for rep in self._round_reports(pid, r["number"]) if rep["points"]]
            points = sum(rep["points"]["5"] for rep in reports)
            total += points * (2 if pid == lineup["captain"] else 1)
            total += 3 if pid == lineup["striker"] and any(rep["goals"] for rep in reports) else 0
        return total

    # ------------------------------------------------------------------ #
    # Las respuestas, con la forma de la API
    # ------------------------------------------------------------------ #
    def _difficulty(self, team: int, rival: int, home: bool) -> dict:
        value = min(max(50 + 14 * (self.strength[rival] - self.strength[team]) + (-8 if home else 8), 0), 100)
        parts = {key: [round(min(max(value + shift, 0), 100), 1), weight] for key, shift, weight in
                 (("standings", 3, .35), ("homeAway", -4, .2), ("form", 5, .25), ("goalDiff", -2, .2))}
        return {"rating": round(value, 1), **parts}

    def _all_games(self, r: dict, **kwargs) -> list[dict]:
        """Los partidos de una jornada. Si se juega en varias partes, los de todas, y en `round` dice de
        cuál es cada uno."""
        parts = self._parts(r)
        return [{**self._game_json(game, **kwargs), **(
            {"round": {"id": part["id"], "name": part["name"], "short": part["short"], "part": number}}
            if len(parts) > 1 else {})}
            for number, part in enumerate(parts, start=1) for game in part["games"]]

    def _game_json(self, game: dict, full: bool = False, difficulty: bool = False) -> dict:
        out = {"id": game["id"], "date": game["date"], "status": "finished" if game["score"] else "pending"}
        for i, (side, other) in enumerate((("home", "away"), ("away", "home"))):
            team = game[side]
            out[side] = {"id": team, "name": CLUBS[team - 1], "slug": f"club-{team}",
                         "score": game["score"][i] if game["score"] else None}
            if difficulty:
                out[side]["difficulty"] = self._difficulty(team, game[other], side == "home")
            if full:
                out[side]["reports"] = [self._report_json(p, rep) for p in self.players.values() if p["team"] == team
                                        for rep in p["reports"] if rep["game"] is game and rep["points"]]
        return out

    def _report_json(self, p: dict, rep: dict) -> dict:
        points = rep["points"]["5"]
        # Los puntos por jugador de esta respuesta no son de fiar: Biwenger los altera en cada petición.
        return {"player": {"id": p["id"], "name": p["name"]}, "points": points + self.rng.randint(-3, 3),
                "events": [{"type": 1, "metadata": 20 + p["id"] % 60}] * rep["goals"],
                **({"altPositions": {str(a): {"points": points + 1} for a in p["alt"]}} if p["alt"] else {})}

    def _competition(self) -> dict:
        players = {}
        for p in self.players.values():
            reports, played = p["reports"], [rep for rep in p["reports"] if rep["points"]]
            fitness = [rep["points"]["5"] if rep["points"] else (rep["status"] if rep["status"] != "ok" else None)
                       for rep in reports[-5:]]
            prices = self._prices(p)
            players[str(p["id"])] = {
                "id": p["id"], "name": p["name"], "slug": f"jugador-{p['id']}", "teamID": p["team"],
                "position": p["position"], "price": p["price"], "priceIncrement": prices[-1][1] - prices[-2][1],
                "status": p["status"], "fitness": fitness[::-1],  # el más reciente primero, como Biwenger
                "points": sum(rep["points"]["5"] for rep in played), "pointsLastSeason": p["last"],
                "playedHome": sum(rep["home"] for rep in played), "playedAway": sum(not rep["home"] for rep in played),
                **({"altPositions": p["alt"]} if p["alt"] else {}),
            }
        left = [game for r in self.rounds if r["status"] == "pending" for game in r["games"]]
        next_game = {team: game for game in sorted(left, key=lambda g: -g["date"])  # se queda el más cercano
                     for team in (game["home"], game["away"])}
        return {
            "scoreID": 5,
            "season": {"id": "2027", "rounds": [
                {k: r[k] for k in ("id", "name", "short", "status", "part") if k in r} for r in self.rounds]},
            "activeEvents": [] if self.between_rounds else [{
                "id": self.active["id"], "name": self.active["name"], "short": self.active["short"], "type": "round",
                "status": self.active["status"], "end": self.active["start"] + 4 * DAY,
                "games": self._all_games(self.active, difficulty=self.active["status"] == "pending"),
            }],
            "players": players,
            "teams": {str(t): {"id": t, "name": CLUBS[t - 1], "slug": f"club-{t}", "nextGames": [
                {"id": g["id"], "date": g["date"], "home": {"id": g["home"]}, "away": {"id": g["away"]},
                 "round": {"id": g["round"]}} for g in [next_game.get(t)] if g]}
                for t in self.strength},
        }

    def _round(self, round_id: int) -> dict | None:
        index = next((i for i, r in enumerate(self.rounds) if r["id"] == round_id), None)
        if index is None:
            return None
        r = self.rounds[index]
        out = {"id": r["id"], "name": r["name"], "short": r["short"], "status": r["status"], "scoreID": 5,
               "games": self._all_games(r, full=True)}
        if index + 1 < len(self.rounds):
            after = self.rounds[index + 1]
            out["next"] = {"id": after["id"], "name": after["name"], "games": [
                self._game_json(g, difficulty=after["status"] == "pending") for g in after["games"]]}
        return out

    def _player(self, pid: int) -> dict | None:
        p = self.players.get(pid)
        if p is None:
            return None
        reports: list = []
        for rep in p["reports"]:
            match = {"date": rep["game"]["date"],
                     "round": {"id": rep["round"]["id"], "name": rep["round"]["name"]}}
            reports.append({"match": match, "home": rep["home"], **(
                {"points": rep["points"]} if rep["points"] else {"status": {"status": rep["status"]}})})
        return {"id": pid, "name": p["name"], "position": p["position"], "status": p["status"], "price": p["price"],
                "prices": self._prices(p), "reports": reports}

    def _standings(self, totals: dict[int, int], extra=lambda m: {}) -> list[dict]:
        value = {m: sum(self.players[pid]["price"] for pid, o in self.owner.items() if o == m) for m in self.managers}
        order = sorted(self.managers, key=lambda m: -totals[m])
        return [{"id": m, "name": self.managers[m], "points": totals[m], "position": i, "teamValue": value[m],
                 **extra(m)} for i, m in enumerate(order, start=1)]

    def _league_round(self, round_id: int) -> dict | None:
        if round_id not in self.totals:
            return None

        def lineup(m: int) -> dict:
            put = self.lineups[(round_id, m)]
            return {"lineup": {
                "type": put["type"], "captain": {"id": put["captain"]}, "striker": {"id": put["striker"]},
                "date": 0, "players": put["players"], "discarded": [], "count": True}}

        return {"round": {"id": round_id}, "league": {"id": LEAGUE_ID, "name": "Liga de demostración",
                                                     "standings": self._standings(self.totals[round_id], lineup)}}

    def _user(self, manager: int) -> dict:
        players = [{"id": pid, "owner": dict(self.contract[pid])} for pid, m in self.owner.items() if m == manager]
        out = {"id": manager, "name": self.managers[manager], "players": players}
        if manager == MY_TEAM:
            put = self.my_lineup
            out.update(balance=self.balance[MY_TEAM], offers=[], lineup={
                "type": put["type"], "playersID": put["players"], "reservesID": [],
                "captain": {"id": put["captain"]} if put.get("captain") else None,
                "striker": {"id": put["striker"]} if put.get("striker") else None})
        return out

    def _league(self) -> dict:
        return {"id": LEAGUE_ID, "name": "Liga de demostración", "type": self.league_type, "scoreID": 5,
                "settings": self.settings, "standings": self._standings(
                    self.totals[self._finished()[-1]["id"]], lambda m: {"teamValueInc": (m % 5 - 2) * 87_000})}

    def _get(self, parts: list[str]):
        match parts:
            case ["account"]:
                return {"account": {"id": 1}, "leagues": [{
                    "id": LEAGUE_ID, "name": "Liga de demostración", "scoreID": 5, "type": self.league_type,
                    "user": {"id": MY_TEAM, "name": MY_NAME}}]}
            case ["league"]:
                return self._league()
            case ["user"]:
                return self._user(MY_TEAM)
            case ["user", uid] if int(uid) in self.managers:
                return self._user(int(uid))
            case ["market"]:
                return {"status": {"balance": self.balance[MY_TEAM]}, "sales": [{
                    "price": self.players[s["player"]]["price"], "date": self.market_close - DAY,
                    "until": self.market_close, "player": {"id": s["player"]},
                    "user": {"id": s["user"], "name": self.managers[s["user"]]} if s["user"] else None,
                } for s in self.sales]}
            case ["competitions", "la-liga", "data"]:
                return self._competition()
            case ["rounds", "la-liga", rid]:
                return self._round(int(rid))
            case ["rounds", "league"]:
                return self._league_round(self._finished()[-1]["id"])
            case ["rounds", "league", rid]:
                return self._league_round(int(rid))
            case ["players", "la-liga", pid]:
                return self._player(int(pid))
        return None

    # ------------------------------------------------------------------ #
    # Las escrituras: solo las que manda la app, con su método y sus campos
    # ------------------------------------------------------------------ #
    def _write(self, method: str, parts: list[str], params: dict, body: dict) -> DemoResponse:
        match method, parts:
            case "POST", ["offers"] if {"to", "type", "amount", "requestedPlayers"} <= set(body):
                if body["type"] == "clause":
                    pid = body["requestedPlayers"][0]
                    if self.owner.get(pid) != body["to"] or self.contract[pid]["clause"] != body["amount"]:
                        return DemoResponse(400)
                    self.owner[pid], self.contract[pid]["price"] = MY_TEAM, body["amount"]
                    self.balance[MY_TEAM] -= body["amount"]
                return DemoResponse(200, {"id": len(self.writes), "status": "waiting"})
            case "POST", ["market"] if body.get("type") == "sell" and self.owner.get(body["player"]) == MY_TEAM:
                self.sales.append({"player": body["player"], "user": MY_TEAM})
                return DemoResponse(200, {})
            case "DELETE", ["market"] if params.get("player"):
                self.sales = [s for s in self.sales if (s["player"], s["user"]) != (params["player"], MY_TEAM)]
                return DemoResponse(200, {})
            case "PUT", ["offers", _] if body.get("status") in ("accepted", "rejected"):
                return DemoResponse(200, {})
            case "PUT", ["owners", "player", pid, "clause"] if self.owner.get(int(pid)) == MY_TEAM:
                contract = self.contract[int(pid)]
                extra = body["amount"] - contract.get("invested", 0)
                if extra <= 0 or extra > self.balance[MY_TEAM]:
                    return DemoResponse(400)
                contract.update(invested=body["amount"],
                                clause=contract["clause"] + extra * self.settings["clauseIncrement"])
                self.balance[MY_TEAM] -= extra
                return DemoResponse(200, dict(contract))
            case "PUT", ["user"] if len((body.get("lineup") or {}).get("playersID") or []) == 11:
                put = body["lineup"]
                self.my_lineup = {"type": put["type"], "players": put["playersID"], "captain": put.get("captain"),
                                  "striker": put.get("striker")}
                return DemoResponse(200, {"lineup": {"date": self.now}})
        return DemoResponse(404)

    def request(self, method: str, url: str, params: dict | None = None, json: dict | None = None,
                **_kwargs) -> DemoResponse:
        parts = [part for part in urlparse(url).path.split("/") if part and part not in ("api", "v2")]
        if method == "GET":
            data = self._get(parts)
            return DemoResponse(200, data) if data is not None else DemoResponse(404)
        self.writes.append((method, "/" + "/".join(parts), params, json))
        return self._write(method, parts, params or {}, json or {})

    def get(self, url: str, **kwargs) -> DemoResponse:
        return self.request("GET", url, **kwargs)


def demo_client(api: DemoApi | None = None):
    """Un cliente de verdad conectado a la liga ficticia. No abre ninguna conexión."""
    from core.client import BiwengerClient

    client = BiwengerClient(app_version="632", league_id=str(LEAGUE_ID), team_id=str(MY_TEAM))
    client._token, client._manual_token = "demo", False
    client._session = cast(requests.Session, api or DemoApi())
    return client
