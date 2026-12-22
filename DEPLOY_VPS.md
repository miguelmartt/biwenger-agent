# Running it 24/7 on a server

**🌐 English** · [Español](./DEPLOY_VPS.es.md)

How to leave the agent running on your own server, starting in **test mode**
(`DRY_RUN=true`): it reads your league, writes to you on Telegram and keeps the price
history, but **it doesn't bid or change anything in your account**.

Every command runs **on the server, over SSH**, and you need Docker with Compose. The agent
lives in its own container, away from the rest of your services, and opens no ports: it only
makes outgoing requests, so there is nothing to change in the firewall.

---

## Step 1 — Create the Telegram bot (only once)

1. In Telegram, talk to **@BotFather** → `/newbot` → give it a name. You get a **token**
   (something like `123456789:AAE...`). Keep it.
2. Send any message to your new bot, to open the conversation.
3. To find your **chat id**, open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in the
   browser and look for `"chat":{"id":XXXXX`. That number is your `TELEGRAM_CHAT_ID`. (That URL
   carries your token: don't paste it anywhere.)

The bot only listens to that private chat: it ignores groups, everybody else and edited
messages.

## Step 2 — Get the project

```bash
cd /root
git clone https://github.com/miguelmartt/biwenger-agent.git
cd biwenger-agent
```

## Step 3 — Fill in the `.env`

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

- `BIWENGER_EMAIL` and `BIWENGER_PASSWORD`, or `BIWENGER_TOKEN` if you sign in with Google,
  Facebook or Apple (the file explains how to get it).
- `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, from step 1.
- Leave `DRY_RUN=true`. `BIWENGER_LEAGUE_ID` and `BIWENGER_USER_ID` can stay empty: your first
  league is used.

> The `.env` holds your password: it stays on the server. Don't commit it or share it.

## Step 4 — Check it

```bash
docker compose build
docker compose run --rm app python main.py --check
```

It only reads. It says whether it can sign in to Biwenger and write to you on Telegram, and
what to fix if it can't. If you have several leagues it lists their ids: put the one you want in
`BIWENGER_LEAGUE_ID`.

## Step 5 — Leave it running

```bash
docker compose up -d
docker compose logs -f    # Ctrl+C to leave the log
```

It restarts by itself after a failure or a server reboot. In Telegram, write `/menu` to your bot.

The container is hardened (`docker-compose.yml`): it runs as the user `app` (uid/gid 10001) with a
read-only filesystem (it only writes to `/data`, the database volume, and to an in-memory `/tmp`),
no root capabilities, `no-new-privileges`, 768 MB of memory at most and 128 processes. If you ever
see it restart because of memory (`docker compose ps`, `docker stats`), raise `mem_limit`.

## Real mode

When it has been advising you well for a few days, set `DRY_RUN=false` in the `.env` and run
`docker compose up -d`. From then on, when you confirm with a button it does it for real. Start
with something small and check in Biwenger that it is right.

---

## Day to day

```bash
docker compose logs -f              # follow the log
docker compose up -d                # apply a change in the .env
docker compose down                 # stop the agent
```

`docker compose restart` doesn't read the `.env` again: after changing it, use
`docker compose up -d`. The logs rotate by themselves: 3 files of 10 MB at most.

### Update

```bash
cd /root/biwenger-agent
git pull
docker compose build --pull
docker compose up -d
```

`--pull` also brings the security fixes of the base image, so it is worth doing now and then even
if there is no new version. The database updates itself on start. The
[changelog](./CHANGELOG.md) says if a version needs anything else.

### Backup

The history lives in the `biwenger_data` volume. This copies it safely while the agent is running:

```bash
docker compose exec app python -c "import sqlite3; sqlite3.connect('/data/biwenger.db').execute(\"VACUUM INTO '/data/backup.db'\")"
docker compose cp app:/data/backup.db ./biwenger-backup.db
docker compose exec app rm /data/backup.db
chmod 600 biwenger-backup.db
```

It holds in plain text the Biwenger token you renew with `/token`: treat the copy as a secret. To
restore it:

```bash
docker compose down
docker run --rm --user root -v biwenger-agent_biwenger_data:/data -v "$PWD:/backup:ro" biwenger-agent:latest \
  sh -c 'cp /backup/biwenger-backup.db /data/biwenger.db && chown 10001:10001 /data/biwenger.db && chmod 600 /data/biwenger.db'
docker compose up -d
```

(`docker volume ls` shows the name of the volume, usually `biwenger-agent_biwenger_data`.)

## If something fails

- **It doesn't start, or doesn't answer:** `docker compose logs --tail 50` and
  `docker compose run --rm app python main.py --check`.
- **"Your Biwenger token has expired" on Telegram:** send `/token <new_token>` to the bot. The
  message itself says how to get it.
- **"Old version" from Biwenger:** the agent reads the new number from the web and carries on. If it
  ever can't, put it in `BIWENGER_APP_VERSION` (it's in the address of the web's files:
  `cdn.biwenger.com/app/vXXX/`).
- **It can't use the database** when updating from a version older than 1.0.0: see below.

## If your logs were ever shared: rotate the bot token

Before 1.0.0, `docker logs` kept the Telegram bot token in plain text (it was inside the URL of some
errors). Now it is masked with `***`, but if you ever copied, pasted or uploaded those logs, that
token is lost:

1. In Telegram, **@BotFather** → `/revoke` → choose your bot. The old token stops working and you get
   a new one.
2. Put it in `TELEGRAM_BOT_TOKEN` in the `.env`.
3. `docker compose up -d --force-recreate`. Recreating the container also deletes its old log.

If the Biwenger password or token show up in those logs, change them too (new password in Biwenger,
or a new token with `/token`).

## Updating from a version older than 1.0.0 (only once)

Those versions ran as root and the `biwenger_data` volume belongs to root. The bot now runs as user
10001, so the volume has to change hands once:

```bash
docker compose build
docker compose down
docker volume ls | grep biwenger_data    # usually biwenger-agent_biwenger_data
docker run --rm --user root -v biwenger-agent_biwenger_data:/data biwenger-agent:latest \
  sh -c 'chown -R 10001:10001 /data && chmod -R u=rwX,go= /data'
docker compose up -d
```

If you skip it, the bot can't write to the database and says so when it starts. A new install
doesn't need it.
