"""Lo que se guarda de un día para otro: precios, predicciones y quiniela."""
from __future__ import annotations

from datetime import timedelta

from core.models import Player, Position
from data import db


def _player(pid=1, price=1_000_000, points=40):
    return Player(id=pid, name=f"J{pid}", position=Position.FORWARD, price=price, season_points=points)


def test_one_snapshot_per_player_and_day():
    # La sincronización corre cada media hora: antes eran 48 filas al día por jugador.
    assert db.save_player_snapshots([_player(1), _player(2)]) == 2
    assert db.save_player_snapshots([_player(1, price=1_100_000), _player(2)]) == 0
    with db.get_session() as s:
        rows = s.query(db.PlayerSnapshot).order_by(db.PlayerSnapshot.player_id).all()
        assert [(r.player_id, r.price, r.points) for r in rows] == [("1", 1_100_000, 40), ("2", 1_000_000, 40)]
        for row in rows:  # al día siguiente, fila nueva
            row.captured_at -= timedelta(days=1)
        s.commit()
    assert db.save_player_snapshots([_player(1)]) == 1


def test_quiniela_is_saved_game_by_game():
    # Guardar los partidos que quedan por jugar no borra lo que se dijo de los ya empezados.
    db.save_quiniela(7, [("A", "B", "1"), ("C", "D", "X")])
    db.save_quiniela(7, [("C", "D", "2")])
    assert db.load_quiniela(7) == {"A|B": "1", "C|D": "2"}


def test_old_database_keeps_its_data_and_gets_the_new_columns(tmp_path):
    """Una base de datos de la 1.0 (sin las columnas nuevas) se actualiza sola al arrancar."""
    import sqlite3
    import subprocess
    import sys

    path = tmp_path / "vieja.db"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE prediction_log (id INTEGER PRIMARY KEY AUTOINCREMENT, round_id VARCHAR NOT NULL,
                player_id VARCHAR NOT NULL, base FLOAT NOT NULL, difficulty FLOAT, starter_rate FLOAT NOT NULL,
                predicted FLOAT NOT NULL, actual FLOAT);
            INSERT INTO prediction_log (round_id, player_id, base, starter_rate, predicted)
                VALUES ('4914', '1', 4.0, 1.0, 3.5);
            CREATE TABLE config ("key" VARCHAR PRIMARY KEY, value VARCHAR NOT NULL);
            INSERT INTO config VALUES ('auto_lineup', 'on');
        """)
    code = ("from data import db; db.init_db(); db.init_db();"
            "assert db.get_setting('auto_lineup') == 'on';"
            "assert db.get_training_data() == [] and db.pending_actuals() == {};"
            "db.save_predictions(4915, [{'player_id': 1, 'base': 4, 'difficulty': None, 'chance': 1,"
            " 'predicted': 4, 'reference': 3}]);"
            "assert db.pending_actuals() == {1: {4915}}")
    env = {**__import__("os").environ, "DATABASE_URL": f"sqlite:///{path.as_posix()}"}
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT count(*) FROM prediction_log").fetchone() == (2,)
