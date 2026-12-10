import eventlet
eventlet.monkey_patch()

import os
from flask import Flask, jsonify, render_template, request
from flask_socketio import SocketIO, emit, join_room as sio_join_room, leave_room as sio_leave_room

import config
import db
from engine.auth import AuthError, login_user, register_user, verify_token
from engine.game_engine import GameEngine, GameError
from engine.room_manager import RoomError, RoomManager

app = Flask(__name__, template_folder='templates', static_folder='static')
app.config['SECRET_KEY'] = config.SECRET_KEY

socketio = SocketIO(app, cors_allowed_origins='*', async_mode='eventlet')
db.init_db()
room_manager = RoomManager()
game_engine = GameEngine()

_sid_map = {}  # sid -> {'room_code': str, 'player_id': str}
_bg_started = False


def _background_timer_loop():
    while True:
        socketio.sleep(2)
        try:
            events = room_manager.tick_timers()
            for ev in events:
                code = ev['room_code']
                if ev['type'] == 'room_idle_warning':
                    socketio.emit('room_idle_warning', ev, to=code)
                elif ev['type'] == 'room_closed':
                    socketio.emit('room_closed', ev, to=code)
            for pub_game in game_engine.process_timeouts():
                socketio.emit('game_state', pub_game, to=pub_game['room_code'])
        except Exception as exc:
            app.logger.warning('Timer loop error: %s', exc)


def ensure_background_loop():
    global _bg_started
    if not _bg_started:
        _bg_started = True
        socketio.start_background_task(_background_timer_loop)


@app.errorhandler(RoomError)
def handle_room_error(err):
    return jsonify({'ok': False, 'error': err.message}), err.status_code

@app.errorhandler(AuthError)
def handle_auth_error(err):
    return jsonify({'ok': False, 'error': err.message}), err.status_code


@app.errorhandler(GameError)
def handle_game_error(err):
    return jsonify({'ok': False, 'error': err.message}), err.status_code


def _current_user_from_header():
    auth = request.headers.get('Authorization', '')
    if auth.startswith('Bearer '):
        return verify_token(auth[7:].strip())
    return None


@app.route('/api/auth/register', methods=['POST'])
def api_register():
    data = request.get_json(silent=True) or {}
    user, token = register_user(
        data.get('username', ''),
        data.get('password', ''),
        data.get('nickname', ''),
    )
    return jsonify({'ok': True, 'user': user, 'token': token}), 201


@app.route('/api/auth/login', methods=['POST'])
def api_login():
    data = request.get_json(silent=True) or {}
    user, token = login_user(data.get('username', ''), data.get('password', ''))
    return jsonify({'ok': True, 'user': user, 'token': token})


@app.route('/api/auth/me', methods=['GET'])
def api_me():
    user = _current_user_from_header()
    if not user:
        return jsonify({'ok': False, 'error': '尚未登入或登入已過期'}), 401
    active_room, active_game = game_engine.find_active_game_for_player(user['player_id'])
    return jsonify({
        'ok': True,
        'user': user,
        'active_room_code': active_room,
        'active_game': active_game,
    })



@app.route('/')
def index():
    ensure_background_loop()
    return render_template('index.html')


@app.route('/api/config', methods=['GET'])
def api_config():
    return jsonify({
        'ok': True,
        'configurable_rules': room_manager.rules,
        'characters': room_manager.characters,
        'cities': [
            {
                'id': c['id'],
                'name': c['name'],
                'theme': c['theme'],
                'desc': c['desc'],
            }
            for c in room_manager.cities
        ],
    })


@app.route('/api/rooms', methods=['POST'])
def api_create_room():
    ensure_background_loop()
    data = request.get_json(silent=True) or {}
    auth_user = _current_user_from_header()
    player_id = auth_user['player_id'] if auth_user else (data.get('player_id') or '').strip()
    player_name = auth_user['nickname'] if auth_user else (data.get('player_name') or '').strip()
    if not player_id:
        return jsonify({'ok': False, 'error': '缺少 player_id'}), 400
    selected_city = int(data.get('selected_city', 0))
    selected_character = data.get('selected_character')
    if selected_character is not None:
        selected_character = int(selected_character)
    room = room_manager.create_room(player_id, player_name, selected_city, selected_character)
    return jsonify({'ok': True, 'room': room}), 201


