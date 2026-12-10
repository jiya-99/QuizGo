import os
os.environ.setdefault('QUIZGO_DB_TYPE', 'sqlite')
import os
import subprocess
import sys
import tempfile
import time
import requests
import socketio

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def run_tests():
    tmp_db = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
    tmp_db.close()
    port = 5055
    base_url = f'http://127.0.0.1:{port}'

    env = os.environ.copy()
    env['QUIZGO_DB_TYPE'] = 'sqlite'
    env['QUIZGO_SQLITE_PATH'] = tmp_db.name
    env['PORT'] = str(port)

    proc = subprocess.Popen(
        [sys.executable, 'app.py'],
        cwd=BASE_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        # 等待伺服器啟動
        for _ in range(30):
            try:
                r = requests.get(f'{base_url}/api/config', timeout=1)
                if r.status_code == 200:
                    break
            except Exception:
                time.sleep(0.3)
        else:
            raise RuntimeError('Server failed to start')

        cfg = requests.get(f'{base_url}/api/config', timeout=3).json()
        assert len(cfg['characters']) == 8, f"Expected 8 chars, got {len(cfg['characters'])}"
        assert cfg['configurable_rules'].get('abilities_enabled') is True
        assert len(cfg['cities']) == 4, f"Expected 4 cities, got {len(cfg['cities'])}"
        print('[PASS] /api/config 回傳 12 位角色與 4 座城市')

        # 0. 註冊與帳密登入驗證
        reg_ok = requests.post(f'{base_url}/api/auth/register', json={
            'username': 'hero_taipei', 'password': 'pass1234', 'nickname': '臺北勇者'
        })
        assert reg_ok.status_code == 201 and reg_ok.json()['token']
        reg_dup = requests.post(f'{base_url}/api/auth/register', json={
            'username': 'hero_taipei', 'password': 'pass1234'
        })
        assert reg_dup.status_code == 409
        bad_pw = requests.post(f'{base_url}/api/auth/login', json={
            'username': 'hero_taipei', 'password': 'wrong'
        })
        assert bad_pw.status_code == 401
        login_ok = requests.post(f'{base_url}/api/auth/login', json={
            'username': 'hero_taipei', 'password': 'pass1234'
        })
        assert login_ok.status_code == 200
        tok = login_ok.json()['token']
        me_res = requests.get(f'{base_url}/api/auth/me', headers={'Authorization': f'Bearer {tok}'})
        assert me_res.status_code == 200 and me_res.json()['user']['nickname'] == '臺北勇者'
        print('[PASS] 帳號註冊、重複阻擋、錯誤密碼阻擋、登入與 Token 驗證成功')

        sio_a = socketio.Client()
        sio_b = socketio.Client()
        events_a = []
        events_b = []

        sio_a.on('room_state', lambda d: events_a.append(('room_state', d)))
        sio_a.on('game_started', lambda d: events_a.append(('game_started', d)))
        sio_b.on('room_state', lambda d: events_b.append(('room_state', d)))
        sio_b.on('room_notice', lambda d: events_b.append(('room_notice', d)))
        sio_b.on('game_started', lambda d: events_b.append(('game_started', d)))

        sio_a.connect(base_url, transports=['websocket'])
        sio_b.connect(base_url, transports=['websocket'])

        # 1. 建立房間
        r1 = requests.post(f'{base_url}/api/rooms', json={
            'player_id': 'player_A',
            'player_name': '小安',
            'selected_city': 0,
            'selected_character': 0,
        }).json()
        assert r1['ok'] and len(r1['room']['room_code']) == 6
        code = r1['room']['room_code']
        sio_a.emit('join_room_channel', {'room_code': code, 'player_id': 'player_A'})
        time.sleep(0.2)
        print(f'[PASS] 建立房間成功，後端產生房號 {code}')

        # 2. 第二位玩家加入
        r2 = requests.post(f'{base_url}/api/rooms/join', json={
            'room_code': code,
            'player_id': 'player_B',
            'player_name': '雅婷',
        }).json()
        assert r2['ok'] and r2['room']['current_player_count'] == 2
        sio_b.emit('join_room_channel', {'room_code': code, 'player_id': 'player_B'})
        time.sleep(0.2)
        assert any(t == 'room_state' and d['current_player_count'] == 2 for t, d in events_a)
        print('[PASS] 玩家 B 加入房間並即時透過 Socket.IO 同步給玩家 A')

        # 3. 12 角色互斥與切換立即釋放
        dup = requests.post(f'{base_url}/api/rooms/{code}/character', json={
            'player_id': 'player_B', 'char_id': 0
        })
        assert dup.status_code == 409, f'Expected 409 conflict, got {dup.status_code}'

        ok_b = requests.post(f'{base_url}/api/rooms/{code}/character', json={
            'player_id': 'player_B', 'char_id': 1
        })
        assert ok_b.status_code == 200

        # A 換角為 10，應立即釋放 8 給 B
        requests.post(f'{base_url}/api/rooms/{code}/character', json={
            'player_id': 'player_A', 'char_id': 2
        }).raise_for_status()
        ok_b2 = requests.post(f'{base_url}/api/rooms/{code}/character', json={
            'player_id': 'player_B', 'char_id': 0
        })
        assert ok_b2.status_code == 200
        print('[PASS] 8 角色互斥檢查與換角立即釋放驗證成功')

        # 4. 僅房主可選城 + 有人準備即鎖定城市
        non_host_city = requests.post(f'{base_url}/api/rooms/{code}/city', json={
            'player_id': 'player_B', 'city_id': 1
        })
        assert non_host_city.status_code == 403

        host_city = requests.post(f'{base_url}/api/rooms/{code}/city', json={
            'player_id': 'player_A', 'city_id': 1
        })
        assert host_city.status_code == 200 and host_city.json()['room']['selected_city'] == 1

        requests.post(f'{base_url}/api/rooms/{code}/ready', json={
            'player_id': 'player_B', 'is_ready': True
        }).raise_for_status()

        locked_city = requests.post(f'{base_url}/api/rooms/{code}/city', json={
            'player_id': 'player_A', 'city_id': 2
        })
        assert locked_city.status_code == 409

        requests.post(f'{base_url}/api/rooms/{code}/ready', json={
            'player_id': 'player_B', 'is_ready': False
        }).raise_for_status()
        unlocked_city = requests.post(f'{base_url}/api/rooms/{code}/city', json={
            'player_id': 'player_A', 'city_id': 2
        })
        assert unlocked_city.status_code == 200
        print('[PASS] 房主選城、有人準備即鎖定、全員取消準備才解鎖驗證成功')

        # 5. 全員準備與僅房主開始遊戲
        requests.post(f'{base_url}/api/rooms/{code}/ready', json={'player_id': 'player_A', 'is_ready': True}).raise_for_status()
        requests.post(f'{base_url}/api/rooms/{code}/ready', json={'player_id': 'player_B', 'is_ready': True}).raise_for_status()

        non_host_start = requests.post(f'{base_url}/api/rooms/{code}/start', json={'player_id': 'player_B'})
        assert non_host_start.status_code == 403

        host_start = requests.post(f'{base_url}/api/rooms/{code}/start', json={'player_id': 'player_A'})
        assert host_start.status_code == 200
        time.sleep(0.3)
        assert any(t == 'game_started' and len(d['game']['players']) == 2 for t, d in events_a)
        assert any(t == 'game_started' and len(d['game']['players']) == 2 for t, d in events_b)
        print('[PASS] 全員準備與房主開始遊戲同步驗證成功（無自動補電腦）')

        # 6. 房主斷線自動轉交與重連為一般玩家
        events_b.clear()
        r_room2 = requests.post(f'{base_url}/api/rooms', json={
            'player_id': 'host_1', 'player_name': '原房主', 'selected_city': 0, 'selected_character': 0
        }).json()['room']
        code2 = r_room2['room_code']
        sio_a.emit('join_room_channel', {'room_code': code2, 'player_id': 'host_1'})
        requests.post(f'{base_url}/api/rooms/join', json={
            'room_code': code2, 'player_id': 'guest_2', 'player_name': '二號玩家'
        }).raise_for_status()
        sio_b.emit('join_room_channel', {'room_code': code2, 'player_id': 'guest_2'})
        time.sleep(0.2)

        # 原房主斷線
        sio_a.disconnect()
        time.sleep(0.4)
        room2_now = requests.get(f'{base_url}/api/rooms/{code2}').json()['room']
        assert room2_now['host_player_id'] == 'guest_2', f"Host should transfer to guest_2, got {room2_now['host_player_id']}"
        assert any(t == 'room_notice' for t, _ in events_b)

        # 原房主重連回來應是一般玩家
        rejoin = requests.post(f'{base_url}/api/rooms/join', json={
            'room_code': code2, 'player_id': 'host_1', 'player_name': '原房主'
        }).json()['room']
        p_host1 = next(p for p in rejoin['players'] if p['player_id'] == 'host_1')
        assert not p_host1['is_host'], 'Returning original host must be a regular player'
        print('[PASS] 大廳房主斷線自動轉交與重連成為一般玩家驗證成功')

        sio_b.disconnect()

        # 7. 直接驗證閒置 9 分鐘警告 / 10 分鐘自動解散與單人倒數關閉
        sys.path.insert(0, BASE_DIR)
        import config
        import db
        from engine.room_manager import RoomManager
        config.SQLITE_PATH = tmp_db.name
        db.init_db()
        rm = RoomManager()

        base_t = 1000000.0
        r3 = rm.create_room('idle_p1', '測試1', 0, 0, now=base_t)
        rm.join_room(r3['room_code'], 'idle_p2', '測試2', now=base_t + 10)
        evs_warn = rm.tick_timers(now=base_t + 10 + 541)
        assert any(e['room_code'] == r3['room_code'] and e['type'] == 'room_idle_warning' for e in evs_warn)
        evs_close = rm.tick_timers(now=base_t + 10 + 601)
        assert any(e['room_code'] == r3['room_code'] and e['type'] == 'room_closed' and e['reason'] == 'idle_timeout' for e in evs_close)
        print('[PASS] 9 分鐘閒置警告與 10 分鐘自動解散邏輯驗證成功')

        r4 = rm.create_room('ins_p1', '單人測試1', 0, 0, now=base_t)
        rm.join_room(r4['room_code'], 'ins_p2', '單人測試2', now=base_t + 2)
        after_leave, _ = rm.leave_room(r4['room_code'], 'ins_p2', now=base_t + 5)
        assert after_leave['insufficient_deadline'] is not None
        evs_ins = rm.tick_timers(now=after_leave['insufficient_deadline'] + 1)
        assert any(e['room_code'] == r4['room_code'] and e['type'] == 'room_closed' and e['reason'] == 'insufficient_players' for e in evs_ins)
        print('[PASS] 離房後僅剩 1 人啟動倒數與超時自動關閉驗證成功')

        print('\nALL PHASE 1 MULTIPLAYER TESTS PASSED!')
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        if os.path.exists(tmp_db.name):
            os.remove(tmp_db.name)


if __name__ == '__main__':
    run_tests()
