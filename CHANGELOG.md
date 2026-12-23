# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.1.3] - 2026-12-23

Biwenger can play a gameweek in several parts, weeks apart. The later ones score with the line-up that
started it (seen in a real league, in the three parts of gameweek 6 of 2026-27), and the agent already
counted them that way. What it got wrong was the day a later part is played.

### Fixed
- **A postponed part is no longer mixed up with the matches already played.** Biwenger sends the matches of
  every part together. Goals scored weeks before came up as live, and the gameweek was "in play" days
  before that part started.
- **On the day of a postponed part, the live alerts follow the line-up that scores**, not your squad of
  today. `/jornada` shows those players and, like the daily report, says which line-up counts.
- With a long postponed part coming, `/alineacion` knows the gameweek your line-up is for. It lost it when
  that part had five matches or more.
- `/calendario` and `/optimizar` take each team's matches by date. In a gameweek in two parts, a match two
  months away could come before next week's.
- In leagues that split gameweeks, the automatic line-up also acts in the postponed part, and the players
  whose team plays in it go first.
- The summary counts the quiniela hits of every part of the gameweek.

## [1.1.2] - 2026-12-22

### Fixed
- **As soon as a gameweek is over, the bot knows which one comes next.** Biwenger leaves none active until
  it activates the next one, and meanwhile `/jornada` and the daily report said there was no gameweek in
  sight. The predictions and the automatic line-up no longer depend on when Biwenger does it either.
- While Biwenger refuses requests, the log keeps one line instead of an error trace for every job.

## [1.1.1] - 2026-12-22

Biwenger limits how many requests an account can make, and past that it refuses them for hours. The
agent went over that number on a day with matches. Now it asks for a fraction, and stops when told to.

### Fixed
- **Far fewer requests with your account.** Players, gameweeks and matches are read without it, from the
  public server Biwenger's own web app uses. Your rivals' squads are read every three hours instead of
  every half hour, and following a match no longer reads your squad each time. In a made-up league of 13
  managers, a Saturday with matches goes from more than 1,200 requests to about 210.
- **A pending auto-bid no longer reads the market every minute for hours**, which could use up the limit
  before the market closed. It looks right before the closing time. With one pending, that same Saturday
  went over 2,400 requests; now it stays at about 210.
- **When Biwenger says "too many requests", the agent stops until the time Biwenger gives**, also after a
  restart. It used to insist, and that pushes the time back. You get one message when it happens and
  another when it is over, instead of one per job.

## [1.1.0] - 2026-12-22

A demo anyone can try in a minute, a points predictor that is measured and beats the previous
one, and the repair of what was failing in a real league: the gameweek summary and the learning.

### Added
- **Demo mode.** `python main.py --demo` opens a made-up league in your console, with the same
  commands and buttons as Telegram. No Biwenger account, no bot and no network.
- **Install check.** `python main.py --check` tries your configuration, Biwenger and Telegram
  without changing anything, says what is wrong and lists your leagues with their ids.
- **Your league's rules.** The line-up now follows them: formations, players out of position,
  players per club and the captain's price cap. It also picks the **striker**. In free leagues,
  where the captain and the striker cost Biwenger credits, it only tells you who it would pick.
- **Fuller gameweek summary**: your official points and position, the captain, the striker, who
  didn't play, what was expected of your XI and the quiniela hits.
- **The predictor says how accurate it is.** `/aprendizaje` and `python main.py --evaluate` compare
  it with a plain season average in your own league, and `tools/backtest.py` measures it with past
  matches.
- `ARCHITECTURE.md` and `DEPLOY_VPS.md` in English, with a tested way to back up the database.
- Contract tests with anonymized Biwenger responses. In the CI, linter (ruff), types (mypy), Python
  3.14 and a weekly check of the dependencies for known vulnerabilities.

### Fixed
- **The gameweek summary failed every week** with `unhashable type: 'dict'`, since Biwenger sends the
  captain as an object. It now arrives once per gameweek, as soon as the points are official, and not
  only on Mondays.
- **The predictor never learned**: its predictions never got their real points. They are filled in
  every night, and midweek gameweeks count too.
