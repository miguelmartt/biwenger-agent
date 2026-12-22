FROM python:3.12-slim

WORKDIR /app

# Zona horaria de España para que los cron de alineación/mercado cuadren.
# Sin .pyc: el sistema de archivos del contenedor es de solo lectura (docker-compose.yml).
# La base de datos va en /data, el volumen; DATABASE_URL en el .env gana a este valor.
ENV TZ=Europe/Madrid \
    DATABASE_URL=sqlite:////data/biwenger.db \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Versiones exactas y con su hash (requirements.lock): una dependencia no puede cambiar sola, ni
# colarse un paquete manipulado.
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock

# Usuario sin privilegios (uid/gid fijos 10001, los de la migración de DEPLOY_VPS.md).
# /data es lo único en lo que escribe (la BD SQLite, montada como volumen); el resto, /tmp.
RUN groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --no-create-home --home-dir /nonexistent \
       --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown app:app /data \
    && chmod 700 /data

COPY . .
# El código es de root y el usuario del bot solo lo lee (también config/league_rules.py,
# aunque en el servidor tenga permisos más cerrados).
RUN chmod -R a+rX,go-w /app

USER 10001:10001

CMD ["python", "main.py"]
