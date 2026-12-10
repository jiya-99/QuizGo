import json
import random
import threading
import time
import config
import db

_lock = threading.RLock()
_CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def _ph():
    return '%s' if config.DB_TYPE == 'mysql' else '?'


def _q(sql):
    if config.DB_TYPE == 'mysql':
        return sql.replace('?', '%s')
    return sql


def _row_to_dict(row):
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    return {k: row[k] for k in row.keys()}


class RoomError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class RoomManager:
    def __init__(self):
        self.game_config = config.load_game_config()
        self.rules = self.game_config['configurable_rules']
        self.characters = self.game_config['characters']
        self.cities = self.game_config['cities']

    def _generate_unique_code(self, cur):
        for _ in range(30):
            code = ''.join(random.choices(_CODE_ALPHABET, k=6))
            cur.execute(_q('SELECT room_id FROM game_rooms WHERE room_code = ?'), (code,))
            if cur.fetchone() is None:
                return code
        raise RoomError('無法產生唯一房號，請稍後再試', 500)

    def _get_room_row(self, cur, room_code):
        cur.execute(_q('SELECT * FROM game_rooms WHERE room_code = ?'), (room_code.upper(),))
        return _row_to_dict(cur.fetchone())

    def _get_room_players(self, cur, room_id):
        cur.execute(
            _q('SELECT * FROM room_players WHERE room_id = ? ORDER BY joined_at ASC, id ASC'),
            (room_id,),
        )
        return [_row_to_dict(r) for r in cur.fetchall()]

    def _build_room_state(self, room, players, now=None):
        now = now or time.time()
        min_p = int(self.rules['min_players'])
        max_p = int(room['max_players'])
        idle_dissolve = float(self.rules['room_idle_dissolve_seconds'])
        city_locked = any(bool(p['is_ready']) for p in players)
        all_ready = (
            len(players) >= min_p
            and all(bool(p['is_ready']) and p['selected_character'] is not None for p in players)
        )
        occupied = {
            p['selected_character']: p['player_id']
            for p in players
            if p['selected_character'] is not None
        }
        idle_elapsed = max(0.0, now - float(room['last_active_at']))
        idle_remaining = max(0, int(round(idle_dissolve - idle_elapsed)))
        insuff_remaining = None
        if room['insufficient_deadline'] is not None:
            insuff_remaining = max(0, int(round(float(room['insufficient_deadline']) - now)))

        formatted_players = []
        for p in players:
            char_obj = None
            if p['selected_character'] is not None and 0 <= p['selected_character'] < len(self.characters):
                char_obj = self.characters[p['selected_character']]
            formatted_players.append({
                'player_id': p['player_id'],
                'player_name': p['player_name'],
                'selected_character': p['selected_character'],
                'character_name': char_obj['name'] if char_obj else None,
                'character_emoji': char_obj['emoji'] if char_obj else None,
                'character_color': char_obj['color'] if char_obj else None,
                'is_ready': bool(p['is_ready']),
                'is_online': bool(p['is_online']),
                'is_host': bool(p['is_host']),
                'joined_at': p['joined_at'],
            })

        return {
            'room_id': room['room_id'],
            'room_code': room['room_code'],
            'host_player_id': room['host_player_id'],
            'selected_city': int(room['selected_city']),
            'city_name': self.cities[int(room['selected_city'])]['name'],
            'room_status': room['room_status'],
            'current_player_count': len(players),
            'min_players': min_p,
            'max_players': max_p,
            'city_locked': city_locked,
            'all_ready': all_ready,
            'can_start': all_ready and room['room_status'] == 'waiting',
            'idle_warned': bool(room['idle_warned']),
            'idle_remaining_seconds': idle_remaining,
            'insufficient_deadline': room['insufficient_deadline'],
            'insufficient_remaining_seconds': insuff_remaining,
            'players': formatted_players,
            'occupied_characters': occupied,
        }

    def create_room(self, player_id, player_name, selected_city=0, selected_character=None, now=None):
        player_name = (player_name or '').strip() or '冒險旅人'
        if selected_city < 0 or selected_city >= len(self.cities):
            raise RoomError('無效的城市編號')
        if selected_character is not None:
            if not isinstance(selected_character, int) or selected_character < 0 or selected_character >= len(self.characters):
                raise RoomError('無效的角色編號')

        now = now or time.time()
        max_p = int(self.rules['max_players'])
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                code = self._generate_unique_code(cur)
                cur.execute(
                    _q('INSERT INTO game_rooms (room_code, host_player_id, selected_city, room_status, current_player_count, max_players, idle_warned, insufficient_deadline, created_at, last_active_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)'),
                    (code, player_id, selected_city, 'waiting', 1, max_p, 0, None, now, now),
                )
                room_id = cur.lastrowid

                cur.execute(
                    _q('INSERT INTO room_players (room_id, player_id, player_name, selected_character, is_ready, is_online, is_host, joined_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)'),
                    (room_id, player_id, player_name[:32], selected_character, 0, 1, 1, now),
                )
                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, code)
                players = self._get_room_players(cur, room_id)
                return self._build_room_state(room, players, now)
            finally:
                conn.close()

    def get_room_state(self, room_code, now=None):
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room:
                    raise RoomError('找不到此房間，請確認房號是否正確', 404)
                players = self._get_room_players(cur, room['room_id'])
                return self._build_room_state(room, players, now)
            finally:
                conn.close()

    def join_room(self, room_code, player_id, player_name, now=None):
        player_name = (player_name or '').strip() or '冒險旅人'
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room:
                    raise RoomError('找不到此房間，請確認房號或邀請連結', 404)
                if room['room_status'] == 'closed':
                    raise RoomError('此房間已解散或關閉', 410)

                players = self._get_room_players(cur, room['room_id'])
                existing = next((p for p in players if p['player_id'] == player_id), None)

                if existing:
                    cur.execute(
                        _q('UPDATE room_players SET is_online = 1, player_name = ? WHERE room_id = ? AND player_id = ?'),
                        (player_name[:32], room['room_id'], player_id),
                    )
                    cur.execute(
                        _q('UPDATE game_rooms SET last_active_at = ?, idle_warned = 0 WHERE room_id = ?'),
                        (now, room['room_id']),
                    )
                else:
                    if room['room_status'] != 'waiting':
                        raise RoomError('遊戲已開始，不允許新玩家中途加入', 403)
                    if len(players) >= int(room['max_players']):
                        raise RoomError('房間人數已滿（最多 4 位玩家）', 403)
                    cur.execute(
                        _q('INSERT INTO room_players (room_id, player_id, player_name, selected_character, is_ready, is_online, is_host, joined_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)'),
                        (room['room_id'], player_id, player_name[:32], None, 0, 1, 0, now),
                    )
                    new_count = len(players) + 1
                    new_insuff = None if new_count >= int(self.rules['min_players']) else room['insufficient_deadline']
                    cur.execute(
                        _q('UPDATE game_rooms SET current_player_count = ?, insufficient_deadline = ?, last_active_at = ?, idle_warned = 0 WHERE room_id = ?'),
                        (new_count, new_insuff, now, room['room_id']),
                    )

                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                players = self._get_room_players(cur, room['room_id'])
                return self._build_room_state(room, players, now)
            finally:
                conn.close()

    def select_character(self, room_code, player_id, char_id, now=None):
        if not isinstance(char_id, int) or char_id < 0 or char_id >= len(self.characters):
            raise RoomError('無效的角色編號')
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room or room['room_status'] != 'waiting':
                    raise RoomError('房間目前無法變更角色', 400)
                players = self._get_room_players(cur, room['room_id'])
                me = next((p for p in players if p['player_id'] == player_id), None)
                if not me:
                    raise RoomError('你不在此房間中', 404)
                conflict = next(
                    (p for p in players if p['player_id'] != player_id and p['selected_character'] == char_id),
                    None,
                )
                if conflict:
                    raise RoomError(f'「{self.characters[char_id]["name"]}」已被 {conflict["player_name"]} 選擇，請換其他角色', 409)

                cur.execute(
                    _q('UPDATE room_players SET selected_character = ? WHERE room_id = ? AND player_id = ?'),
                    (char_id, room['room_id'], player_id),
                )
                cur.execute(
                    _q('UPDATE game_rooms SET last_active_at = ?, idle_warned = 0 WHERE room_id = ?'),
                    (now, room['room_id']),
                )
                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                players = self._get_room_players(cur, room['room_id'])
                return self._build_room_state(room, players, now)
            finally:
                conn.close()

    def set_ready(self, room_code, player_id, is_ready, now=None):
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room or room['room_status'] != 'waiting':
                    raise RoomError('房間目前無法變更準備狀態', 400)
                players = self._get_room_players(cur, room['room_id'])
                me = next((p for p in players if p['player_id'] == player_id), None)
                if not me:
                    raise RoomError('你不在此房間中', 404)
                if is_ready and me['selected_character'] is None:
                    raise RoomError('請先選擇一位角色後再按下準備', 400)

                cur.execute(
                    _q('UPDATE room_players SET is_ready = ? WHERE room_id = ? AND player_id = ?'),
                    (1 if is_ready else 0, room['room_id'], player_id),
                )
                cur.execute(
                    _q('UPDATE game_rooms SET last_active_at = ?, idle_warned = 0 WHERE room_id = ?'),
                    (now, room['room_id']),
                )
                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                players = self._get_room_players(cur, room['room_id'])
                return self._build_room_state(room, players, now)
            finally:
                conn.close()

    def select_city(self, room_code, player_id, city_id, now=None):
        if not isinstance(city_id, int) or city_id < 0 or city_id >= len(self.cities):
            raise RoomError('無效的城市編號')
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room or room['room_status'] != 'waiting':
                    raise RoomError('房間目前無法切換城市', 400)
                if room['host_player_id'] != player_id:
                    raise RoomError('僅房主可以選擇冒險城市', 403)
                players = self._get_room_players(cur, room['room_id'])
                if any(bool(p['is_ready']) for p in players):
                    raise RoomError('已有玩家按下準備，需全員取消準備後才可更換城市', 409)

                cur.execute(
                    _q('UPDATE game_rooms SET selected_city = ?, last_active_at = ?, idle_warned = 0 WHERE room_id = ?'),
                    (city_id, now, room['room_id']),
                )
                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                players = self._get_room_players(cur, room['room_id'])
                return self._build_room_state(room, players, now)
            finally:
                conn.close()

    def touch_invite(self, room_code, player_id, now=None):
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room or room['room_status'] != 'waiting':
                    raise RoomError('房間不存在或已開始', 400)
                players = self._get_room_players(cur, room['room_id'])
                if not any(p['player_id'] == player_id for p in players):
                    raise RoomError('你不在此房間中', 404)
                cur.execute(
                    _q('UPDATE game_rooms SET last_active_at = ?, idle_warned = 0 WHERE room_id = ?'),
                    (now, room['room_id']),
                )
                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                return self._build_room_state(room, players, now)
            finally:
                conn.close()

    def leave_room(self, room_code, player_id, now=None):
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room:
                    return None, None
                players = self._get_room_players(cur, room['room_id'])
                leaving = next((p for p in players if p['player_id'] == player_id), None)
                if not leaving:
                    return self._build_room_state(room, players, now), None

                cur.execute(
                    _q('DELETE FROM room_players WHERE room_id = ? AND player_id = ?'),
                    (room['room_id'], player_id),
                )
                remaining = [p for p in players if p['player_id'] != player_id]
                notice = None

                if not remaining:
                    cur.execute(
                        _q('UPDATE game_rooms SET room_status = ?, current_player_count = 0, last_active_at = ? WHERE room_id = ?'),
                        ('closed', now, room['room_id']),
                    )
                    if config.DB_TYPE != 'mysql':
                        conn.commit()
                    room = self._get_room_row(cur, room_code)
                    return self._build_room_state(room, [], now), '所有玩家已離開，房間已關閉'

                new_host_id = room['host_player_id']
                if leaving['is_host'] or room['host_player_id'] == player_id:
                    online_candidates = [p for p in remaining if p['is_online']]
                    new_host = online_candidates[0] if online_candidates else remaining[0]
                    new_host_id = new_host['player_id']
                    cur.execute(
                        _q('UPDATE room_players SET is_host = 1 WHERE room_id = ? AND player_id = ?'),
                        (room['room_id'], new_host_id),
                    )
                    notice = f'原房主已離開，房主已自動轉交給 {new_host["player_name"]}'

                insuff_deadline = room['insufficient_deadline']
                if room['room_status'] == 'waiting' and len(remaining) < int(self.rules['min_players']):
                    if insuff_deadline is None:
                        insuff_deadline = now + float(self.rules['insufficient_player_countdown_seconds'])
                else:
                    insuff_deadline = None

                cur.execute(
                    _q('UPDATE game_rooms SET host_player_id = ?, current_player_count = ?, insufficient_deadline = ?, last_active_at = ?, idle_warned = 0 WHERE room_id = ?'),
                    (new_host_id, len(remaining), insuff_deadline, now, room['room_id']),
                )
                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                players = self._get_room_players(cur, room['room_id'])
                return self._build_room_state(room, players, now), notice
            finally:
                conn.close()

    def handle_disconnect(self, room_code, player_id, now=None):
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room or room['room_status'] != 'waiting':
                    return None, None
                players = self._get_room_players(cur, room['room_id'])
                me = next((p for p in players if p['player_id'] == player_id), None)
                if not me:
                    return None, None

                cur.execute(
                    _q('UPDATE room_players SET is_online = 0 WHERE room_id = ? AND player_id = ?'),
                    (room['room_id'], player_id),
                )
                notice = None
                if room['host_player_id'] == player_id:
                    others_online = [p for p in players if p['player_id'] != player_id and p['is_online']]
                    if others_online:
                        new_host = others_online[0]
                        cur.execute(
                            _q('UPDATE room_players SET is_host = 0 WHERE room_id = ? AND player_id = ?'),
                            (room['room_id'], player_id),
                        )
                        cur.execute(
                            _q('UPDATE room_players SET is_host = 1 WHERE room_id = ? AND player_id = ?'),
                            (room['room_id'], new_host['player_id']),
                        )
                        cur.execute(
                            _q('UPDATE game_rooms SET host_player_id = ? WHERE room_id = ?'),
                            (new_host['player_id'], room['room_id']),
                        )
                        notice = f'原房主斷線，房主已自動轉交給 {new_host["player_name"]}'

                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                players = self._get_room_players(cur, room['room_id'])
                return self._build_room_state(room, players, now), notice
            finally:
                conn.close()

    def start_game(self, room_code, player_id, now=None):
        now = now or time.time()
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                room = self._get_room_row(cur, room_code)
                if not room:
                    raise RoomError('找不到此房間', 404)
                if room['room_status'] != 'waiting':
                    raise RoomError('遊戲已經開始或房間已關閉', 400)
                if room['host_player_id'] != player_id:
                    raise RoomError('僅房主可以開始遊戲', 403)
                players = self._get_room_players(cur, room['room_id'])
                if len(players) < int(self.rules['min_players']):
                    raise RoomError(f'至少需要 {self.rules["min_players"]} 位真人玩家才能開始遊戲', 400)
                if any(p['selected_character'] is None or not p['is_ready'] for p in players):
                    raise RoomError('需所有玩家皆選擇角色並按下「準備」才可開始遊戲', 400)

                city_id = int(room['selected_city'])
                initial_state = {
                    'room_code': room['room_code'],
                    'city_id': city_id,
                    'round': 1,
                    'max_rounds': int(self.rules['max_rounds']),
                    'turn_order': [p['player_id'] for p in players],
                    'current_turn_idx': 0,
                    'players': [
                        {
                            'player_id': p['player_id'],
                            'player_name': p['player_name'],
                            'char_id': p['selected_character'],
                            'pos': 0,
                            'coins': int(self.game_config['economy']['initial_coins']),
                            'score': 0,
                            'is_host': bool(p['is_host']),
                        }
                        for p in players
                    ],
                }
                cur.execute(
                    _q('UPDATE game_rooms SET room_status = ?, insufficient_deadline = NULL, last_active_at = ? WHERE room_id = ?'),
                    ('playing', now, room['room_id']),
                )
                cur.execute(
                    _q('INSERT INTO games (room_id, city_id, game_status, current_round, current_player_id, state_json, seq, started_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)'),
                    (
                        room['room_id'],
                        city_id,
                        'playing',
                        1,
                        players[0]['player_id'],
                        json.dumps(initial_state, ensure_ascii=False),
                        1,
                        now,
                    ),
                )
                game_id = cur.lastrowid
                if config.DB_TYPE != 'mysql':
                    conn.commit()
                room = self._get_room_row(cur, room_code)
                return self._build_room_state(room, players, now), {'game_id': game_id, **initial_state}
            finally:
                conn.close()

    def tick_timers(self, now=None):
        now = now or time.time()
        events = []
        idle_warn = float(self.rules['room_idle_warn_seconds'])
        idle_dissolve = float(self.rules['room_idle_dissolve_seconds'])
        with _lock:
            conn = db.get_conn()
            try:
                cur = conn.cursor()
                cur.execute(_q("SELECT * FROM game_rooms WHERE room_status = 'waiting'"))
                rooms = [_row_to_dict(r) for r in cur.fetchall()]
                for room in rooms:
                    code = room['room_code']
                    if room['insufficient_deadline'] is not None and now >= float(room['insufficient_deadline']):
                        cur.execute(
                            _q("UPDATE game_rooms SET room_status = 'closed' WHERE room_id = ?"),
                            (room['room_id'],),
                        )
                        events.append({
                            'type': 'room_closed',
                            'room_code': code,
                            'reason': 'insufficient_players',
                            'message': '人數不足等待倒數結束，房間已自動關閉。',
                        })
                        continue

                    elapsed = now - float(room['last_active_at'])
                    if elapsed >= idle_dissolve:
                        cur.execute(
                            _q("UPDATE game_rooms SET room_status = 'closed' WHERE room_id = ?"),
                            (room['room_id'],),
                        )
                        events.append({
                            'type': 'room_closed',
                            'room_code': code,
                            'reason': 'idle_timeout',
                            'message': '房間已連續閒置超過 10 分鐘，系統已自動解散房間。',
                        })
                    elif not bool(room['idle_warned']) and elapsed >= idle_warn:
                        cur.execute(
                            _q('UPDATE game_rooms SET idle_warned = 1 WHERE room_id = ?'),
                            (room['room_id'],),
                        )
                        events.append({
                            'type': 'room_idle_warning',
                            'room_code': code,
                            'message': '房間將於 1 分鐘後自動解散。',
                        })
                if config.DB_TYPE != 'mysql':
                    conn.commit()
            finally:
                conn.close()
        return events