@app.route('/api/rooms/join', methods=['POST'])
def api_join_room():
    ensure_background_loop()
    data = request.get_json(silent=True) or {}
    room_code = (data.get('room_code') or '').strip().upper()
    auth_user = _current_user_from_header()
    player_id = auth_user['player_id'] if auth_user else (data.get('player_id') or '').strip()
    player_name = auth_user['nickname'] if auth_user else (data.get('player_name') or '').strip()
    if not room_code or not player_id:
        return jsonify({'ok': False, 'error': '請輸入房號與玩家識別碼'}), 400
    room = room_manager.join_room(room_code, player_id, player_name)
    socketio.emit('room_state', room, to=room['room_code'])
    return jsonify({'ok': True, 'room': room})


@app.route('/api/rooms/<room_code>', methods=['GET'])
def api_get_room(room_code):
    room = room_manager.get_room_state(room_code)
    return jsonify({'ok': True, 'room': room})


@app.route('/api/rooms/<room_code>/character', methods=['POST'])
def api_select_character(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    if 'char_id' not in data or data['char_id'] is None:
        return jsonify({'ok': False, 'error': '缺少角色編號'}), 400
    char_id = int(data['char_id'])
    room = room_manager.select_character(room_code, player_id, char_id)
    socketio.emit('room_state', room, to=room['room_code'])
    return jsonify({'ok': True, 'room': room})


@app.route('/api/rooms/<room_code>/ready', methods=['POST'])
def api_set_ready(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    is_ready = bool(data.get('is_ready', True))
    room = room_manager.set_ready(room_code, player_id, is_ready)
    socketio.emit('room_state', room, to=room['room_code'])
    return jsonify({'ok': True, 'room': room})


@app.route('/api/rooms/<room_code>/city', methods=['POST'])
def api_select_city(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    if 'city_id' not in data or data['city_id'] is None:
        return jsonify({'ok': False, 'error': '缺少城市編號'}), 400
    city_id = int(data['city_id'])
    room = room_manager.select_city(room_code, player_id, city_id)
    socketio.emit('room_state', room, to=room['room_code'])
    return jsonify({'ok': True, 'room': room})


@app.route('/api/rooms/<room_code>/touch_invite', methods=['POST'])
def api_touch_invite(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    room = room_manager.touch_invite(room_code, player_id)
    socketio.emit('room_state', room, to=room['room_code'])
    return jsonify({'ok': True, 'room': room})


@app.route('/api/rooms/<room_code>/leave', methods=['POST'])
def api_leave_room(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    room, notice = room_manager.leave_room(room_code, player_id)
    if room:
        if room['room_status'] == 'closed':
            socketio.emit('room_closed', {'room_code': room['room_code'], 'reason': 'empty', 'message': notice or '房間已關閉'}, to=room['room_code'])
        else:
            socketio.emit('room_state', room, to=room['room_code'])
            if notice:
                socketio.emit('room_notice', {'room_code': room['room_code'], 'message': notice}, to=room['room_code'])
    return jsonify({'ok': True, 'room': room, 'notice': notice})


@app.route('/api/rooms/<room_code>/start', methods=['POST'])
def api_start_game(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    room, game_state = room_manager.start_game(room_code, player_id)
    pub_game = game_engine.register_started_game(room['room_code'], game_state)
    socketio.emit('room_state', room, to=room['room_code'])
    socketio.emit('game_started', {'room': room, 'game': pub_game}, to=room['room_code'])
    return jsonify({'ok': True, 'room': room, 'game': pub_game})


@app.route('/api/games/<room_code>', methods=['GET'])
def api_get_game(room_code):
    game = game_engine.get_public_state(room_code)
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/roll', methods=['POST'])
def api_game_roll(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    fixed_steps = data.get('fixed_steps')
    game = game_engine.roll_dice(room_code, player_id, fixed_steps=fixed_steps)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/skill', methods=['POST'])
def api_game_skill(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    game = game_engine.use_skill(room_code, player_id)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/toll', methods=['POST'])
def api_game_toll(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    game = game_engine.resolve_toll_pay(room_code, player_id)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/displacement', methods=['POST'])
def api_game_displacement(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    game = game_engine.resolve_displacement_accept(room_code, player_id)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/answer', methods=['POST'])
def api_game_answer(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    answer_index = data.get('answer_index')
    game = game_engine.submit_answer(room_code, player_id, answer_index)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/buy', methods=['POST'])
def api_game_buy(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    confirm = bool(data.get('confirm', True))
    game = game_engine.confirm_property(room_code, player_id, confirm)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/event_choice', methods=['POST'])
def api_game_event_choice(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    choice_index = int(data.get('choice_index', 0))
    game = game_engine.choose_event(room_code, player_id, choice_index)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/duel_answer', methods=['POST'])
def api_game_duel_answer(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    answer_index = data.get('answer_index')
    game = game_engine.submit_duel_answer(room_code, player_id, answer_index)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/merchant', methods=['POST'])
def api_game_merchant(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    confirm = bool(data.get('confirm', False))
    game = game_engine.resolve_merchant(room_code, player_id, confirm)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/card', methods=['POST'])
def api_game_card(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    target_player_id = (data.get('target_player_id') or '').strip() or None
    game = game_engine.use_card(room_code, player_id, target_player_id=target_player_id)
    socketio.emit('game_state', game, to=game['room_code'])
    return jsonify({'ok': True, 'game': game})


@app.route('/api/games/<room_code>/rematch', methods=['POST'])
def api_game_rematch(room_code):
    data = request.get_json(silent=True) or {}
    player_id = (data.get('player_id') or '').strip()
    res = game_engine.rematch(room_code, player_id)
    room = room_manager.get_room_state(room_code)
    socketio.emit('room_state', room, to=room['room_code'])
    socketio.emit('game_rematch', {'room': room}, to=room['room_code'])
    return jsonify({'ok': True, 'room': room, **res})


@socketio.on('join_room_channel')
def on_join_room_channel(data):
    ensure_background_loop()
    data = data or {}
    room_code = (data.get('room_code') or '').strip().upper()
    player_id = (data.get('player_id') or '').strip()
    if not room_code or not player_id:
        return
    sio_join_room(room_code)
    _sid_map[request.sid] = {'room_code': room_code, 'player_id': player_id}
    try:
        room = room_manager.get_room_state(room_code)
        emit('room_state', room)
    except RoomError as err:
        emit('room_error', {'error': err.message})


@socketio.on('leave_room_channel')
def on_leave_room_channel(data):
    data = data or {}
    room_code = (data.get('room_code') or '').strip().upper()
    if room_code:
        sio_leave_room(room_code)
    _sid_map.pop(request.sid, None)


@socketio.on('disconnect')
def on_disconnect():
    info = _sid_map.pop(request.sid, None)
    if not info:
        return
    room, notice = room_manager.handle_disconnect(info['room_code'], info['player_id'])
    if room:
        socketio.emit('room_state', room, to=room['room_code'])
        if notice:
            socketio.emit('room_notice', {'room_code': room['room_code'], 'message': notice}, to=room['room_code'])


if __name__ == '__main__':
    ensure_background_loop()
    port = int(os.environ.get('PORT', '5050'))
    print('=' * 52, flush=True)
    print('  QuizGo 伺服器已啟動！', flush=True)
    print(f'  資料庫模式：{config.DB_TYPE.upper()}', flush=True)
    print(f'  本機連線網址：http://127.0.0.1:{port}', flush=True)
    print('=' * 52, flush=True)
    socketio.run(app, host='0.0.0.0', port=port, debug=False)
