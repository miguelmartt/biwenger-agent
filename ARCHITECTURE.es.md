# Arquitectura

[English](./ARCHITECTURE.md) · **🌐 Español**

Un único proceso de Python con dos hilos: el planificador, que corre los trabajos periódicos, y el
bucle de Telegram, que contesta a tus mensajes y botones. Los dos usan la misma lógica y el mismo
tipo de cliente de Biwenger. Solo hace peticiones salientes, así que no hay ningún puerto abierto.

```
                        main.py
             ┌─────────────┴─────────────┐
     scheduler/jobs.py            bot/polling.py  ◄────►  Telegram
             └─────────────┬─────────────┘
                    core/services/            once, mercado, rivales, jornada…
             ┌─────────────┼─────────────┐
      lineup/ bidding/     │       learning/ quiniela/
      economy/ live/       │       compliance/
                           │
                    core/client.py   ◄────►   Biwenger
                           │
                      data/db.py              SQLite
```

Todo lo que habla con Biwenger está en `core/`; el resto es lógica que no sabe nada de HTTP. El
código, sus comentarios y los mensajes del bot están en español.

## Módulos

### `core/` — Biwenger y la lógica compartida

- `session.py`: el login (correo y contraseña, o el token de sesión), las cabeceras, la versión de
  la app y los reintentos. Las lecturas se reintentan; una escritura, solo si la conexión falló
  antes de mandar nada. Los jugadores, las jornadas y los partidos se leen del servidor público de
  Biwenger, sin tu cuenta. Si Biwenger dice que la cuenta ha hecho demasiadas peticiones, no se le
  pide nada más con ella hasta la hora que da, que se guarda en la base de datos.
- `competition.py`: LaLiga y las jornadas, solo lectura: el orden de la temporada, las partes
  aplazadas, los partidos, los eventos en directo, los puntos de cada jugador y la clasificación
  oficial de cada jornada.
- `client.py`: tu equipo, el mercado, tus rivales y **todas las escrituras**. Pasan todas por una
  única función, que en modo prueba solo apunta en el log lo que mandaría.
- `parsers.py` y `models.py`: del JSON de Biwenger a dataclasses.
- `rules.py`: los ajustes de tu liga que cambian lo que puede hacer el agente (capitán y ariete,
  formaciones, jugadores por club, sistema de puntuación, cláusulas, partes aplazadas). Si no se
  pueden leer usa unos valores prudentes, que valen para aconsejar pero no para automatizar nada.
- `services/`: lo que ofrecen el bot y los trabajos, un módulo por tema: `squad`, `lineup`,
  `market`, `rivals`, `rounds` y `fixtures`.
- `redact.py`: tapa tokens y contraseñas en todos los logs. `doctor.py`: `--check`.

### `lineup/` — puntos y alineación

- `predictor.py`: puntos esperados = lo que hace el jugador cuando juega × probabilidad de que
  juegue × dificultad del partido × calibración. El README cuenta cuánto acierta.
- `optimizer.py`: un único problema de programación lineal entera (PuLP, resuelto con HiGHS dentro
  del propio proceso) que lo decide todo a la vez: la formación, quién juega y en qué línea, el
  capitán y el ariete, con las reglas de tu liga. Un hueco cuesta 4 puntos, así que si faltan
  jugadores pone a un lesionado antes que dejarlo vacío.

### `bidding/` — pujas

- `valuation.py`: los niveles de puja (el mínimo del mercado, un 15 % y un 35 % más), sin pasar
  nunca de tu saldo menos el colchón.
- `sniper.py`: las auto-pujas que has autorizado. Corre cada minuto y puja en los últimos 90
  segundos, solo en el anuncio que marcaste y después de volver a leer tu saldo.

### Lo demás

