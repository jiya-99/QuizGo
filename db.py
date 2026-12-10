import os
import sqlite3
import threading
import config

_lock = threading.RLock()


def get_conn():
    if config.DB_TYPE == 'mysql':
        import pymysql
        return pymysql.connect(
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            **config.MYSQL_CONFIG,
        )
    conn = sqlite3.connect(config.SQLITE_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _init_mysql():
    import pymysql
    cfg = dict(config.MYSQL_CONFIG)
    db_name = cfg.pop('database', 'quizgo')
    conn = pymysql.connect(
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=True,
        **cfg,
    )
    try:
        cur = conn.cursor()
        cur.execute(
            f"CREATE DATABASE IF NOT EXISTS `{db_name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
        cur.execute(f"USE `{db_name}`")
        schema_path = os.path.join(config.BASE_DIR, 'schema.sql')
        with open(schema_path, 'r', encoding='utf-8') as f:
            sql_text = f.read()
        for stmt in sql_text.split(';'):
            lines = [ln for ln in stmt.splitlines() if not ln.strip().startswith('--')]
            clean = '\n'.join(lines).strip()
            if clean:
                cur.execute(clean)
    finally:
        conn.close()


def init_db():
    with _lock:
        if config.DB_TYPE == 'mysql':
            _init_mysql()
            return
        conn = get_conn()
        cur = conn.cursor()
        cur.executescript("""
        CREATE TABLE IF NOT EXISTS users (
          user_id INTEGER PRIMARY KEY AUTOINCREMENT,
          username TEXT NOT NULL UNIQUE,
          password_hash TEXT NOT NULL,
          nickname TEXT NOT NULL,
          created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS game_rooms (
          room_id INTEGER PRIMARY KEY AUTOINCREMENT,
          room_code TEXT NOT NULL UNIQUE,
          host_player_id TEXT NOT NULL,
          selected_city INTEGER NOT NULL DEFAULT 0,
          room_status TEXT NOT NULL DEFAULT 'waiting',
          current_player_count INTEGER NOT NULL DEFAULT 1,
          max_players INTEGER NOT NULL DEFAULT 4,
          idle_warned INTEGER NOT NULL DEFAULT 0,
          insufficient_deadline REAL NULL,
          created_at REAL NOT NULL,
          last_active_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS room_players (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          room_id INTEGER NOT NULL,
          player_id TEXT NOT NULL,
          player_name TEXT NOT NULL,
          selected_character INTEGER NULL,
          is_ready INTEGER NOT NULL DEFAULT 0,
          is_online INTEGER NOT NULL DEFAULT 1,
          is_host INTEGER NOT NULL DEFAULT 0,
          joined_at REAL NOT NULL,
          UNIQUE(room_id, player_id)
        );
        CREATE TABLE IF NOT EXISTS games (
          game_id INTEGER PRIMARY KEY AUTOINCREMENT,
          room_id INTEGER NOT NULL,
          city_id INTEGER NOT NULL,
          game_status TEXT NOT NULL DEFAULT 'playing',
          current_round INTEGER NOT NULL DEFAULT 1,
          current_player_id TEXT NULL,
          state_json TEXT NOT NULL,
          seq INTEGER NOT NULL DEFAULT 1,
          started_at REAL NOT NULL,
          ended_at REAL NULL
        );
        CREATE TABLE IF NOT EXISTS game_events (
          event_id INTEGER PRIMARY KEY AUTOINCREMENT,
          game_id INTEGER NOT NULL,
          player_id TEXT NULL,
          event_type TEXT NOT NULL,
          event_result TEXT NOT NULL,
          created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS game_results (
          result_id INTEGER PRIMARY KEY AUTOINCREMENT,
          game_id INTEGER NOT NULL,
          player_id TEXT NOT NULL,
          knowledge_points INTEGER NOT NULL,
          territory_points INTEGER NOT NULL,
          asset_points INTEGER NOT NULL,
          total_score INTEGER NOT NULL,
          rank_no INTEGER NOT NULL,
          title_name TEXT NULL,
          final_status TEXT NOT NULL DEFAULT 'finished'
        );
        """)
        conn.commit()
        conn.close()
