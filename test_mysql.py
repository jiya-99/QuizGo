import os
import sys
import time

os.environ['QUIZGO_DB_TYPE'] = 'mysql'

import config
import db
from engine.auth import login_user, register_user
from engine.room_manager import RoomManager


def main():
    print('=== QuizGo XAMPP MySQL 連線測試 ===')
    print(
        f"目標主機：{config.MYSQL_CONFIG['host']}:{config.MYSQL_CONFIG['port']} "
        f"| 使用者：{config.MYSQL_CONFIG['user']} | 資料庫：{config.MYSQL_CONFIG['database']}"
    )

    try:
        import pymysql  # noqa: F401
    except ImportError:
        print('[FAIL] 尚未安裝 pymysql，請先執行：pip install pymysql')
        sys.exit(1)

    try:
        db.init_db()
        print('[PASS] 成功連線 MySQL，並已自動確認資料庫與資料表存在')
    except Exception as exc:
        print(f'[FAIL] 無法連線 MySQL：{exc}')
        print('請確認：')
        print('  1. XAMPP 控制面板已點擊 MySQL 的「Start」（顯示綠底 Running）')
        print('  2. MySQL 連接埠為 3306（若有更改密碼或埠號，請設定 MYSQL_PASSWORD / MYSQL_PORT）')
        sys.exit(1)

    conn = db.get_conn()
    try:
        cur = conn.cursor()
        cur.execute('SHOW TABLES')
        tables = [list(r.values())[0] for r in cur.fetchall()]
        print(f'[PASS] 目前資料表：{", ".join(tables)}')
        for req in ('users', 'game_rooms', 'room_players', 'games', 'game_events', 'game_results'):
            assert req in tables, f'缺少資料表：{req}'
    finally:
        conn.close()

    # 測試註冊、登入、建房與退房並清理測試資料
    test_user = f'mysql_test_{int(time.time())}'
    user_info, token = register_user(test_user, '1234', 'MySQL測試員')
    assert user_info['username'] == test_user and token
    login_info, _ = login_user(test_user, '1234')
    assert login_info['player_id'] == user_info['player_id']
    print(f'[PASS] 帳號註冊與登入寫入 MySQL 成功（{test_user}）')

    rm = RoomManager()
    room = rm.create_room(user_info['player_id'], user_info['nickname'], selected_city=0, selected_character=0)
    code = room['room_code']
    rm.leave_room(code, user_info['player_id'])
    print(f'[PASS] 建立與離開房間寫入 MySQL 成功（房號 {code}）')

    conn = db.get_conn()
    try:
        cur = conn.cursor()
        cur.execute('DELETE FROM game_rooms WHERE room_code = %s', (code,))
        cur.execute('DELETE FROM users WHERE username = %s', (test_user,))
    finally:
        conn.close()

    print('\nALL MYSQL TESTS PASSED! 可以直接使用 MySQL 模式啟動遊戲。')


if __name__ == '__main__':
    main()