- `economy/`: tendencias de precio, chollos y sugerencias de venta.
- `quiniela/`: pronóstico 1X2. `live/`: avisos mientras juegan los tuyos.
- `compliance/`: el reglamento propio de tu liga (`config/league_rules.py`) y la zona de castigo.
- `learning/tuner.py`: mide el predictor con lo que pasó y lo calibra solo si gana en jornadas que
  no había visto.
- `demo/`: una liga inventada que contesta como Biwenger, con el mismo JSON. Es lo que usa `--demo`,
  y muchas de las pruebas.

## Una acción que gasta dinero, paso a paso

1. Una lista (`/mercado`, `/vender`…) lleva botones que solo *preguntan*: por sí solos no hacen nada.
2. Al pulsar uno, la acción se guarda en la base de datos (`PendingAction`) con el precio, la
   cláusula y el dueño que estás viendo, y el bot te pide confirmación. El botón de confirmar solo
   lleva el id de esa acción.
3. Al confirmar, la acción se marca como usada de forma atómica: un doble clic o un update repetido
   no la ejecutan dos veces. A los 10 minutos deja de valer.
4. Se vuelven a leer de Biwenger el precio, el anuncio, la cláusula, el dueño y el saldo. Si algo ha
   cambiado, no se hace nada y te dice qué ha cambiado.
5. Solo entonces se manda a Biwenger, una vez. En modo prueba, solo se simula.

`bot/polling.py` solo escucha a tu chat privado, descarta lo que Telegram acumuló mientras el bot
estaba parado y guarda por dónde va antes de actuar, así que un reinicio no repite nada.

## Trabajos programados

En hora española. Están todos en `scheduler/jobs.py`; `scheduler/health.py` manda un mensaje cuando
uno se rompe y otro cuando vuelve.

| Trabajo | Cuándo | Qué hace |
|---|---|---|
| `sync_state` | cada 30 minutos | Precios y puntos del día, lesiones nuevas, chollos y, si está encendida, la subida de cláusula automática |
| `daily_report` | 9:00 | El parte de la mañana |
| `token_health` | 8:00 | Comprueba que la sesión sigue valiendo |
| `rival_digest` | 15:00 | El resumen de rivales |
| `daily_analysis` | cada 3 horas | Movimientos de rivales, reglamento y zona de castigo, listos para `/resumendiario` |
| `live_tracking` | cada 5 minutos | Goles, asistencias, rojas… solo mientras hay algún partido |
| `save_predictions` | cada hora | Predicciones y quiniela, solo en las 24 horas antes de la jornada |
| `postmatch` | 10:00, 14:00 y 20:00 | El resumen de la jornada, una vez, cuando los puntos son oficiales |
| `learning` | 5:15 | Los puntos reales de lo que se predijo, y calibración si mejora |
| `sniper` | cada minuto | Auto-pujas; no le pregunta nada a Biwenger hasta que una está a punto de cerrar |
| `auto_lineup` | cada 20 minutos | Si está encendida, pone el once en las 4 horas antes del primer partido |

## Datos

Un archivo SQLite (`/data/biwenger.db` con Docker) a través de SQLAlchemy: el precio y los puntos de
cada jugador una vez al día, las predicciones y sus puntos reales, las acciones pendientes, los
objetivos de auto-puja, la última plantilla conocida de cada rival, lo que ya se ha avisado y unos
pocos ajustes, entre ellos el token renovado con `/token`. Las tablas y columnas nuevas se añaden
al arrancar: no hay que lanzar ninguna migración.

## Cuando Biwenger cambia algo

1. `python main.py --check` dice si es el login, la liga o Telegram.
2. `tests/fixtures/` tiene una respuesta real de cada tipo, recortada y anonimizada, y
   `tests/test_contract.py` dice qué espera el agente de ellas. Compáralas con lo que recibe tu
   navegador.
3. El arreglo va en `core/session.py`, `core/competition.py`, `core/client.py` o
   `core/parsers.py`, y en `demo/api.py` si ha cambiado la forma de los datos.
