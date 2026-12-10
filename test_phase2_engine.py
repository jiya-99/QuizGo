import os

os.environ.setdefault('QUIZGO_DB_TYPE', 'sqlite')

import db
from engine.game_engine import GameEngine
from engine.room_manager import RoomManager


def run_tests():
    if os.path.exists('quizgo.db'):
        os.remove('quizgo.db')
    db.init_db()
    rm = RoomManager()
    ge = GameEngine()

    # 1. 建立 2 人房間（玩家 A: 單車騎士=5, 玩家 B: 臺灣黑熊=0）
    r = rm.create_room('p_a', '騎士A', selected_city=0, selected_character=5)
    code = r['room_code']
    rm.join_room(code, 'p_b', '黑熊B')
    rm.select_character(code, 'p_b', 0)
    rm.set_ready(code, 'p_a', True)
    rm.set_ready(code, 'p_b', True)
    _, start_payload = rm.start_game(code, 'p_a')
    g = ge.register_started_game(code, start_payload)
    assert g['phase'] == 'wait_roll'
    assert g['round'] == 1
    assert len(g['players']) == 2
    print('[PASS] 多人開局初始化成功，進入第 1 回合 wait_roll')

    # 2. 單車騎士發動 +1 步技能並擲骰 1 -> 實走 2 格，或直接擲骰 1 踩到地標(西門町=1)
    g = ge.use_skill(code, 'p_a')
    assert g['players'][0]['extra_step_armed'] is True
    assert g['players'][0]['skill_uses_left'] == 1
    g = ge.roll_dice(code, 'p_a', fixed_steps=2)  # 2 + 1 = 3 -> 龍山寺(t='c')
    assert g['players'][0]['pos'] == 3
    assert g['phase'] == 'wait_question'
    assert 'correct_index' not in g['pending_question']
    print('[PASS] 單車騎士 +1 步技能與後端擲骰移動驗證成功（題目已隱藏正解）')

    # 3. 取得後端正解並答對購地（8 折 = 150 * 0.8 = 120，但初始 100 + 答對 15 = 115，測試不足或足夠）
    # 先給玩家 A 加上測試金幣以驗證 8 折購地與黑熊免過路費
    ge._games[code]['players'][0]['coins'] = 200
    correct_idx = ge._games[code]['pending_question']['correct_index']
    g = ge.submit_answer(code, 'p_a', correct_idx)
    assert g['phase'] == 'wait_buy'
    assert g['pending_property']['cost'] == 120  # 150 * 0.8
    g = ge.confirm_property(code, 'p_a', True)
    assert g['owners'][3]['o'] == 0 and g['owners'][3]['l'] == 1
    assert g['current_turn_idx'] == 1
    print('[PASS] 答對 8 折購地驗證成功，回合切換至玩家 B')

    # 4. 玩家 B（臺灣黑熊）擲出 3 點踩到玩家 A 的龍山寺 -> 觸發免過路費選擇
    g = ge.roll_dice(code, 'p_b', fixed_steps=3)
    assert g['players'][1]['pos'] == 3
    assert g['phase'] == 'wait_toll_choice'
    g = ge.use_skill(code, 'p_b')
    assert g['players'][1]['coins'] == 100  # 過路費成功免除
    assert g['players'][1]['skill_uses_left'] == 0
    assert g['current_turn_idx'] == 0
    print('[PASS] 臺灣黑熊主動技能免除過路費驗證成功')

    # 5. 模擬推進至第 8 回合結束結算與再來一局
    ge._games[code]['round'] = 8
    ge._games[code]['current_turn_idx'] = 1
    ge._games[code]['phase'] = 'wait_roll'
    ge._advance_turn(ge._games[code])
    g = ge.get_public_state(code)
    assert g['phase'] == 'ended'
    assert g['rankings'] and len(g['rankings']) == 2
    res = ge.rematch(code, 'p_a')
    assert res['ok'] is True
    room_after = rm.get_room_state(code)
    assert room_after['room_status'] == 'waiting'
    print('[PASS] 8 回合結算排行榜與再來一局重置大廳驗證成功')

    print('\nALL PHASE 2 ENGINE TESTS PASSED!')


if __name__ == '__main__':
    run_tests()
