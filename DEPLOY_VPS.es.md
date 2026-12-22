# Dejarlo 24/7 en un servidor

[English](./DEPLOY_VPS.md) · **🌐 Español**

Cómo dejar el agente funcionando en tu propio servidor, empezando en **modo prueba**
(`DRY_RUN=true`): lee tu liga, te escribe por Telegram y guarda el histórico de precios, pero
**no puja ni cambia nada en tu cuenta**.

Todos los comandos se ejecutan **en el servidor, por SSH**, y hace falta Docker con Compose. El
agente va en su propio contenedor, aislado del resto de tus servicios, y no abre ningún puerto:
solo hace peticiones salientes, así que no hay que tocar el firewall.

---

## Paso 1 — Crear el bot de Telegram (una sola vez)

1. En Telegram, habla con **@BotFather** → `/newbot` → dale un nombre. Te dará un **token**
   (algo como `123456789:AAE...`). Guárdalo.
2. Escribe un mensaje cualquiera a tu bot nuevo, para abrir la conversación.
3. Para sacar tu **chat id**, abre en el navegador
   `https://api.telegram.org/bot<TU_TOKEN>/getUpdates` y busca `"chat":{"id":XXXXX`. Ese número es
   tu `TELEGRAM_CHAT_ID`. (Esa URL lleva tu token: no la pegues en ningún sitio.)

El bot solo atiende a ese chat privado: ignora grupos, a cualquier otra persona y los mensajes
editados.

## Paso 2 — Traer el proyecto

```bash
cd /root
git clone https://github.com/miguelmartt/biwenger-agent.git
cd biwenger-agent
```

## Paso 3 — Rellenar el `.env`

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

- `BIWENGER_EMAIL` y `BIWENGER_PASSWORD`, o `BIWENGER_TOKEN` si entras con Google, Facebook o
  Apple (el propio archivo explica cómo sacarlo).
- `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID`, los del paso 1.
- Deja `DRY_RUN=true`. `BIWENGER_LEAGUE_ID` y `BIWENGER_USER_ID` pueden quedarse vacíos: se usa tu
  primera liga.

> El `.env` lleva tu contraseña: se queda en el servidor. No lo subas a git ni lo compartas.

## Paso 4 — Comprobarlo

```bash
docker compose build
docker compose run --rm app python main.py --check
```

Solo lee. Dice si puede entrar en Biwenger y escribirte por Telegram, y qué arreglar si no puede. Si
tienes varias ligas te enseña sus ids: pon la que quieras en `BIWENGER_LEAGUE_ID`.

## Paso 5 — Dejarlo en marcha

```bash
docker compose up -d
docker compose logs -f    # Ctrl+C para salir del log
```

Se levanta solo si falla o si se reinicia el servidor. En Telegram, escribe `/menu` a tu bot.

El contenedor va endurecido (`docker-compose.yml`): corre como el usuario `app` (uid/gid 10001), con
el sistema de archivos de solo lectura (solo escribe en `/data`, el volumen de la base de datos, y en
un `/tmp` en memoria), sin capacidades de root, `no-new-privileges`, 768 MB de memoria como máximo y
128 procesos. Si algún día lo ves reiniciarse por falta de memoria (`docker compose ps`,
`docker stats`), sube `mem_limit`.

## Modo real

Cuando lleve unos días avisándote bien, pon `DRY_RUN=false` en el `.env` y lanza
`docker compose up -d`. Desde entonces, cuando confirmes con un botón lo hace de verdad. Empieza por
algo pequeño y comprueba en Biwenger que ha salido bien.

---

## El día a día

```bash
docker compose logs -f              # seguir el log
docker compose up -d                # aplicar un cambio del .env
docker compose down                 # parar el agente
```

`docker compose restart` no vuelve a leer el `.env`: después de cambiarlo, usa
`docker compose up -d`. Los logs rotan solos: como mucho 3 archivos de 10 MB.

### Actualizar

```bash
cd /root/biwenger-agent
git pull
docker compose build --pull
docker compose up -d
```

`--pull` trae también los arreglos de seguridad de la imagen base, así que merece la pena hacerlo de
vez en cuando aunque no haya versión nueva. La base de datos se pone al día sola al arrancar. El
[changelog](./CHANGELOG.md) dice si una versión necesita algo más.

### Copia de seguridad

El histórico vive en el volumen `biwenger_data`. Esto lo copia bien con el agente en marcha:

```bash
docker compose exec app python -c "import sqlite3; sqlite3.connect('/data/biwenger.db').execute(\"VACUUM INTO '/data/backup.db'\")"
docker compose cp app:/data/backup.db ./biwenger-backup.db
docker compose exec app rm /data/backup.db
chmod 600 biwenger-backup.db
```

Lleva en claro el token de Biwenger que renuevas con `/token`: trata la copia como un secreto. Para
recuperarla:

```bash
docker compose down
docker run --rm --user root -v biwenger-agent_biwenger_data:/data -v "$PWD:/backup:ro" biwenger-agent:latest \
  sh -c 'cp /backup/biwenger-backup.db /data/biwenger.db && chown 10001:10001 /data/biwenger.db && chmod 600 /data/biwenger.db'
docker compose up -d
```

(`docker volume ls` enseña el nombre del volumen, normalmente `biwenger-agent_biwenger_data`.)

## Si algo falla

- **No arranca o no contesta:** `docker compose logs --tail 50` y
  `docker compose run --rm app python main.py --check`.
- **«El token de Biwenger ha caducado» en Telegram:** mándale `/token <token_nuevo>` al bot. El propio
  mensaje dice cómo sacarlo.
- **«Old version» de Biwenger:** el agente lee el número nuevo de la web y sigue solo. Si alguna vez
  no pudiera, ponlo en `BIWENGER_APP_VERSION` (está en la dirección de los archivos de la web:
  `cdn.biwenger.com/app/vXXX/`).
- **No puede usar la base de datos** al actualizar desde una versión anterior a la 1.0.0: mira más
  abajo.

## Si tus logs se han compartido: rota el token del bot

Antes de la 1.0.0, `docker logs` guardaba en claro el token del bot de Telegram (iba dentro de la URL
de algunos errores). Ahora se tapa con `***`, pero si alguna vez has copiado, pegado o subido esos
logs, ese token hay que darlo por perdido:

1. En Telegram, **@BotFather** → `/revoke` → elige tu bot. El token viejo deja de valer y te da uno
   nuevo.
2. Ponlo en `TELEGRAM_BOT_TOKEN` del `.env`.
3. `docker compose up -d --force-recreate`. Recrear el contenedor también borra su log viejo.

Si en esos logs aparece la contraseña o el token de Biwenger, cámbialos también (contraseña nueva en
Biwenger, o un token nuevo con `/token`).

## Actualizar desde una versión anterior a la 1.0.0 (una sola vez)

Aquellas versiones corrían como root y el volumen `biwenger_data` es de root. Ahora el bot corre como
el usuario 10001, así que hay que pasarle el volumen una vez:

```bash
docker compose build
docker compose down
docker volume ls | grep biwenger_data    # normalmente biwenger-agent_biwenger_data
docker run --rm --user root -v biwenger-agent_biwenger_data:/data biwenger-agent:latest \
  sh -c 'chown -R 10001:10001 /data && chmod -R u=rwX,go= /data'
docker compose up -d
```

Si te lo saltas, el bot no puede escribir en la base de datos y lo dice al arrancar. Una instalación
nueva no lo necesita.
