# Biwenger Agent

![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?logo=python&logoColor=white)
![Docker](https://img.shields.io/badge/Docker-ready-2496ED?logo=docker&logoColor=white)
[![CI](https://github.com/miguelmartt/biwenger-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/miguelmartt/biwenger-agent/actions/workflows/ci.yml)
![Telegram](https://img.shields.io/badge/Telegram-bot-26A5E4?logo=telegram&logoColor=white)

[English](./README.md) · **🌐 Español**

Un bot de Telegram que te ayuda a llevar tu equipo de [Biwenger](https://biwenger.as.com) en
LaLiga: el mejor once de la jornada con su capitán, chollos y pujas de última hora, a quién
vender y cuándo, el calendario que viene, qué hacen tus rivales y un resumen cuando acaba la
jornada.

> **Filosofía:** el agente *recomienda*, tú *decides*. Ninguna acción real (fichar,
> pujar, pagar una cláusula, vender) se ejecuta sin tu confirmación explícita. Las dos
> automatizaciones opcionales están **apagadas por defecto**. Arranca en modo prueba
> (`DRY_RUN=true`), que solo simula las acciones de escritura.

Cada botón de confirmar vale **una sola vez** y **caduca a los 10 minutos**, y antes de
actuar el agente vuelve a leer de Biwenger el precio, la cláusula, el dueño y el saldo: si
algo ha cambiado desde que lo pediste, no hace nada y te dice qué ha cambiado. Las pujas
pasan por la misma doble confirmación (elegir un nivel de puja pregunta antes de pujar).

[`ARCHITECTURE.es.md`](./ARCHITECTURE.es.md) explica cómo está hecho y
[`DEPLOY_VPS.es.md`](./DEPLOY_VPS.es.md) cómo dejarlo 24/7 en un servidor.

## Pruébalo en un minuto

Una liga inventada en la que todos los comandos y botones funcionan en tu consola: sin cuenta
de Biwenger, sin Telegram y sin conexión. No hace caso a tu `.env` y no guarda nada.

```bash
git clone https://github.com/miguelmartt/biwenger-agent.git && cd biwenger-agent
docker build -t biwenger-agent .
docker run --rm -it biwenger-agent python main.py --demo
```

O sin Docker, con Python 3.12 o posterior:

```bash
python -m venv .venv && source .venv/bin/activate   # en Windows: .venv\Scripts\activate
pip install -r requirements.lock
python main.py --demo
```

Esto es lo que contesta allí `/alineacion`:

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

## Instalación

Necesitas una cuenta de Biwenger, un bot de Telegram tuyo (te lo da @BotFather; el paso 1 de
[`DEPLOY_VPS.es.md`](./DEPLOY_VPS.es.md) explica cómo sacar tu chat id) y Docker.

```bash
cp .env.example .env                                 # rellena Biwenger y Telegram
docker compose build
docker compose run --rm app python main.py --check   # ¿está todo bien?
docker compose up -d
```

`--check` solo lee: prueba tu configuración, tu cuenta de Biwenger y tu bot, dice qué falla y
enseña tus ligas con sus ids, por si tienes más de una. Si entras en Biwenger con Google,
Facebook o Apple, `.env.example` explica cómo usar tu token de sesión en vez de una contraseña.

Sin Docker es el mismo `.env`, y luego `python main.py --check` y `python main.py`.

## Comandos del bot

Cada mañana a las 9:00 llega **un parte** con lo importante ya dentro: tu puesto en la
liga y la distancia al líder, cuándo empieza la jornada, tu saldo y el valor de la
plantilla, lesiones, ofertas, a quién conviene vender ya y el capitán sugerido. Trae
solo dos botones (alineación y menú). El menú tiene seis (parte, alineación, mercado,
liga, jornada y «más»), y al navegar se edita el mismo mensaje en vez de amontonar otros.

- `/parte` — el parte del día, ahora.
- `/alineacion` — el mejor once que permite tu liga: formaciones, jugadores fuera de su posición, máximo por club y tope de precio del capitán. El **capitán** es quien más puntos se espera que haga, con un pequeño bonus si pocos más lo tienen (capitanearlo renta más para subir puestos), y el **ariete** quien más probable es que marque. En las ligas gratuitas elegirlos cuesta créditos de Biwenger, así que el agente solo te dice a quién pondría.
- `/mercado` — chollos, tendencias de precio y cláusulas, con botones para fichar, vender y subir la cláusula.
- `/liga` — la clasificación, con la distancia a los de arriba y abajo.
- `/jornada` — los partidos con su hora y qué jugadores tuyos juegan en cada uno.
- `/menu` — todo con botones.
- `/equipo` — tu plantilla con precios y tendencias.
- `/optimizar` — la mejor jugada: vende X y ficha Z para subir puntos, **mirando las próximas jornadas** (premia a quien tiene calendario fácil por delante).
- `/vender` — timing de ventas: a quién soltar YA porque su precio ha hecho techo o baja, y/o le viene una racha de calendario dura (con botón de vender).
- `/calendario` — dificultad de las próximas 5 jornadas de tu equipo: rachas fáciles (a quién capitanear o mantener) y duras (a quién rotar o vender antes de que baje).
- `/diferenciales` — tus jugadores buenos que casi nadie más tiene en la liga (tu ventaja) y «gemas libres»: jugadores buenos que NADIE tiene y están en el mercado libre.
- `/quiniela` — pronóstico 1X2 de la jornada, que se guarda para contar luego los aciertos.
- `/resumen` — cómo fue la última jornada: tus puntos oficiales y tu puesto, el mejor y el peor, el capitán, el ariete, lo que se esperaba de tu once y los aciertos de la quiniela. También llega solo, una vez, cuando Biwenger reparte los puntos.
- `/resumendiario` — qué han hecho hoy tus rivales y quién incumple el reglamento (ver abajo).
- `/objetivos` — tus auto-pujas (sniping) programadas.
- `/auto` — activa o desactiva las automatizaciones (ver abajo).
- `/aprendizaje` — cuánto ha acertado el predictor en tu liga y si ajustarlo sirve de algo.
- `/token <valor>` — renueva el token de Biwenger en caliente, sin tocar el servidor. En cuanto lo guarda, el bot borra del chat tu mensaje con el token.
- `/help`.

Mientras juegan los tuyos te llegan también sus goles, goles en propia, asistencias, rojas,
penaltis fallados y lesiones.

### Automatizaciones con límites (`/auto`)

Dos interruptores, **ambos apagados por defecto**. El agente nunca actúa sin que
los enciendas tú:

- **Alineación automática**: pone tu mejor once una vez por jornada, en las 4 horas antes del
  primer partido, y te lo cuenta. Sigue las reglas de tu liga y nunca gasta créditos de
  Biwenger: en las ligas gratuitas deja el capitán y el ariete que tuvieras. Si no puede leer
  las reglas, no toca nada. Puedes cambiar la alineación antes del cierre.
- **Subir cláusula automática**: blinda a tus jugadores buenos con la cláusula baja subiéndola.
  Gasta saldo sin preguntarte cada vez, así que va con límites: como mucho
  `AUTO_CLAUSE_MAX_PER_DAY` intentos al día (1 por defecto), solo si lo que cuesta cabe entero
  en tu saldo menos `BUDGET_SAFETY_MARGIN`, y un intento por jugador: si falla, te avisa una
  vez y no lo reintenta.

Las auto-pujas pre-autorizadas (sniping) quedan atadas al anuncio del mercado en que las
marcaste: el agente solo puja en ese anuncio, justo antes del cierre, y solo si el tope
cabe en tu saldo menos el colchón. Si ese mercado cierra, el objetivo caduca.

**Lo que se ha visto funcionar en una liga real:** leer, los informes y, con la versión 1.0.0,
una puja en el mercado libre. Cada acción manda ahora exactamente lo mismo que la web de
Biwenger, sacado de su código, pero las alineaciones, las cláusulas y las ventas aún no se han
visto una a una: comprueba en Biwenger la primera de cada tipo.

### Resumen de rivales

Una vez al día (15:00) el agente te manda un **único resumen** con todos los fichajes y
ventas de tus rivales de ese día, en vez de un mensaje por movimiento. La primera vez solo
aprende quién tiene a quién, sin soltar un aviso gigante.

**Chequeo de reglas de liga (opcional).** Si creas `config/league_rules.py` (mira
`config/league_rules.example.py`; está en .gitignore, así que tus reglas quedan
privadas), el agente marca a los rivales que incumplan las reglas acordadas de tu
liga — cláusulas por debajo del mínimo, capitán por encima de un tope de valor,
demasiados jugadores del mismo club — y quién está en la zona de castigo, dentro de ese
mismo resumen.

## ¿Cuánto acierta?

Puntos esperados = lo que hace el jugador cuando juega (su media de la temporada, acercada a lo
que suele puntuar uno de su posición y su precio) × la probabilidad de que juegue × lo difícil
que es el partido. [`tools/backtest.py`](./tools/backtest.py) lo mide con partidos ya jugados,
usando para cada jornada solo lo que se sabía antes. Con 209 jugadores de LaLiga y 17 jornadas
de la 2026-27:

| Método | Error típico, puntos por jugador (RMSE) | Puntos por jornada del once que elige |
|---|---|---|
| **Esta versión** | **3,14** | **44,3** |
| Media de la temporada × parte de los partidos que juega | 3,25 | 43,6 |
| Versión 1.0.0 (últimas 5 jornadas) | 3,41 | 42,5 |
| Media de la temporada | 3,43 | 41,8 |

Así que ayuda, pero no esperes milagros: casi todo lo que pasa en una sola jornada es suerte. Y
la medida tiene sus límites: una temporada, jugadores que llevan años en LaLiga y sin la
dificultad del partido, porque Biwenger no guarda la de antes. La fórmula se afinó con esta
misma temporada; si sus números se eligen solo con la primera mitad y se mide en la segunda,
sigue ganando.

El agente también lleva la cuenta de sí mismo. Guarda lo que esperaba de cada jugador, lo
compara con lo que pasó e intenta calibrarse, pero **solo adopta el cambio si gana en jornadas
que no había visto**. `/aprendizaje` (o `python main.py --evaluate`) enseña cómo va, al lado de
lo que habría sacado la simple media de la temporada.

## Se mantiene en pie solo

La API no oficial cambia sin avisar, así que el agente está hecho para aguantarlo:

- **Versión de la app.** Cuando Biwenger saca app nueva rechaza la `X-Version` vieja con
  "Old version". El agente lee el número nuevo de biwenger.as.com, se queda con él (lo
  guarda en la base de datos) y te avisa por Telegram. `BIWENGER_APP_VERSION` del `.env`
  es solo el valor de partida.
- **Jornadas.** Sigue el orden de la temporada, no el de los ids de las jornadas. La parte
  aplazada cuenta en la jornada a la que pertenece, con el once con el que la empezaste, así
  que ese día los avisos en directo son de esos jugadores. Si tu liga divide las jornadas,
  cada parte va aparte. Las demás opciones de Biwenger para lo aplazado no las distingue.
- **Avisos de fallo.** Si un trabajo programado deja de funcionar te llega un mensaje
  cuando se rompe y otro cuando vuelve, nunca uno por ejecución. Si caduca el token, un
  único aviso para todos.
- **Dependencias fijadas.** La imagen instala `requirements.lock`: versiones exactas, probadas
  juntas y comprobadas con su hash. Cada semana la CI mira si tienen alguna vulnerabilidad
  conocida.

## Seguridad

- **Solo tu chat privado.** El bot atiende mensajes y botones solo si vienen de un chat
  privado cuyo id, y el de quien escribe, son `TELEGRAM_CHAT_ID`. Ignora grupos, a otras
  personas y los mensajes editados.
- **Nada se repite tras un reinicio.** Al arrancar descarta lo que Telegram acumuló
  mientras estaba parado, guarda el offset antes de actuar sobre cada update e ignora los
  botones de acción de mensajes enviados antes de arrancar (los de navegación siguen valiendo).
- **Ninguna escritura dos veces.** El cliente de Biwenger reintenta las lecturas, pero nunca
  una escritura (puja, cláusula, venta) que pudo llegar a Biwenger; y nunca reintenta un
  login rechazado con un 4xx (contraseña mal), para no bloquear la cuenta.
- **Nunca gasta créditos de Biwenger**, que cuestan dinero real: en una liga gratuita se niega
  a poner una alineación que los gastaría.
- **Modo prueba mientras no digas lo contrario.** Solo un «no» claro en `DRY_RUN` enciende el
  modo real; vacío o mal escrito se queda en modo prueba.
- **Secretos fuera de los logs.** Un filtro de logging tapa el token del bot de Telegram y
  el token y la contraseña de Biwenger (también la URL `/bot<TOKEN>/` que `requests` mete
  en el texto de sus excepciones). Los logs de Docker rotan (3 archivos de 10 MB).
- **Si alguna vez has compartido los logs, rota el token del bot** (@BotFather → `/revoke`)
  y recrea el contenedor; lo explica [`DEPLOY_VPS.es.md`](./DEPLOY_VPS.es.md). Haz lo mismo con
  la contraseña o el token de Biwenger si aparecen en logs viejos.
- **Contenedor endurecido.** Usuario sin privilegios, sistema de archivos de solo lectura
  (solo escribe en `/data` y en un `/tmp` en memoria), sin capacidades, `no-new-privileges`,
  límites de memoria y procesos, y ningún puerto abierto.
- **El token de Biwenger vale lo mismo que tu contraseña**, y los que hemos visto no llevan
  fecha de caducidad. El que se renueva con `/token` se guarda en claro en la base de datos
  SQLite: el archivo solo lo lee su dueño (0600) y cualquier copia de seguridad suya es un secreto.

## Sobre la API de Biwenger

Biwenger **no** tiene API pública, así que el cliente está hecho leyendo lo que hace la web
(cabeceras, cuerpos), apoyándose también en proyectos de la comunidad como
[pablopb3/biwenger-api](https://github.com/pablopb3/biwenger-api) y
[biwenger-java-api](https://github.com/jbujalance/biwenger-java-api). Solo cubre LaLiga.

Todo el acceso HTTP está en `core/`, para que un cambio de la API se arregle en un solo sitio:
`session.py` (login, cabeceras, reintentos), `competition.py` (LaLiga y las jornadas),
`client.py` (tu equipo, el mercado y todas las escrituras) y `parsers.py` (del JSON a los
modelos). `tests/test_contract.py` los pasa por respuestas anonimizadas guardadas en
`tests/fixtures/`: si algo se rompe, compara esos archivos con lo que enseña tu navegador
(devtools, pestaña Network).

Una trampa, por si te estás haciendo el tuyo: los `points` de cada jugador que da
`rounds/la-liga/{id}` cambian en cada petición. Los buenos salen del detalle del jugador
(`reports`) y, para cada mánager, de la clasificación oficial de la liga.

## Código y desarrollo

- `core/` — cliente de Biwenger, reglas de la liga, modelos de datos y la lógica que comparten el bot y los trabajos programados (`core/services/`).
- `lineup/` — predicción de puntos y el solver del once (PuLP con HiGHS).
- `bidding/` — niveles de puja y la auto-puja al cierre del mercado.
- `economy/` — tendencias de precio y sugerencias de compra y venta.
- `quiniela/`, `live/`, `compliance/`, `learning/` — pronóstico 1X2, avisos en directo, reglamento de la liga y autoevaluación.
- `bot/` — Telegram: comandos, vistas, confirmaciones y sondeo.
- `scheduler/` — los trabajos periódicos (APScheduler) y los avisos de fallo.
- `data/` — la base de datos SQLite (SQLAlchemy).
- `demo/` — la liga inventada; las pruebas también la usan.
- `tools/` — la medida del predictor.

```bash
pip install -r requirements.lock
pip install -r requirements-dev.txt
python -m pytest && ruff check . && mypy
```

Las pruebas usan siempre una base de datos en memoria y credenciales vacías
(`tests/conftest.py`), así que no pueden tocar las tuyas. La imagen no las lleva; para pasarlas
dentro, móntalas:

```bash
docker build -t biwenger-agent:test .
docker run --rm --user root -v "$PWD/tests:/app/tests:ro" biwenger-agent:test \
  sh -c "pip install -q pytest==9.2.0 && python -m pytest -q"
```

## Aviso importante

Automatizar tu cuenta puede entrar en conflicto con los términos de uso de
Biwenger. El riesgo real es que te baneen la cuenta, no uno legal, pero:

- Empieza en **modo prueba** (`DRY_RUN=true`) hasta que confíes en la lógica.
- No lo hagas preguntar más a menudo. Biwenger limita las peticiones de cada cuenta (a 500, cuando
  topamos con el límite en diciembre de 2026) y al pasarse deja de atenderla durante horas. El
  agente lee los jugadores y los partidos sin tu cuenta, como hace la web de Biwenger, y la usa solo
  para lo de tu liga: unas 210 peticiones en un día con partidos, en una liga de 13. Si Biwenger
  dice basta, para hasta la hora que le da y te avisa.

Este proyecto es una herramienta personal y educativa, sin relación con Biwenger
ni con AS. "Biwenger" es marca de sus respectivos propietarios.

## Licencia

[MIT](./LICENSE) © 2026 VerticeDev. Úsalo, modifícalo y compártelo libremente;
se agradece atribución. Sin garantías (ver la licencia).
