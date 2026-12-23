# Biwenger Agent

![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
[![CI](https://github.com/miguelmartt/biwenger-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/miguelmartt/biwenger-agent/actions/workflows/ci.yml)
![Telegram](https://img.shields.io/badge/Telegram-bot-26A5E4?logo=telegram&logoColor=white)

**🌐 English** · [Español](./README.es.md)

A Telegram bot that helps you run your [Biwenger](https://biwenger.as.com) LaLiga fantasy
team: the best line-up of the gameweek with its captain, bargains and last-minute bids, who
to sell and when, the fixtures ahead, what your rivals are doing and a summary when the
gameweek ends. The bot speaks Spanish.

> **Philosophy:** the agent *recommends*, you *decide*. No real action (buy, bid, pay a
> clause, sell) runs without your explicit confirmation. The two optional automations are
> **off by default**. It starts in test mode (`DRY_RUN=true`), which only simulates write
> actions.

Every confirmation button is **single-use** and **expires after 10 minutes**, and before
acting the agent re-reads the price, clause, owner and balance from Biwenger: if anything
changed since you asked, it does nothing and tells you what changed. Bids go through the
same two-step confirmation (picking a bid level asks before bidding).

[`ARCHITECTURE.md`](./ARCHITECTURE.md) explains how it is built and
[`DEPLOY_VPS.md`](./DEPLOY_VPS.md) how to run it 24/7 on a server.

## Try it in a minute

A made-up league where every command and button works in your console: no Biwenger account,
no Telegram and no network. It ignores your `.env` and saves nothing.

```bash
git clone https://github.com/miguelmartt/biwenger-agent.git && cd biwenger-agent
docker build -t biwenger-agent .
docker run --rm -it biwenger-agent python main.py --demo
```

Or without Docker, with Python 3.12 or newer:

```bash
python -m venv .venv && source .venv/bin/activate   # on Windows: .venv\Scripts\activate
pip install -r requirements.lock
python main.py --demo
```

This is what `/alineacion` answers there:

```
⚽ Alineación para Jornada 17
5-2-3 · 64,3 pts esperados
⭐ Capitán: R. Vaguada · casi nadie más lo tiene
🎯 Ariete: G. Lentisco (+3 si marca)

POR
🟢 E. Páramo · 4,5 · Llanura (fuera)

DEF
🟢 R. Vaguada ⭐ · 6,8 · Llanura (fuera)
🟢 T. Cañada · 6,3 · Llanura (fuera)
🔴 N. Yedra (es medio) · 4,4 · Costa Clara (casa)
...
```

## Install

You need a Biwenger account, a Telegram bot of your own (@BotFather gives you one; step 1 of
[`DEPLOY_VPS.md`](./DEPLOY_VPS.md) shows how to get your chat id) and Docker.

```bash
cp .env.example .env                                 # fill in Biwenger and Telegram
docker compose build
docker compose run --rm app python main.py --check   # is everything right?
docker compose up -d
```

`--check` only reads: it tries your configuration, your Biwenger account and your bot, says
what is wrong and lists your leagues with their ids, in case you have more than one. If you
sign in to Biwenger with Google, Facebook or Apple, `.env.example` explains how to use your
session token instead of a password.

Without Docker it is the same `.env`, then `python main.py --check` and `python main.py`.

## Bot commands

Every morning at 9:00 you get **one report** with what matters already inside: your
position in the league and the gap to the leader, when the gameweek starts, your
budget and squad value, injuries, offers, players worth selling now and the suggested
captain. It comes with just two buttons (line-up and menu). The menu has six buttons
(report, line-up, market, league, gameweek and "more"); navigating edits the same message
instead of piling up new ones.

- `/parte` — the morning report, now.
- `/alineacion` — the best XI your league allows: formations, players out of position, players per club and captain price cap. The **captain** is the one with most expected points, with a small bonus if few others own him (captaining him pays off more for climbing the table), and the **striker** the one most likely to score. In free leagues choosing them costs Biwenger credits, so the agent only tells you who it would pick.
- `/mercado` — bargains, price trends and clauses, with buttons to buy, sell and raise.
- `/liga` — the league table, with the gaps above and below you.
- `/jornada` — the gameweek's matches with kick-off times and which of your players play in each.
- `/menu` — everything with buttons.
- `/equipo` — your squad with prices and trends.
- `/optimizar` — the best move: sell X and buy Z to gain points, **looking at upcoming gameweeks** (rewards players with an easy run ahead).
- `/vender` — sell timing: who to offload NOW because their price has peaked or is dropping, and/or a tough fixture run is coming (with a sell button).
- `/calendario` — difficulty of your team's next 5 gameweeks: easy runs (who to captain or hold) and tough ones (who to rotate or sell before the price drops).
- `/diferenciales` — your strong players that almost nobody else owns (your edge) plus "free gems": strong players that NOBODY owns and are on the free market.
- `/quiniela` — 1X2 forecast of the gameweek, saved to count the hits later.
- `/resumen` — how the last gameweek went: your official points and position, best and worst player, captain, striker, what was expected of your XI and the quiniela hits. It also arrives on its own, once, when Biwenger gives out the points.
- `/resumendiario` — what your rivals did today and who breaks the league rules (see below).
- `/objetivos` — your scheduled auto-bids (sniping).
- `/auto` — enable or disable the automations (see below).
- `/aprendizaje` — how accurate the predictor has been in your league, and whether tuning it helps.
- `/token <value>` — hot-refresh the Biwenger token, without touching the server. The bot deletes your message with the token from the chat once it's stored.
- `/help`.

While your players are on the pitch you also get their goals, own goals, assists, red cards,
missed penalties and injuries.

### Automations with limits (`/auto`)

Two switches, **both off by default**. The agent never acts unless you turn them on:

- **Auto line-up**: sets your best XI once per gameweek, within the 4 hours before the first
  match, and tells you. It follows your league's rules and never spends Biwenger credits: in
  free leagues it leaves the captain and striker you had. If it can't read the rules, it
  touches nothing. You can change the line-up before the deadline.
- **Auto clause-raising**: shields your good players with a low clause by raising it. It
  spends balance without asking each time, so it has limits: at most
  `AUTO_CLAUSE_MAX_PER_DAY` attempts a day (1 by default), only if the whole cost fits in
  your balance minus `BUDGET_SAFETY_MARGIN`, and one attempt per player: if it fails, it
  tells you once and doesn't retry.

Pre-authorized auto-bids (sniping) are tied to the market listing you marked them on: the
agent only bids on that listing, right before it closes, and only if the cap fits in your
balance minus the safety margin. If that market closes, the target expires.

**What has been seen working in a real league:** reading, the reports and, with version
1.0.0, a free-market bid. Every action now sends exactly what Biwenger's web app sends, taken
from its code, but line-ups, clauses and sales have not been watched one by one yet: check the
first one of each in Biwenger.

### Rival digest

Once a day (15:00) the agent sends a **single digest** with all of your rivals'
transfers and sales of the day, instead of one message per move. The first time it just
learns who has whom, without dumping a giant alert.

**Optional league-rule checks.** If you create `config/league_rules.py` (see
`config/league_rules.example.py`; it's gitignored, so your rules stay private),
the agent flags rivals that break your league's agreed rules — clauses below the
required minimum, a captain over a value cap, too many players from the same club —
and who is in the punishment zone, inside that same digest.

## How well does it predict?

Expected points = what the player does when he plays (his season average, pulled towards what
players of that position and price usually score) × the chance that he plays × how hard the
match is. [`tools/backtest.py`](./tools/backtest.py) measures it with matches already played,
using for each gameweek only what was known before it. With 209 LaLiga players and 17
gameweeks of 2026-27:

| Method | Typical error, points per player (RMSE) | Points per gameweek of the XI it picks |
|---|---|---|
| **This version** | **3.14** | **44.3** |
| Season average × share of matches played | 3.25 | 43.6 |
| Version 1.0.0 (last 5 gameweeks) | 3.41 | 42.5 |
| Season average | 3.43 | 41.8 |

So it helps, but don't expect miracles: most of what happens in a single gameweek is luck. And
the measurement has limits: one season, players who have been in LaLiga for years, and no
match difficulty, because Biwenger doesn't keep past values. The formula was tuned with this
same season; choosing its numbers with the first half only and measuring on the second, it
still wins.

The agent also keeps score of itself. It saves what it expected of each player, compares it
with what happened and tries to calibrate itself, but **it only adopts the change if it wins
on gameweeks it had not seen**. `/aprendizaje` (or `python main.py --evaluate`) shows how it is
going, next to what a plain season average would have got.

## Staying up on its own

The unofficial API changes without notice, so the agent is built to survive it:

- **App version.** When Biwenger ships a new app it rejects the old `X-Version` with
  "Old version". The agent reads the new number from biwenger.as.com, keeps using it
  (it's stored in the database) and tells you on Telegram. `BIWENGER_APP_VERSION` in
  `.env` is only the starting value.
- **Gameweeks.** It follows the order of the season, not the round ids. A postponed part
  counts in the gameweek it belongs to, with the line-up you started it with, so that day
  the live alerts are about those players. If your league splits gameweeks, each part goes
  on its own. Biwenger's other options for postponed matches are not told apart.
- **Failure alerts.** If a scheduled job stops working you get one message when it
  breaks and one when it recovers, never one per run. An expired token is a single
  alert for every job.
- **Locked dependencies.** The image installs `requirements.lock`: exact versions, tested
  together and checked against their hashes. Every week the CI looks for known
  vulnerabilities in them.

## Security

- **Only your private chat.** The bot handles messages and button clicks only when they
  come from a private chat whose id, and the sender's id, are `TELEGRAM_CHAT_ID`. It
  ignores groups, other users and edited messages.
- **Nothing replays after a restart.** On startup it drops whatever Telegram queued while
  it was down, stores the update offset before acting on each update, and ignores action
  buttons from messages sent before the process started (navigation buttons still work).
- **No double writes.** The Biwenger client retries reads, but never retries a write (bid,
  clause, sale) that may have reached Biwenger; and it never retries a login rejected with
  a 4xx (wrong password), to avoid locking the account.
- **It never spends Biwenger credits**, which cost real money: in a free league it refuses
  any line-up that would.
- **Test mode unless you say otherwise.** Only a clear "no" in `DRY_RUN` turns on real mode;
  empty or mistyped stays in test mode.
- **Secrets out of the logs.** A logging filter masks the Telegram bot token and the
  Biwenger token and password (including the `/bot<TOKEN>/` URL that `requests` puts in
  its exception messages). Docker logs rotate (3 files of 10 MB).
- **If your logs were ever shared, rotate the bot token** (@BotFather → `/revoke`) and
  recreate the container; see [`DEPLOY_VPS.md`](./DEPLOY_VPS.md). Do the same with the
  Biwenger password or token if they show up in old logs.
- **Hardened container.** Non-root user, read-only filesystem (writes only to `/data` and
  an in-memory `/tmp`), no capabilities, `no-new-privileges`, memory and process limits, and
  no open ports.
- **The Biwenger token is as good as your password**, and the ones we have seen carry no
  expiry date. The one renewed with `/token` is stored in the SQLite database in plain text:
  the file is owner-only (0600) and any backup of it is a secret.

## About the Biwenger API

Biwenger has **no** public API, so the client is built by reading what the web app does
(headers, payloads), also drawing on community projects like
[pablopb3/biwenger-api](https://github.com/pablopb3/biwenger-api) and
[biwenger-java-api](https://github.com/jbujalance/biwenger-java-api). It only covers LaLiga.

All HTTP access is in `core/`, so that a change in the API is fixed in one place:
`session.py` (login, headers, retries), `competition.py` (LaLiga and the gameweeks),
`client.py` (your team, the market and every write) and `parsers.py` (JSON to models).
`tests/test_contract.py` runs them against anonymized responses saved in `tests/fixtures/`:
if something breaks, compare those files with what your browser shows (devtools, Network tab).

One trap if you are building your own: the per-player `points` of
`rounds/la-liga/{id}` change on every request. The good ones come from the player's detail
(`reports`) and, for each manager, from the league's official table.

## Code and development

- `core/` — Biwenger client, league rules, data models and the logic shared by the bot and the scheduled jobs (`core/services/`).
- `lineup/` — points prediction and the line-up solver (PuLP with HiGHS).
- `bidding/` — bid levels and the auto-bid at market close.
- `economy/` — price trends and buy/sell suggestions.
- `quiniela/`, `live/`, `compliance/`, `learning/` — 1X2 forecast, live alerts, league-rule checks and self-evaluation.
- `bot/` — Telegram: commands, views, confirmations and polling.
- `scheduler/` — the periodic jobs (APScheduler) and the failure alerts.
- `data/` — the SQLite database (SQLAlchemy).
- `demo/` — the made-up league; the tests use it too.
- `tools/` — the predictor measurement.

```bash
pip install -r requirements.lock
pip install -r requirements-dev.txt
python -m pytest && ruff check . && mypy
```

The tests always use an in-memory database and blank credentials (`tests/conftest.py`), so
they can't touch your real ones. The image doesn't ship them; to run them inside it, mount them:

```bash
docker build -t biwenger-agent:test .
docker run --rm --user root -v "$PWD/tests:/app/tests:ro" biwenger-agent:test \
  sh -c "pip install -q pytest==9.2.0 && python -m pytest -q"
```

## Important notice

Automating your account may conflict with Biwenger's terms of use. The real risk
is an account ban, not a legal one, but:

- Start in **test mode** (`DRY_RUN=true`) until you trust the logic.
- Don't make it poll more. Biwenger limits the requests of each account (to 500, when we reached
  the limit in December 2026) and past that it refuses them for hours. The agent reads players and
  matches without your account, as Biwenger's web app does, and uses it only for your league: about
  210 requests on a day with matches, in a league of 13. If Biwenger says stop, it stops until the
  time it is given, and tells you.

This is a personal, educational tool, unaffiliated with Biwenger or AS.
"Biwenger" is a trademark of its respective owners.

## License

[MIT](./LICENSE) © 2026 VerticeDev. Use it, modify it and share it freely;
attribution appreciated. No warranty (see the license).
