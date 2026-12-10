import json
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_JSON_PATH = os.path.join(BASE_DIR, 'game_config.json')

DB_TYPE = os.environ.get('QUIZGO_DB_TYPE', 'mysql')  # 'sqlite' 或 'mysql'
SQLITE_PATH = os.environ.get('QUIZGO_SQLITE_PATH', os.path.join(BASE_DIR, 'quizgo.db'))

MYSQL_CONFIG = {
    'host': os.environ.get('MYSQL_HOST', '127.0.0.1'),
    'port': int(os.environ.get('MYSQL_PORT', '3306')),
    'user': os.environ.get('MYSQL_USER', 'root'),
    'password': os.environ.get('MYSQL_PASSWORD', ''),
    'database': os.environ.get('MYSQL_DB', 'quizgo'),
    'charset': 'utf8mb4',
}

SECRET_KEY = os.environ.get('QUIZGO_SECRET_KEY', 'quizgo-city-quest-dev-secret')


def load_game_config():
    with open(CONFIG_JSON_PATH, 'r', encoding='utf-8') as f:
        return json.load(f)
