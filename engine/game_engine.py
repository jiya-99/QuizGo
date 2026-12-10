# -*- coding: utf-8 -*-
"""QuizGo 第二階段：後端權威多人對局引擎（回合、擲骰、答題、購地、8 角色技能、事件、搶答對決、結算）"""
import json
import random
import threading
import time

import config
import db
from engine.game_data import CITY_LAYOUTS, QUESTIONS

_lock = threading.RLock()

CARDS_META = {
    'shield': {'id': 'shield', 'name': '免稅護盾卡', 'icon': '🛡️', 'desc': '踩到對手領地時自動抵銷 1 次過路費'},
    'double': {'id': 'double', 'name': '知識加倍卡', 'icon': '⚡', 'desc': '回合前使用，下一次答題得分加倍 (+20⭐)'},
    'snatch': {'id': 'snatch', 'name': '地產搶奪卡', 'icon': '🏴‍☠️', 'desc': '回合前使用，搶奪對手 1 座最低階領地'},
}


class GameError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _q(sql):
    return sql.replace('?', '%s') if config.DB_TYPE == 'mysql' else sql


def _row_to_dict(row):
    if row is None:
        return None
    return dict(row)


class GameEngine:
    def __init__(self):
        self.cfg = config.load_game_config()
        self.rules = self.cfg['configurable_rules']
        self.economy = self.cfg['economy']
        self.chars = {c['id']: c for c in self.cfg['characters']}
        self._games = {}  # room_code -> full server state dict

    def register_started_game(self, room_code, game_payload):
        """由 start_game 建立遊戲後初始化完整對局狀態並寫入資料庫。"""
        room_code = room_code.upper()
        city_id = int(game_payload['city_id'])
        city = CITY_LAYOUTS[city_id]
        with _lock:
            players = []
            for p in game_payload['players']:
                ch_id = int(p['char_id'])
                ch_cfg = self.chars.get(ch_id, {})
                ab = ch_cfg.get('ability', {})
                players.append({
                    'player_id': p['player_id'],
                    'player_name': p['player_name'],
                    'char_id': ch_id,
                    'pos': 0,
                    'coins': int(self.economy['initial_coins']),
                    'score': 0,
                    'streak': 0,
                    'is_host': bool(p.get('is_host')),
                    'skill_uses_left': int(ab.get('max_uses', 0)) if ab.get('trigger') == 'active' else -1,
                    'extra_step_armed': False,
                    'card': None,
                    'double_next': False,
                })

            state = {
                'game_id': game_payload['game_id'],
                'room_code': room_code,
                'city_id': city_id,
                'round': 1,
                'max_rounds': int(self.rules['max_rounds']),
                'current_turn_idx': 0,
                'phase': 'wait_roll',  # wait_roll, wait_question, wait_buy, wait_upgrade, wait_toll_choice, wait_event_choice, wait_displacement_choice, wait_duel, ended
                'seq': 1,
                'last_dice': None,
                'players': players,
                'owners': [{'o': -1, 'l': 0} for _ in range(20)],
                'used_q_indices': [],
                'pending_question': None,
                'pending_property': None,
                'pending_toll': None,
                'pending_event': None,
                'pending_displacement': None,
                'pending_duel': None,
                'pending_merchant': None,
                'phase_deadline': None,
                'rankings': None,
                'logs': [f"🎉 多人連線對局開始！城市：{city['name']}（{city['theme']}），共 {len(players)} 位真人玩家參戰！"],
                'last_action': None,
            }
            self._set_deadline(state)
            self._games[room_code] = state
            self._persist_state(state)
            return self.get_public_state(room_code)

    def _load_game(self, room_code):
        room_code = (room_code or '').strip().upper()
        if room_code in self._games:
            return self._games[room_code]
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                _q(
                    'SELECT g.* FROM games g '
                    'JOIN game_rooms r ON r.room_id = g.room_id '
                    'WHERE r.room_code = ? ORDER BY g.game_id DESC LIMIT 1'
                ),
                (room_code,),
            )
            row = _row_to_dict(cur.fetchone())
            if not row:
                raise GameError('找不到進行中的對局', 404)
            state = json.loads(row['state_json'])
            if 'owners' not in state:
                raise GameError('對局狀態尚未初始化', 400)
            self._games[room_code] = state
            return state
        finally:
            conn.close()

    def _persist_state(self, state):
        cur_player = state['players'][state['current_turn_idx']]['player_id'] if state['players'] else None
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                _q('UPDATE games SET game_status = ?, current_round = ?, current_player_id = ?, state_json = ?, seq = ? WHERE game_id = ?'),
                (
                    'ended' if state['phase'] == 'ended' else 'playing',
                    state['round'],
                    cur_player,
                    json.dumps(state, ensure_ascii=False),
                    state['seq'],
                    state['game_id'],
                ),
            )
            if config.DB_TYPE != 'mysql':
                conn.commit()
        finally:
            conn.close()

    def _record_event(self, state, player_id, event_type, text):
        state['logs'].insert(0, text)
        state['logs'] = state['logs'][:40]
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                _q('INSERT INTO game_events (game_id, player_id, event_type, event_result, created_at) VALUES (?, ?, ?, ?, ?)'),
                (state['game_id'], player_id, event_type, text, time.time()),
            )
            if config.DB_TYPE != 'mysql':
                conn.commit()
        finally:
            conn.close()

    def _cur_player(self, state):
        return state['players'][state['current_turn_idx']]

    def _require_turn(self, state, player_id):
        if state['phase'] == 'ended':
            raise GameError('本局遊戲已結束', 400)
        cp = self._cur_player(state)
        if cp['player_id'] != player_id:
            raise GameError('目前不是你的回合', 403)
        return cp

    def _pick_question(self, state):
        pool = QUESTIONS[state['city_id']]
        used = set(state['used_q_indices'])
        avail = [i for i in range(len(pool)) if i not in used]
        if not avail:
            state['used_q_indices'] = []
            avail = list(range(len(pool)))
        q_idx = random.choice(avail)
        state['used_q_indices'].append(q_idx)
        raw = pool[q_idx]
        opts = [{'txt': raw[i], 'ok': i == 1} for i in range(1, 5)]
        random.shuffle(opts)
        correct_idx = next(i for i, o in enumerate(opts) if o['ok'])
        return {
            'q_idx': q_idx,
            'prompt': raw[0],
            'options': [o['txt'] for o in opts],
            'correct_index': correct_idx,
            'eliminated': [],
        }

    def _compute_rankings(self, state):
        tp = self.economy['scoring']['territory_points']
        div = int(self.economy['scoring']['coin_bonus_divisor'])
        cap = int(self.economy['scoring']['coin_bonus_cap'])
        rows = []
        for idx, p in enumerate(state['players']):
            land_pts = sum(int(tp[str(o['l'])]) for o in state['owners'] if o['o'] == idx and o['l'] > 0)
            asset_pts = min(p['coins'] // div, cap)
            total = p['score'] + land_pts + asset_pts
            rows.append({
                'player_id': p['player_id'],
                'player_name': p['player_name'],
                'char_id': p['char_id'],
                'score': p['score'],
                'land_pts': land_pts,
                'asset_pts': asset_pts,
                'coins': p['coins'],
                'total': total,
            })
        rows.sort(key=lambda r: (r['total'], r['score'], r['coins']), reverse=True)
        max_land = max((x['land_pts'] for x in rows), default=0)
        max_coins = max((x['coins'] for x in rows), default=0)
        for rank, r in enumerate(rows, 1):
            r['rank'] = rank
            if rank == 1:
                r['title_name'] = '城市知識領主'
            elif rank == 2:
                if r['land_pts'] > 0 and r['land_pts'] == max_land:
                    r['title_name'] = '城市地產大亨'
                elif r['coins'] > 0 and r['coins'] == max_coins:
                    r['title_name'] = '黃金大旅商'
                else:
                    r['title_name'] = '博學冒險家'
            elif rank == 3:
                r['title_name'] = '城市探索菁英'
            else:
                r['title_name'] = '潛力新星旅人'
        return rows

    def _set_deadline(self, state, now=None):
        now = time.time() if now is None else now
        ph = state.get('phase')
        if ph == 'ended':
            state['phase_deadline'] = None
        elif ph == 'wait_roll':
            state['phase_deadline'] = now + 25
        elif ph == 'wait_question' and state.get('pending_question'):
            state['phase_deadline'] = now + int(state['pending_question'].get('time_limit', 15)) + 2
        elif ph == 'wait_duel' and state.get('pending_duel'):
            state['phase_deadline'] = now + int(state['pending_duel'].get('time_limit', 12)) + 2
        else:
            state['phase_deadline'] = now + 20

    def _advance_turn(self, state):
        state['pending_question'] = None
        state['pending_property'] = None
        state['pending_toll'] = None
        state['pending_event'] = None
        state['pending_displacement'] = None
        state['pending_duel'] = None
        state['pending_merchant'] = None

        nxt = (state['current_turn_idx'] + 1) % len(state['players'])
        if nxt == 0:
            state['round'] += 1
        if state['round'] > state['max_rounds']:
            state['phase'] = 'ended'
            state['phase_deadline'] = None
            state['rankings'] = self._compute_rankings(state)
            self._save_results(state)
            return
        state['current_turn_idx'] = nxt
        state['phase'] = 'wait_roll'
        self._set_deadline(state)

    def _save_results(self, state):
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(_q('UPDATE games SET ended_at = ? WHERE game_id = ?'), (time.time(), state['game_id']))
            for r in state['rankings'] or []:
                cur.execute(
                    _q(
                        'INSERT INTO game_results '
                        '(game_id, player_id, knowledge_points, territory_points, asset_points, total_score, rank_no, title_name, final_status) '
                        'VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)'
                    ),
                    (
                        state['game_id'],
                        r['player_id'],
                        r['score'],
                        r['land_pts'],
                        r['asset_pts'],
                        r['total'],
                        r['rank'],
                        r.get('title_name') or ('城市知識領主' if r['rank'] == 1 else '城市旅人'),
                        'finished',
                    ),
                )
            if config.DB_TYPE != 'mysql':
                conn.commit()
        finally:
            conn.close()

    def _apply_toll_payment(self, state, payer_idx, owner_idx, fee, tile_name):
        payer = state['players'][payer_idx]
        owner = state['players'][owner_idx]
        # 若城市幣不足，依 tile_index 由小到大自動變賣地產（半價退款）
        while payer['coins'] < fee:
            owned_tiles = [i for i, o in enumerate(state['owners']) if o['o'] == payer_idx and o['l'] > 0]
            if not owned_tiles:
                break
            sell_idx = owned_tiles[0]  # tile_index_asc
            base_price = CITY_LAYOUTS[state['city_id']]['layout'][sell_idx].get('price') or CITY_LAYOUTS[state['city_id']]['base_price']
            refund = round(base_price * float(self.economy['sell_refund_ratio']))
            state['owners'][sell_idx] = {'o': -1, 'l': 0}
            payer['coins'] += refund
            tname = CITY_LAYOUTS[state['city_id']]['layout'][sell_idx]['n']
            self._record_event(state, payer['player_id'], 'auto_sell', f"🏚️ {payer['player_name']} 因城市幣不足，變賣「{tname}」換得 {refund}💰")
        paid = min(fee, payer['coins'])
        payer['coins'] -= paid
        owner['coins'] += paid
        msg = f"💸 {payer['player_name']} 在「{tile_name}」支付給 {owner['player_name']} 過路費 {paid}💰"
        self._record_event(state, payer['player_id'], 'toll', msg)
        state['last_action'] = {'type': 'toll', 'message': msg, 'paid': paid}

    def get_public_state(self, room_code):
        with _lock:
            state = self._load_game(room_code)
            pub = json.loads(json.dumps(state))
            if pub.get('pending_question'):
                pub['pending_question'].pop('correct_index', None)
            if pub.get('pending_duel'):
                pub['pending_duel'].pop('correct_index', None)
            return pub

    def roll_dice(self, room_code, player_id, fixed_steps=None):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if state['phase'] != 'wait_roll':
                raise GameError('目前不在擲骰階段', 400)

            base_roll = int(fixed_steps) if fixed_steps in (1, 2, 3, 4, 5, 6) else random.randint(1, 6)
            extra = 1 if cp['extra_step_armed'] else 0
            cp['extra_step_armed'] = False
            steps = base_roll + extra
            state['last_dice'] = {'player_id': player_id, 'dice': base_roll, 'extra': extra, 'total': steps}

            old_pos = cp['pos']
            passed_start = (old_pos + steps) >= 20
            cp['pos'] = (old_pos + steps) % 20
            if passed_start:
                bonus = int(self.economy['start_pass_bonus'])
                cp['coins'] += bonus
                self._record_event(state, player_id, 'pass_start', f"🏁 {cp['player_name']} 經過起點，領取 +{bonus}💰！")

            city = CITY_LAYOUTS[state['city_id']]
            tile = city['layout'][cp['pos']]
            tile_name = tile['n']
            p_idx = state['current_turn_idx']
            ow = state['owners'][cp['pos']]

            if tile['t'] == 's':
                msg = f"🏁 {cp['player_name']} 擲出 {steps} 點抵達起點！"
                self._record_event(state, player_id, 'land_start', msg)
                state['last_action'] = {'type': 'start', 'message': msg}
                self._advance_turn(state)

            elif tile['t'] == 'c':
                if ow['o'] >= 0 and ow['o'] != p_idx:
                    fee = int(self.economy['fixed_toll_amount'][str(ow['l'])])
                    owner_p = state['players'][ow['o']]
                    if cp.get('card') == 'shield':
                        cp['card'] = None
                        msg = f"🛡️ {cp['player_name']} 觸發「免稅護盾卡」，抵銷了「{tile_name}」過路費 {fee}💰！"
                        self._record_event(state, player_id, 'card_shield', msg)
                        state['last_action'] = {'type': 'card', 'message': msg}
                        self._advance_turn(state)
                    elif cp['char_id'] == 0 and cp['skill_uses_left'] > 0:
                        state['phase'] = 'wait_toll_choice'
                        state['pending_toll'] = {
                            'tile_index': cp['pos'],
                            'tile_name': tile_name,
                            'owner_idx': ow['o'],
                            'owner_name': owner_p['player_name'],
                            'fee': fee,
                        }
                        state['last_action'] = {'type': 'toll_choice', 'message': f"🐻 {cp['player_name']} 踩到 {owner_p['player_name']} 的「{tile_name}」"}
                    else:
                        self._apply_toll_payment(state, p_idx, ow['o'], fee, tile_name)
                        self._advance_turn(state)

                elif ow['o'] == p_idx and ow['l'] >= 3:
                    msg = f"🏯 {cp['player_name']} 巡視自己的最高等級城堡「{tile_name}」！"
                    self._record_event(state, player_id, 'max_castle', msg)
                    state['last_action'] = {'type': 'info', 'message': msg}
                    self._advance_turn(state)
                else:
                    q = self._pick_question(state)
                    sec = int(self.rules['answer_seconds']) + (5 if cp['char_id'] == 4 else 0)
                    state['phase'] = 'wait_question'
                    state['pending_question'] = {
                        **q,
                        'tile_index': cp['pos'],
                        'tile_name': tile_name,
                        'is_upgrade': ow['o'] == p_idx,
                        'time_limit': sec,
                    }
                    state['last_action'] = {'type': 'question', 'message': f"📍 {cp['player_name']} 抵達「{tile_name}」，開始答題！"}

            elif tile['t'] == 'e':
                ev = random.choice(city['events'])
                if ev['type'] == 'choice':
                    discount = 0.8 if cp['char_id'] == 7 else 1.0
                    choices = []
                    for ch_opt in ev['choices']:
                        c_copy = dict(ch_opt)
                        c_copy['cost'] = int(round(ch_opt['cost'] * discount))
                        if 'coin_delta' in c_copy and c_copy['coin_delta'] < 0:
                            c_copy['coin_delta'] = -c_copy['cost']
                        choices.append(c_copy)
                    state['phase'] = 'wait_event_choice'
                    state['pending_event'] = {'title': ev['title'], 'desc': ev['desc'], 'choices': choices}
                    state['last_action'] = {'type': 'event_choice', 'message': f"🎪 {cp['player_name']} 觸發「{ev['title']}」"}

                elif ev['type'] == 'instant':
                    coin_d = int(ev.get('coin_delta', 0))
                    score_d = int(ev.get('score_delta', 0))
                    if cp['char_id'] == 1:  # 梅花鹿獎勵 +20%
                        if coin_d > 0:
                            coin_d = int(round(coin_d * 1.2))
                        if score_d > 0:
                            score_d = int(round(score_d * 1.2))
                    if cp['char_id'] == 3 and coin_d < 0:  # 綠蠵龜損失 -15%
                        coin_d = -int(round(abs(coin_d) * 0.85))
                    cp['coins'] = max(0, cp['coins'] + coin_d)
                    cp['score'] += score_d
                    msg = f"🎪 {cp['player_name']} 觸發「{ev['title']}」（{f'+{coin_d}💰 ' if coin_d>0 else ''}{f'+{score_d}⭐' if score_d>0 else ''}）"
                    self._record_event(state, player_id, 'event_instant', msg)
                    state['last_action'] = {'type': 'event_result', 'title': ev['title'], 'message': msg}
                    self._advance_turn(state)

                else:  # move / to_start
                    if cp['char_id'] == 2 and cp['skill_uses_left'] > 0:
                        state['phase'] = 'wait_displacement_choice'
                        state['pending_displacement'] = {
                            'title': ev['title'],
                            'desc': ev['desc'],
                            'type': ev['type'],
                            'delta': int(ev.get('delta', 0)),
                        }
                        state['last_action'] = {'type': 'displacement_choice', 'message': f"🧭 {cp['player_name']} 遭遇「{ev['title']}」"}
                    else:
                        self._apply_displacement(state, cp, ev['type'], int(ev.get('delta', 0)), ev['title'])
                        self._advance_turn(state)

            elif tile['t'] == 'f':
                opponents = [p for i, p in enumerate(state['players']) if i != p_idx]
                if not cp.get('card') and random.random() < 0.45:
                    state['phase'] = 'wait_merchant'
                    state['pending_merchant'] = {'cost': 50, 'cards': list(CARDS_META.values())}
                    msg = f"🧳 {cp['player_name']} 遇見神秘旅商，可花費 50💰 抽取特殊道具卡！"
                    self._record_event(state, player_id, 'merchant', msg)
                    state['last_action'] = {'type': 'merchant', 'message': msg}
                elif not opponents:
                    cp['coins'] += 35
                    msg = f"🏗️ {cp['player_name']} 獲得觀光補助 +35💰"
                    self._record_event(state, player_id, 'chance', msg)
                    state['last_action'] = {'type': 'info', 'message': msg}
                    self._advance_turn(state)
                else:
                    op = random.choice(opponents)
                    q = self._pick_question(state)
                    state['phase'] = 'wait_duel'
                    state['pending_duel'] = {
                        **q,
                        'challenger_id': cp['player_id'],
                        'challenger_name': cp['player_name'],
                        'opponent_id': op['player_id'],
                        'opponent_name': op['player_name'],
                        'answers': {},
                        'time_limit': int(self.rules['duel_seconds']),
                    }
                    msg = f"⚔️ {cp['player_name']} 與 {op['player_name']} 展開知識搶答對決！"
                    self._record_event(state, player_id, 'duel_start', msg)
                    state['last_action'] = {'type': 'duel', 'message': msg}

            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def _apply_displacement(self, state, cp, ev_type, delta, title):
        if ev_type == 'to_start':
            cp['pos'] = 0
            msg = f"🏮 {cp['player_name']} 遭遇「{title}」，退回起點！"
        else:
            if cp['char_id'] == 1 and delta < 0:  # 梅花鹿少退 1 格
                delta = min(0, delta + 1)
            cp['pos'] = (cp['pos'] + 20 + delta) % 20
            msg = f"🚧 {cp['player_name']} 遭遇「{title}」，移動 {delta} 格！"
        self._record_event(state, cp['player_id'], 'displacement', msg)
        state['last_action'] = {'type': 'event_result', 'title': title, 'message': msg}

    def use_skill(self, room_code, player_id):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if cp['skill_uses_left'] <= 0:
                raise GameError('本局技能次數已用完或此角色為被動技能', 400)

            ch_id = cp['char_id']
            if ch_id == 5 and state['phase'] == 'wait_roll':
                if cp['extra_step_armed']:
                    raise GameError('已啟用本次多走 1 步', 400)
                cp['skill_uses_left'] -= 1
                cp['extra_step_armed'] = True
                msg = f"🚴 {cp['player_name']} 啟動「多走 1 步」技能！（剩餘 {cp['skill_uses_left']} 次）"
                self._record_event(state, player_id, 'skill', msg)
                state['last_action'] = {'type': 'skill', 'message': msg}

            elif ch_id == 6 and state['phase'] == 'wait_question' and state['pending_question']:
                pq = state['pending_question']
                wrong_indices = [i for i in range(4) if i != pq['correct_index'] and i not in pq['eliminated']]
                if not wrong_indices:
                    raise GameError('沒有可排除的選項', 400)
                cp['skill_uses_left'] -= 1
                pq['eliminated'].append(random.choice(wrong_indices))
                msg = f"🎀 {cp['player_name']} 使用「排除錯誤選項」技能！（剩餘 {cp['skill_uses_left']} 次）"
                self._record_event(state, player_id, 'skill', msg)
                state['last_action'] = {'type': 'skill', 'message': msg}

            elif ch_id == 0 and state['phase'] == 'wait_toll_choice' and state['pending_toll']:
                cp['skill_uses_left'] -= 1
                tname = state['pending_toll']['tile_name']
                msg = f"🐻 {cp['player_name']} 發動「免除過路費」技能，免付「{tname}」過路費！（剩餘 {cp['skill_uses_left']} 次）"
                self._record_event(state, player_id, 'skill', msg)
                state['last_action'] = {'type': 'skill', 'message': msg}
                self._advance_turn(state)

            elif ch_id == 2 and state['phase'] == 'wait_displacement_choice' and state['pending_displacement']:
                cp['skill_uses_left'] -= 1
                title = state['pending_displacement']['title']
                msg = f"🧭 {cp['player_name']} 發動「免除位移」技能，抵擋了「{title}」！（剩餘 {cp['skill_uses_left']} 次）"
                self._record_event(state, player_id, 'skill', msg)
                state['last_action'] = {'type': 'skill', 'message': msg}
                self._advance_turn(state)
            else:
                raise GameError('目前時機無法使用此角色技能', 400)

            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def resolve_toll_pay(self, room_code, player_id):
        with _lock:
            state = self._load_game(room_code)
            self._require_turn(state, player_id)
            if state['phase'] != 'wait_toll_choice' or not state['pending_toll']:
                raise GameError('目前不在過路費選擇階段', 400)
            pt = state['pending_toll']
            self._apply_toll_payment(state, state['current_turn_idx'], pt['owner_idx'], pt['fee'], pt['tile_name'])
            self._advance_turn(state)
            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def resolve_displacement_accept(self, room_code, player_id):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if state['phase'] != 'wait_displacement_choice' or not state['pending_displacement']:
                raise GameError('目前不在位移事件選擇階段', 400)
            pd = state['pending_displacement']
            self._apply_displacement(state, cp, pd['type'], pd['delta'], pd['title'])
            self._advance_turn(state)
            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def submit_answer(self, room_code, player_id, answer_index):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if state['phase'] != 'wait_question' or not state['pending_question']:
                raise GameError('目前不在答題階段', 400)

            pq = state['pending_question']
            is_ok = (answer_index is not None) and (int(answer_index) == pq['correct_index'])
            city = CITY_LAYOUTS[state['city_id']]
            base_price = int(city['base_price'])
            pos = pq['tile_index']
            ow = state['owners'][pos]

            if is_ok:
                cp['streak'] += 1
                bonus = 10 if cp['streak'] >= 2 else 0
                double_next = bool(cp.pop('double_next', False))
                pts = 20 if double_next else 10
                cp['score'] += pts
                cp['coins'] += 15 + bonus
                msg = f"✅ {cp['player_name']} 在「{pq['tile_name']}」答對{'（知識加倍!）' if double_next else ''}！+{pts}⭐ +{15 + bonus}💰"
                self._record_event(state, player_id, 'answer_ok', msg)

                if ow['l'] < 3:
                    if ow['o'] == -1:
                        cost = int(round(base_price * float(self.economy['correct_answer_discount'])))
                        state['phase'] = 'wait_buy'
                    else:
                        ratio_key = '1_to_2' if ow['l'] == 1 else '2_to_3'
                        cost = int(round(base_price * float(self.economy['upgrade_cost_ratio'][ratio_key])))
                        state['phase'] = 'wait_upgrade'
                    state['pending_property'] = {
                        'tile_index': pos,
                        'tile_name': pq['tile_name'],
                        'current_level': ow['l'],
                        'next_level': ow['l'] + 1,
                        'cost': cost,
                        'next_toll': int(self.economy['fixed_toll_amount'][str(ow['l'] + 1)]),
                    }
                    state['pending_question'] = None
                    state['last_action'] = {'type': 'answer_result', 'ok': True, 'message': msg}
                else:
                    state['last_action'] = {'type': 'answer_result', 'ok': True, 'message': msg}
                    self._advance_turn(state)
            else:
                cp['streak'] = 0
                correct_txt = pq['options'][pq['correct_index']]
                msg = f"❌ {cp['player_name']} 在「{pq['tile_name']}」答錯了（正解：{correct_txt}）"
                self._record_event(state, player_id, 'answer_wrong', msg)
                state['last_action'] = {'type': 'answer_result', 'ok': False, 'message': msg}
                self._advance_turn(state)

            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def confirm_property(self, room_code, player_id, confirm):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if state['phase'] not in ('wait_buy', 'wait_upgrade') or not state['pending_property']:
                raise GameError('目前不在購地或升級階段', 400)

            pp = state['pending_property']
            pos = pp['tile_index']
            cost = int(pp['cost'])
            if confirm:
                if cp['coins'] < cost:
                    raise GameError('城市幣不足，無法購買或升級', 400)
                cp['coins'] -= cost
                state['owners'][pos] = {'o': state['current_turn_idx'], 'l': pp['next_level']}
                act = '升級' if pp['current_level'] > 0 else '買下'
                msg = f"🚩 {cp['player_name']} 花費 {cost}💰 {act}了「{pp['tile_name']}」(Lv.{pp['next_level']})！"
                self._record_event(state, player_id, 'property', msg)
                state['last_action'] = {'type': 'property', 'message': msg}
            else:
                msg = f"💼 {cp['player_name']} 選擇保留現金，未建設「{pp['tile_name']}」"
                self._record_event(state, player_id, 'skip_property', msg)
                state['last_action'] = {'type': 'info', 'message': msg}

            self._advance_turn(state)
            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def choose_event(self, room_code, player_id, choice_index):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if state['phase'] != 'wait_event_choice' or not state['pending_event']:
                raise GameError('目前不在事件選擇階段', 400)

            pe = state['pending_event']
            idx = int(choice_index)
            if idx < 0 or idx >= len(pe['choices']):
                raise GameError('無效的事件選項', 400)
            ch = pe['choices'][idx]
            cost = int(ch.get('cost', 0))
            if cp['coins'] < cost:
                raise GameError('城市幣不足', 400)

            if 'gamble' in ch:
                cp['coins'] -= cost
                win = random.choice([True, False])
                reward = ch['gamble'][0] if win else ch['gamble'][1]
                cp['coins'] += reward
                msg = f"🛍️ {cp['player_name']} 花費 {cost}💰 抽福袋，{'抽中大獎 +' + str(reward) + '💰！' if win else '銘謝惠顧！'}"
            else:
                cp['coins'] = max(0, cp['coins'] + int(ch.get('coin_delta', 0)))
                cp['score'] += int(ch.get('score', 0))
                sc_add = int(ch.get('score', 0))
                msg = f"🎪 {cp['player_name']} 選擇「{ch['label']}」" + (f"（+{sc_add}⭐）" if sc_add > 0 else '')

            self._record_event(state, player_id, 'event_choice', msg)
            state['last_action'] = {'type': 'event_result', 'title': pe['title'], 'message': msg}
            self._advance_turn(state)
            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def submit_duel_answer(self, room_code, player_id, answer_index):
        with _lock:
            state = self._load_game(room_code)
            if state['phase'] != 'wait_duel' or not state['pending_duel']:
                raise GameError('目前沒有進行中的搶答對決', 400)

            pd = state['pending_duel']
            if player_id not in (pd['challenger_id'], pd['opponent_id']):
                raise GameError('你不是本次搶答對決的參賽者', 403)
            if player_id in pd['answers']:
                return self.get_public_state(room_code)

            is_ok = (answer_index is not None) and (int(answer_index) == pd['correct_index'])
            pd['answers'][player_id] = {'ok': is_ok, 'ts': time.time()}

            if len(pd['answers']) >= 2:
                a1 = pd['answers'][pd['challenger_id']]
                a2 = pd['answers'][pd['opponent_id']]
                p1 = next(p for p in state['players'] if p['player_id'] == pd['challenger_id'])
                p2 = next(p for p in state['players'] if p['player_id'] == pd['opponent_id'])

                winner = None
                if a1['ok'] and a2['ok']:
                    winner = p1 if a1['ts'] <= a2['ts'] else p2
                elif a1['ok']:
                    winner = p1
                elif a2['ok']:
                    winner = p2

                if winner:
                    winner['score'] += 25
                    winner['coins'] += 30
                    msg = f"⚔️ 搶答對決結束！{winner['player_name']} 搶先答對獲得 +25⭐ +30💰！"
                else:
                    msg = '⚔️ 搶答對決雙方皆未答對，平手收場！'
                self._record_event(state, winner['player_id'] if winner else None, 'duel_end', msg)
                state['last_action'] = {'type': 'duel_result', 'message': msg}
                self._advance_turn(state)

            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def rematch(self, room_code, player_id):
        with _lock:
            state = self._load_game(room_code)
            if state['phase'] != 'ended':
                raise GameError('對局尚未結束，無法發起再來一局', 400)
            if not any(p['player_id'] == player_id for p in state['players']):
                raise GameError('你不在此對局中', 403)
            self._games.pop(room_code.upper(), None)

        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(_q("UPDATE game_rooms SET room_status = 'waiting', last_active_at = ? WHERE room_code = ?"), (time.time(), room_code.upper()))
            cur.execute(_q('SELECT room_id FROM game_rooms WHERE room_code = ?'), (room_code.upper(),))
            row = _row_to_dict(cur.fetchone())
            if row:
                cur.execute(_q('UPDATE room_players SET is_ready = 0 WHERE room_id = ?'), (row['room_id'],))
            if config.DB_TYPE != 'mysql':
                conn.commit()
        finally:
            conn.close()
        return {'ok': True, 'room_code': room_code.upper()}

    def resolve_merchant(self, room_code, player_id, confirm):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if state['phase'] != 'wait_merchant' or not state.get('pending_merchant'):
                raise GameError('目前不在旅商購買階段', 400)
            cost = int(state['pending_merchant'].get('cost', 50))
            if confirm:
                if cp['coins'] < cost:
                    raise GameError('城市幣不足，無法購買道具卡', 400)
                cp['coins'] -= cost
                cid = random.choice(list(CARDS_META.keys()))
                cp['card'] = cid
                cinfo = CARDS_META[cid]
                msg = f"🧳 {cp['player_name']} 花費 {cost}💰 購得【{cinfo['icon']} {cinfo['name']}】！"
                self._record_event(state, player_id, 'merchant_buy', msg)
                state['last_action'] = {'type': 'card', 'message': msg}
            else:
                msg = f"🧳 {cp['player_name']} 婉拒了神秘旅商，保留現金。"
                self._record_event(state, player_id, 'merchant_skip', msg)
                state['last_action'] = {'type': 'info', 'message': msg}
            self._advance_turn(state)
            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def use_card(self, room_code, player_id, target_player_id=None):
        with _lock:
            state = self._load_game(room_code)
            cp = self._require_turn(state, player_id)
            if state['phase'] != 'wait_roll':
                raise GameError('只能在擲骰前使用道具卡', 400)
            cid = cp.get('card')
            if not cid or cid not in CARDS_META:
                raise GameError('目前沒有可用的道具卡', 400)
            if cid == 'shield':
                raise GameError('免稅護盾卡會在踩到對手領地時自動觸發', 400)
            p_idx = state['current_turn_idx']
            if cid == 'double':
                cp['card'] = None
                cp['double_next'] = True
                msg = f"⚡ {cp['player_name']} 使用「知識加倍卡」，下次答對得分翻倍 (+20⭐)！"
                self._record_event(state, player_id, 'card_double', msg)
                state['last_action'] = {'type': 'card', 'message': msg}
            elif cid == 'snatch':
                enemy_tiles = [(i, o['l']) for i, o in enumerate(state['owners']) if o['o'] >= 0 and o['o'] != p_idx and o['l'] > 0]
                if not enemy_tiles:
                    raise GameError('場上目前沒有可搶奪的對手領地', 400)
                if target_player_id:
                    t_idx = next((idx for idx, pl in enumerate(state['players']) if pl['player_id'] == target_player_id and idx != p_idx), None)
                    filtered = [t for t in enemy_tiles if state['owners'][t[0]]['o'] == t_idx] if t_idx is not None else []
                    if filtered:
                        enemy_tiles = filtered
                enemy_tiles.sort(key=lambda x: (x[1], x[0]))
                tile_idx = enemy_tiles[0][0]
                old_owner_name = state['players'][state['owners'][tile_idx]['o']]['player_name']
                state['owners'][tile_idx]['o'] = p_idx
                tname = CITY_LAYOUTS[state['city_id']]['layout'][tile_idx]['n']
                cp['card'] = None
                msg = f"🏴‍☠️ {cp['player_name']} 使用「地產搶奪卡」，從 {old_owner_name} 手中搶走「{tname}」！"
                self._record_event(state, player_id, 'card_snatch', msg)
                state['last_action'] = {'type': 'card', 'message': msg}
            self._set_deadline(state)
            state['seq'] += 1
            self._persist_state(state)
            return self.get_public_state(room_code)

    def find_active_game_for_player(self, player_id):
        if not player_id:
            return None, None
        with _lock:
            for code, st in list(self._games.items()):
                if st.get('phase') != 'ended' and any(p['player_id'] == player_id for p in st.get('players', [])):
                    return code, self.get_public_state(code)
        conn = db.get_conn()
        try:
            cur = conn.cursor()
            cur.execute(
                _q(
                    "SELECT r.room_code, g.state_json FROM games g "
                    "JOIN game_rooms r ON r.room_id = g.room_id "
                    "WHERE g.game_status = 'playing' ORDER BY g.game_id DESC LIMIT 20"
                )
            )
            rows = cur.fetchall() or []
            for row in rows:
                d = _row_to_dict(row)
                try:
                    st = json.loads(d['state_json'])
                except Exception:
                    continue
                if st.get('phase') != 'ended' and any(p['player_id'] == player_id for p in st.get('players', [])):
                    with _lock:
                        self._games[d['room_code']] = st
                        return d['room_code'], self.get_public_state(d['room_code'])
        finally:
            conn.close()
        return None, None

    def process_timeouts(self, now=None):
        now = time.time() if now is None else now
        updated = []
        with _lock:
            items = list(self._games.items())
        for code, st in items:
            with _lock:
                if code not in self._games:
                    continue
                st = self._games[code]
                ph = st.get('phase')
                dl = st.get('phase_deadline')
                if ph == 'ended' or not dl or now < dl:
                    continue
                cp = self._cur_player(st)
                pid = cp['player_id']
                try:
                    if ph == 'wait_roll':
                        updated.append(self.roll_dice(code, pid))
                    elif ph == 'wait_question':
                        updated.append(self.submit_answer(code, pid, None))
                    elif ph in ('wait_buy', 'wait_upgrade'):
                        updated.append(self.confirm_property(code, pid, False))
                    elif ph == 'wait_toll_choice':
                        updated.append(self.resolve_toll_pay(code, pid))
                    elif ph == 'wait_displacement_choice':
                        updated.append(self.resolve_displacement_accept(code, pid))
                    elif ph == 'wait_event_choice':
                        updated.append(self.choose_event(code, pid, 0))
                    elif ph == 'wait_merchant':
                        updated.append(self.resolve_merchant(code, pid, False))
                    elif ph == 'wait_duel' and st.get('pending_duel'):
                        pd = st['pending_duel']
                        for uid in (pd['challenger_id'], pd['opponent_id']):
                            if uid not in pd['answers'] and st.get('phase') == 'wait_duel':
                                pub = self.submit_duel_answer(code, uid, None)
                        updated.append(self.get_public_state(code))
                except GameError:
                    self._set_deadline(st, now)
        return updated
