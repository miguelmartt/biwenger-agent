# Architecture

**🌐 English** · [Español](./ARCHITECTURE.es.md)

One Python process with two threads: the scheduler, which runs the periodic jobs, and the
Telegram loop, which answers your messages and buttons. Both use the same logic and the same
kind of Biwenger client. It only makes outgoing requests, so there are no open ports.

```
                        main.py
             ┌─────────────┴─────────────┐
     scheduler/jobs.py            bot/polling.py  ◄────►  Telegram
             └─────────────┬─────────────┘
                    core/services/            line-up, market, rivals, gameweek…
             ┌─────────────┼─────────────┐
      lineup/ bidding/     │       learning/ quiniela/
      economy/ live/       │       compliance/
                           │
                    core/client.py   ◄────►   Biwenger
                           │
                      data/db.py              SQLite
```

Everything that talks to Biwenger is in `core/`; the rest is plain logic that knows nothing
about HTTP. The code, its comments and the bot's messages are in Spanish.

## Modules

### `core/` — Biwenger and the shared logic

- `session.py`: login (email and password, or the session token), headers, the app version and
  the retries. Reads are retried; a write only if the connection failed before anything was sent.
  Players, gameweeks and matches are read from Biwenger's public server, without your account. If
  Biwenger says the account has made too many requests, nothing else is asked with it until the time
  it gives, which is saved in the database.
- `competition.py`: LaLiga and the gameweeks, read-only: the order of the season, postponed
  parts, matches, live events, each player's points and the official table of each gameweek.
- `client.py`: your team, the market, your rivals and **every write**. They all go through one
  function, which in test mode only logs what it would send.
- `parsers.py` and `models.py`: from Biwenger's JSON to dataclasses.
- `rules.py`: your league's settings that change what the agent can do (captain and striker,
  formations, players per club, scoring system, clauses, postponed parts). If they can't be read
  it uses careful defaults, good for advice but not for any automation.
- `services/`: what the bot and the jobs offer, one module per topic: `squad`, `lineup`,
  `market`, `rivals`, `rounds` and `fixtures`.
- `redact.py`: masks tokens and passwords in every log. `doctor.py`: `--check`.

### `lineup/` — points and line-up

- `predictor.py`: expected points = what the player does when he plays × chance of playing ×
  difficulty of the match × calibration. The README tells how accurate it is.
- `optimizer.py`: one integer linear programme (PuLP, solved by HiGHS inside the process) that
  decides everything at once: the formation, who plays and in which line, the captain and the
  striker, under your league's rules. An empty slot costs 4 points, so with too few players it
  picks an injured one before leaving a hole.

### `bidding/` — bids

- `valuation.py`: the bid levels (the market minimum, 15 % and 35 % above), never over your
  balance minus the safety margin.
- `sniper.py`: the auto-bids you have authorized. It runs every minute and bids in the last 90
  seconds, only on the listing you marked and after re-reading your balance.

### The rest

- `economy/`: price trends, bargains and sell suggestions.
- `quiniela/`: 1X2 forecast. `live/`: alerts while your players are on the pitch.
- `compliance/`: your league's own rules (`config/league_rules.py`) and the punishment zone.
- `learning/tuner.py`: measures the predictor against what happened and calibrates it only if it
  wins on gameweeks it had not seen.
- `demo/`: a made-up league that answers like Biwenger, with the same JSON. It is what `--demo`
  uses, and many of the tests.

## An action that spends money, step by step

1. A list (`/mercado`, `/vender`…) carries buttons that only *ask*: they do nothing by themselves.
2. When you press one, the action is saved in the database (`PendingAction`) with the price,
   clause and owner you are looking at, and the bot asks you to confirm. The confirm button only
   carries the id of that action.
3. When you confirm, the action is marked as used atomically: a double click or a repeated update
   can't run it twice. After 10 minutes it is no longer valid.
4. Price, listing, clause, owner and balance are read again from Biwenger. If anything changed,
   nothing is done and you are told what changed.
5. Only then is it sent to Biwenger, once. In test mode, it is only simulated.

`bot/polling.py` only listens to your private chat, drops what Telegram queued while the bot was
down and saves the position before acting, so a restart repeats nothing.

## Scheduled jobs

Spanish time. All of them are in `scheduler/jobs.py`; `scheduler/health.py` sends one message when
one breaks and another when it recovers.

| Job | When | What it does |
|---|---|---|
| `sync_state` | every 30 minutes | Prices and points of the day, new injuries, bargains and, if it is on, auto clause-raising |
| `daily_report` | 9:00 | The morning report |
| `token_health` | 8:00 | Checks that the session is still valid |
| `rival_digest` | 15:00 | The rivals' digest |
| `daily_analysis` | every 3 hours | Rivals' moves, league rules and punishment zone, ready for `/resumendiario` |
| `live_tracking` | every 5 minutes | Goals, assists, red cards… only while there is a match on |
| `save_predictions` | every hour | Predictions and 1X2 forecast, only in the 24 hours before the gameweek |
| `postmatch` | 10:00, 14:00 and 20:00 | The gameweek summary, once, when the points are official |
| `learning` | 5:15 | Real points of what was predicted, and calibration if it improves |
| `sniper` | every minute | Auto-bids; it asks Biwenger nothing until one is about to close |
| `auto_lineup` | every 20 minutes | If it is on, sets the line-up in the 4 hours before the first match |

## Data

A SQLite file (`/data/biwenger.db` with Docker) through SQLAlchemy: one price and points snapshot
per player and day, the predictions and their real points, the pending actions, the auto-bid
targets, the last known squad of each rival, what has already been notified and a few settings,
among them the token renewed with `/token`. New tables and columns are added on start: there are
no migrations to run.

## When Biwenger changes something

1. `python main.py --check` says whether it is the login, the league or Telegram.
2. `tests/fixtures/` has a real answer of each kind, trimmed and anonymized, and
   `tests/test_contract.py` says what the agent expects from them. Compare them with what your
   browser receives.
3. The fix goes in `core/session.py`, `core/competition.py`, `core/client.py` or
   `core/parsers.py`, and in `demo/api.py` if the shape has changed.
