import time
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
from werkzeug.security import check_password_hash, generate_password_hash

import config
import db


def _q(sql):
    return sql.replace('?', '%s') if config.DB_TYPE == 'mysql' else sql


def _row_to_dict(row):
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    return {k: row[k] for k in row.keys()}


class AuthError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _serializer():
    return URLSafeTimedSerializer(config.SECRET_KEY, salt='quizgo-auth-v1')


def issue_token(user_dict):
    return _serializer().dumps({
        'user_id': user_dict['user_id'],
        'username': user_dict['username'],
        'nickname': user_dict['nickname'],
    })


def verify_token(token, max_age=86400 * 7):
    if not token:
        return None
    try:
        data = _serializer().loads(token, max_age=max_age)
        return {
            'user_id': data['user_id'],
            'player_id': f"u_{data['user_id']}",
            'username': data['username'],
            'nickname': data['nickname'],
        }
    except (BadSignature, SignatureExpired):
        return None


def register_user(username, password, nickname=''):
    username = (username or '').strip()
    nickname = (nickname or '').strip() or username
    if len(username) < 3 or len(username) > 24:
        raise AuthError('帳號長度須為 3～24 個字元')
    if not password or len(password) < 4:
        raise AuthError('密碼長度至少須為 4 個字元')

    pw_hash = generate_password_hash(password)
    now = time.time()
    conn = db.get_conn()
    try:
        cur = conn.cursor()
        cur.execute(_q('SELECT user_id FROM users WHERE username = ?'), (username,))
        if cur.fetchone() is not None:
            raise AuthError('此帳號已被註冊，請改用其他帳號或直接登入', 409)

        cur.execute(
            _q('INSERT INTO users (username, password_hash, nickname, created_at) VALUES (?, ?, ?, ?)'),
            (username, pw_hash, nickname[:24], now),
        )
        if config.DB_TYPE != 'mysql':
            conn.commit()
        user_id = cur.lastrowid

        user_info = {
            'user_id': user_id,
            'player_id': f'u_{user_id}',
            'username': username,
            'nickname': nickname[:24],
        }
        return user_info, issue_token(user_info)
    finally:
        conn.close()


def login_user(username, password):
    username = (username or '').strip()
    if not username or not password:
        raise AuthError('請輸入帳號與密碼')
    conn = db.get_conn()
    try:
        cur = conn.cursor()
        cur.execute(_q('SELECT * FROM users WHERE username = ?'), (username,))
        row = _row_to_dict(cur.fetchone())
        if not row or not check_password_hash(row['password_hash'], password):
            raise AuthError('帳號或密碼錯誤', 401)
        nickname = row.get('nickname') or row['username']
        user_info = {
            'user_id': row['user_id'],
            'player_id': f"u_{row['user_id']}",
            'username': row['username'],
            'nickname': nickname,
        }
        return user_info, issue_token(user_info)
    finally:
        conn.close()