- **Every action now sends exactly what Biwenger's web app sends.** Raising a clause, putting a player
  up for sale, withdrawing him, accepting an offer and setting the line-up were sent differently.
  Raising a clause also shows what it costs and checks it again before spending.
- Player points come from the player's detail and yours from the official table. The ones of
  Biwenger's round endpoint change on every request.
- Gameweeks follow the order of the season, not their ids, and a postponed part counts in the
  gameweek it belongs to.
- With too few players available there was no line-up at all; now it picks the best one possible and
  says how many are missing.
- Once a gameweek has started, the line-up and the quiniela are for the next one. They kept the name of
  the one being played, and the quiniela was a draw in every match.
- Clauses that can't be paid yet are not suggested, and a market listing that has just closed gets no
  bid. An auto-bid whose answer was lost counts as spent, because it may have arrived.
- Telegram: messages that never left are sent again, the digest is only cleared once it has arrived,
  long messages are split without breaking their format, and short outages no longer fill the log.
- When Biwenger rejects something, the bot tells you the reason Biwenger gives. A missing account, a
  network failure or an unusable database are explained in plain words too.
- `.env.example` works without Docker too: it pointed to a folder that only exists in the container.

### Changed
- **New points prediction**: the whole season instead of the last five gameweeks, pulled towards what
  players of that position and price usually score, times the chance of playing. With 209 players and 17
  gameweeks, its typical error goes from 3.41 to 3.14 points per player and the XI it picks scores 44.3
  points per gameweek instead of 42.5. The [README](README.md#how-well-does-it-predict) tells how it is
  measured and its limits.
- The predictor only calibrates itself if that wins on gameweeks it had not seen.
- Bargains and clauses to pay leave out players who barely play, and the bargain alert has a new
  threshold: about as many alerts as before, for players who then scored 3.0 points per match
  instead of 1.8 in the same data.
- The line-up solver is **HiGHS** (`highspy`, through `PuLP[highs]`) instead of the CBC binary bundled
  with PuLP, which is deprecated and goes away in PuLP 4.0. It solves inside the process, with no
  external binary or temporary files.
- `core/client.py` and `core/services.py` are split by responsibility.
- Far fewer requests to Biwenger: each player's price history is asked for once a day, and if it answers
  "too many requests" the agent stops asking instead of insisting. It also saves one price snapshot per
  player and day instead of one every half hour.
- `pandas` and `pydantic` are gone: nothing used them. The image goes from 488 to 377 MB.
- The container stops at once (`init: true` in `docker-compose.yml`).

### Security
- `certifi` and `urllib3` updated: the versions in use had four known vulnerabilities, one of them
  critical.
- `requirements.lock` carries the hash of every package, and the image installs nothing else.
- The agent never spends Biwenger **credits**, which cost real money: it refuses any line-up that would.
- An empty or mistyped `DRY_RUN` stays in test mode. It used to turn real mode on.
- Tokens and passwords are also masked in the error messages the bot sends you.

### Upgrading from 1.0.0
- `git pull && docker compose build --pull && docker compose up -d`. The database updates itself on
  start and your `.env` stays as it is.
- If you had auto clause-raising on, it is switched off with a notice: it now does spend your balance, so
  turn it on again in `/auto` if you want it.
- The new predictor starts counting from zero. It needs six gameweeks to decide whether to calibrate
  itself.
- Real mode now needs an explicit `DRY_RUN=false`.

## [1.0.0] - 2026-10-31

First versioned release: everything the agent runs today, after a security review of every path
that spends money or handles secrets. The Docker image runs Python 3.12.

### Security
- **Money actions are single-use, expire and are re-checked.** A button carries only the id of a
  stored pending action, which is claimed atomically before it runs (a double click or a replayed
  update can't run it twice), expires after 10 minutes and re-reads price, listing, clause, owner
  and balance from Biwenger first: if anything changed, it does nothing and says what.
- **Bids need an explicit confirmation**, and the bid selector refuses when the balance can't be
  read or doesn't reach the market minimum once the safety margin is taken off.
- **Private chat only.** Messages and clicks are handled only from your private chat with the bot
  (`TELEGRAM_CHAT_ID`). The backlog is dropped on startup and the offset is saved before acting, so
  a crash can't replay an action. `/token` deletes your message once the token is stored.
- **No double writes to Biwenger.** Reads are retried on network errors, timeouts and 5xx/429;
  writes only when the connection failed before anything was sent. A wrong password is not retried.
- **Spending caps.** The sniper and auto clause-raising check the balance minus
  `BUDGET_SAFETY_MARGIN` right before spending; auto clause-raising tries at most
  `AUTO_CLAUSE_MAX_PER_DAY` times a day (default 1).
- **Secrets out of the logs.** A logging filter masks the bot token, the Biwenger password and
  token and anything shaped like a secret; Telegram failures are logged as type and HTTP status
  only. Docker log rotation (10 MB × 3).
- **Hardened container.** Non-root user (uid/gid 10001), read-only root filesystem with a tmpfs on
  `/tmp`, `no-new-privileges`, no capabilities, memory and process limits. The image installs
  `requirements.lock` and leaves out `.env*`, the database, `.venv` and the tests.
- **The SQLite file is owner-only** (`0600`, `umask 077`): it stores the Biwenger session token.
- The tests always run on an in-memory database, with blank credentials and `DRY_RUN=true`.

### Added
- Morning report at 9:00: league position and gaps, gameweek start, budget and squad value,
  injuries, offers, urgent sells and the suggested captain.
- A six-button menu that edits the same message, and HTML messages: lineup with rival difficulty
  and kick-off time, squad with prices and trends, league table, fixtures.
- Commands `/parte`, `/liga` and `/jornada`.
- One alert when a scheduled job breaks and one when it recovers; an expired token is a single
  alert for every job.
- Live alerts for goals, assists, red cards, own goals, missed penalties and injuries.
- League rules: the clause check can be turned off and only flags big gaps (`CLAUSE_MIN_GAP`,
  `CLAUSE_MAX_PER_MANAGER`); the daily digest shows the 15 worst infractions.
- CI on GitHub Actions: the tests on Python 3.12 with `requirements.lock`, and the image built with
  the tests run inside it.

### Fixed
- Follows Biwenger's app version: on "Old version" it reads the new `X-Version`, retries once and
  stores it.
- The current gameweek comes from the competition's active events, so live tracking, the quiniela
  and the saved predictions no longer look at a finished or postponed round, and the predictor gets
  match difficulty back.
- Live tracking reads the events from the round, where Biwenger moved them, and maps event types
  correctly (5 is a substitution, not a red card).
- Telegram messages over 4000 characters are split.

### Changed
- `.env.example` starts with `DRY_RUN=true`, as the README promises.

### Upgrading from an earlier install
- Chown the `biwenger_data` volume to `10001:10001` once before starting the new image (exact
  command in [DEPLOY_VPS.md](DEPLOY_VPS.md)).
- Buttons of old messages, with the amount inside, do nothing; auto-bid targets without the close
  time of their listing are dropped with a notice.
- If the logs were ever shared, rotate the bot token ([DEPLOY_VPS.md](DEPLOY_VPS.md)).

## [0.1.0] - 2026-08-14

First public release (MIT, README in English and Spanish).

- Biwenger client, optimal-lineup solver (PuLP) with a smart captain, ideal and maximum bids with
  sniping at market close, price trends and buy/sell suggestions.
- Telegram bot: one daily message with buttons, and commands for the lineup, market, transfers, sell
  timing, fixture difficulty, differentials, quiniela, gameweek summary, auto-bids and `/token`.
- Two automations, both off by default: auto-lineup and auto clause-raising.
- Rival spy: one daily digest of your rivals' moves.
- A points predictor that calibrates itself.
- Daily summary and a detector of league-rule infractions (added on 2026-08-15).

[Unreleased]: https://github.com/miguelmartt/biwenger-agent/compare/v1.1.2...HEAD
[1.1.2]: https://github.com/miguelmartt/biwenger-agent/releases/tag/v1.1.2
[1.1.1]: https://github.com/miguelmartt/biwenger-agent/releases/tag/v1.1.1
[1.1.0]: https://github.com/miguelmartt/biwenger-agent/releases/tag/v1.1.0
[1.0.0]: https://github.com/miguelmartt/biwenger-agent/releases/tag/v1.0.0
