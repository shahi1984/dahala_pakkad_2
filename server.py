import os
import time
import socketio
import uvicorn
import random
import asyncio

ALLOWED_ORIGINS = [
    'https://shahi1984.github.io',
    'https://localhost',
    'capacitor://localhost',
    'http://localhost',
    'http://127.0.0.1',
]
REQUIRED_PASSWORD = os.environ.get('GAME_ROOM_PASSWORD', '1234')
MAX_ACTIVE_ROOMS = 200

sio = socketio.AsyncServer(async_mode='asgi', cors_allowed_origins=ALLOWED_ORIGINS)


async def health_app(scope, receive, send):
    if scope['type'] == 'http':
        await send({
            'type': 'http.response.start',
            'status': 200,
            'headers': [[b'content-type', b'text/plain; charset=utf-8']],
        })
        await send({
            'type': 'http.response.body',
            'body': b'Dehla Pakad Online Server is LIVE!',
        })


app = socketio.ASGIApp(sio, other_asgi_app=health_app)

active_rooms = {}
rate_buckets = {}

DEFAULT_ROOM_CODE = 'GAME'
SUITS = ['Spades', 'Hearts', 'Diamonds', 'Clubs']
RANKS = ['2', '3', '4', '5', '6', '7', '8', '9', '10', 'J', 'Q', 'K', 'A']
RANK_VALUES = {rank: i for i, rank in enumerate(RANKS)}

FUN_INDIAN_NAMES = [
    "Babu Bhaiya", "Circuit", "Kachra Seth", "Crime Master Gogo",
    "Majnu Bhai", "Vasool Bhai", "Raju Rastogi", "Chatur",
    "Bulla", "Suresh"
]


def is_rate_limited(sid, limit=18, window=5.0):
    now = time.monotonic()
    arr = [t for t in rate_buckets.get(sid, []) if now - t < window]
    if len(arr) >= limit:
        rate_buckets[sid] = arr
        return True
    arr.append(now)
    rate_buckets[sid] = arr
    return False


def clean_text(raw, max_len=20, fallback="Desi Hero"):
    cleaned = ''.join(ch for ch in str(raw or '').strip() if ch.isprintable())[:max_len]
    return cleaned or fallback


def normalize_room_code(raw):
    cleaned = ''.join(ch for ch in str(raw or '').strip().upper() if ch.isalnum() or ch in ('-', '_'))[:16]
    return cleaned or DEFAULT_ROOM_CODE


def generate_shuffled_deck():
    deck = [{'suit': suit, 'rank': rank} for suit in SUITS for rank in RANKS]
    random.shuffle(deck)
    return deck


def get_unique_bot_names(existing_names, count=3):
    available = [name for name in FUN_INDIAN_NAMES if name not in existing_names]
    if len(available) < count:
        available = FUN_INDIAN_NAMES.copy()
    return random.sample(available, min(count, len(available)))


def get_host_seat(room):
    for s, p in room['seats'].items():
        if p['sid'] == room.get('host_sid') and not p['is_bot']:
            return s
    return None


def room_status_payload(room_code):
    room = active_rooms.get(room_code)
    if not room:
        return {
            'room_code': room_code, 'exists': False, 'game_state': 'none',
            'human_count': 0, 'bot_count': 0, 'empty_count': 4,
            'admit_mode': 'auto', 'is_full': False, 'players': {}
        }
    human_count = sum(1 for p in room['seats'].values() if not p['is_bot'] and p['name'] != 'Waiting...')
    empty_count = sum(1 for p in room['seats'].values() if p['name'] == 'Waiting...')
    bot_count = sum(1 for p in room['seats'].values() if p['is_bot'] and p['name'] != 'Waiting...')
    return {
        'room_code': room_code, 'exists': True, 'game_state': room['game_state'],
        'human_count': human_count, 'bot_count': bot_count, 'empty_count': empty_count,
        'admit_mode': room.get('admit_mode', 'auto'), 'is_full': human_count >= 4,
        'players': {s: p['name'] for s, p in room['seats'].items()}
    }


async def emit_room_info(room_code):
    room = active_rooms.get(room_code)
    if not room:
        return
    await sio.emit('room_info', {
        'players': {s: p['name'] for s, p in room['seats'].items()},
        'cities': {s: p.get('city', '') for s, p in room['seats'].items() if p.get('city')},
        'bots': {s: bool(p['is_bot']) for s, p in room['seats'].items()},
        'host_seat': get_host_seat(room),
        'admit_mode': room.get('admit_mode', 'auto')
    }, room=room_code)


async def broadcast_scores(room_code):
    room = active_rooms.get(room_code)
    if not room:
        return
    p0, p1, p2, p3 = [room['seats'][i]['name'] for i in range(4)]
    await sio.emit('score_update', {
        'games_played': room['match_stats']['games_played'],
        'draws': room['match_stats'].get('draws', 0),
        't0_name': f"{p0} & {p2}",
        't1_name': f"{p1} & {p3}",
        't0_tricks': len(room['captured_cards'][0]) // 4,
        't1_tricks': len(room['captured_cards'][1]) // 4,
        't0_coats': room['match_stats']['kots'][0],
        't1_coats': room['match_stats']['kots'][1]
    }, room=room_code)


async def seat_human_into_room(room_code, sid, player_name, city=''):
    room = active_rooms.get(room_code)
    if not room:
        return False
    room['last_active'] = time.monotonic()

    existing_seat = next((s for s, p in room['seats'].items() if p['sid'] == sid), None)
    if existing_seat is not None:
        await emit_room_info(room_code)
        return True

    existing_names = {p['name'] for p in room['seats'].values() if not p['is_bot']}
    final_name = player_name
    suffix = 2
    while final_name in existing_names:
        final_name = f"{player_name[:16]} {suffix}"
        suffix += 1

    if room['game_state'] == 'waiting':
        empty_seat = next((s for s in [1, 2, 3, 0] if room['seats'][s]['name'] == 'Waiting...'), None)
        if empty_seat is None:
            await sio.emit('room_full', {'msg': 'Room is full (4/4 human players)!', 'players': {s: p['name'] for s, p in room['seats'].items()}}, to=sid)
            return False
        room['seats'][empty_seat] = {'sid': sid, 'is_bot': False, 'name': final_name, 'city': city}
        await sio.enter_room(sid, room_code)
        if get_host_seat(room) is None:
            room['host_sid'] = sid
            await sio.emit('can_start_game', {}, to=sid)
        await emit_room_info(room_code)
        await sio.emit('spectator_alert', {'msg': f"{final_name} joined the waiting room!"}, room=room_code)
        return True

    replaced_seat = next((seat for seat in [1, 3, 2, 0] if room['seats'][seat]['is_bot']), None)
    if replaced_seat is None:
        await sio.emit('room_full', {'msg': 'Room is full (4/4 human players)! Join the waitlist.', 'players': {s: p['name'] for s, p in room['seats'].items()}}, to=sid)
        return False

    room['seats'][replaced_seat] = {'sid': sid, 'is_bot': False, 'name': final_name, 'city': city}
    await sio.enter_room(sid, room_code)
    if get_host_seat(room) is None:
        room['host_sid'] = sid
    await emit_room_info(room_code)
    if room.get('trump_suit'):
        await sio.emit('trump_revealed', {'trump': room['trump_suit']}, to=sid)
    await sio.emit('receive_cards', {'hand': room['hands'][replaced_seat], 'phase': room['phase']}, to=sid)
    await sio.emit('sync_state', {
        'my_seat': replaced_seat, 'dealer_seat': room['dealer_seat'], 'trick_number': room['trick_number'],
        'turn_seat': room['turn_idx'], 'trump': room['trump_suit'], 'table_cards': room['table_cards'], 'trick': room['trick']
    }, to=sid)
    await sio.emit('spectator_alert', {'msg': f"{final_name} replaced a bot in Seat {replaced_seat + 1}!"}, room=room_code)
    await broadcast_scores(room_code)
    await sio.emit('turn_update', {'turn_seat': room['turn_idx']}, room=room_code)
    return True


@sio.event
async def connect(sid, environ):
    rate_buckets[sid] = []


@sio.event
async def check_room(sid, data):
    if is_rate_limited(sid):
        return
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    await sio.emit('room_status', room_status_payload(room_code), to=sid)


@sio.event
async def set_admit_mode(sid, data):
    if is_rate_limited(sid):
        return
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    mode = (data or {}).get('admit_mode', 'auto')
    if mode not in ('auto', 'ask_host'):
        mode = 'auto'
    room = active_rooms.get(room_code)
    if room and room.get('host_sid') == sid:
        room['admit_mode'] = mode
        await sio.emit('admit_mode_updated', {'admit_mode': mode}, room=room_code)


@sio.event
async def join_waitlist(sid, data):
    if is_rate_limited(sid):
        return
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    player_name = clean_text((data or {}).get('player_name'), 20, "Desi Hero")
    room = active_rooms.get(room_code)
    if not room:
        return
    if not any(w['sid'] == sid for w in room['waitlist']):
        room['waitlist'].append({'sid': sid, 'name': player_name})
    await sio.emit('waitlist_updated', {'waitlist': room['waitlist']}, room=room_code)


@sio.event
async def respond_join_request(sid, data):
    if is_rate_limited(sid):
        return
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    req_sid = (data or {}).get('req_sid')
    approve = bool((data or {}).get('approve', False))
    room = active_rooms.get(room_code)
    if not room or room.get('host_sid') != sid or not req_sid:
        return
    req = room['pending_requests'].pop(req_sid, None)
    await sio.emit('join_request_received', {'pending': list(room['pending_requests'].values())}, to=sid)
    if not req:
        return
    if approve:
        seated = await seat_human_into_room(room_code, req['sid'], req['name'], req.get('city', ''))
        if not seated:
            room['waitlist'].append({'sid': req['sid'], 'name': req['name']})
            await sio.emit('waitlist_updated', {'waitlist': room['waitlist']}, room=room_code)
    else:
        await sio.emit('join_denied', {'msg': 'Host declined your join request.'}, to=req['sid'])


# WebRTC Voice Signaling (relayed only inside the room)
@sio.event
async def voice_join(sid, data):
    if is_rate_limited(sid, limit=30):
        return
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    room = active_rooms.get(room_code)
    if not room:
        return
    room['voice_peers'].add(sid)
    for peer_sid in list(room['voice_peers']):
        if peer_sid != sid:
            await sio.emit('voice_peer_joined', {'sid': sid}, to=peer_sid)


@sio.event
async def voice_leave(sid, data):
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    room = active_rooms.get(room_code)
    if room and sid in room.get('voice_peers', set()):
        room['voice_peers'].discard(sid)
        await sio.emit('voice_peer_left', {'sid': sid}, room=room_code)


@sio.event
async def voice_offer(sid, data):
    target_sid = (data or {}).get('target_sid')
    if target_sid and (data or {}).get('offer'):
        await sio.emit('voice_offer', {'from_sid': sid, 'offer': data['offer']}, to=target_sid)


@sio.event
async def voice_answer(sid, data):
    target_sid = (data or {}).get('target_sid')
    if target_sid and (data or {}).get('answer'):
        await sio.emit('voice_answer', {'from_sid': sid, 'answer': data['answer']}, to=target_sid)


@sio.event
async def voice_ice(sid, data):
    target_sid = (data or {}).get('target_sid')
    if target_sid and (data or {}).get('candidate'):
        await sio.emit('voice_ice', {'from_sid': sid, 'candidate': data['candidate']}, to=target_sid)


@sio.event
async def disconnect(sid):
    rate_buckets.pop(sid, None)
    rooms_to_delete = []
    for room_code, room in list(active_rooms.items()):
        room.get('voice_peers', set()).discard(sid)
        await sio.emit('voice_peer_left', {'sid': sid}, room=room_code)
        room['pending_requests'].pop(sid, None)
        before_wl = len(room['waitlist'])
        room['waitlist'] = [w for w in room['waitlist'] if w['sid'] != sid]
        if len(room['waitlist']) != before_wl:
            await sio.emit('waitlist_updated', {'waitlist': room['waitlist']}, room=room_code)

        for seat, player in room['seats'].items():
            if player['sid'] == sid:
                if room['waitlist']:
                    next_human = room['waitlist'].pop(0)
                    player.update({'sid': next_human['sid'], 'is_bot': False, 'name': next_human['name'], 'city': ''})
                    await sio.enter_room(next_human['sid'], room_code)
                    if room.get('host_sid') == sid:
                        room['host_sid'] = next_human['sid']
                    await emit_room_info(room_code)
                    await sio.emit('waitlist_updated', {'waitlist': room['waitlist']}, room=room_code)
                    if room['game_state'] == 'playing':
                        if room.get('trump_suit'):
                            await sio.emit('trump_revealed', {'trump': room['trump_suit']}, to=next_human['sid'])
                        await sio.emit('receive_cards', {'hand': room['hands'][seat], 'phase': room['phase']}, to=next_human['sid'])
                        await sio.emit('sync_state', {
                            'my_seat': seat, 'dealer_seat': room['dealer_seat'], 'trick_number': room['trick_number'],
                            'turn_seat': room['turn_idx'], 'trump': room['trump_suit'], 'table_cards': room['table_cards'], 'trick': room['trick']
                        }, to=next_human['sid'])
                    await broadcast_scores(room_code)
                    return

                player['sid'] = f"bot_{seat}"
                player['is_bot'] = True
                player['city'] = ''
                if room['game_state'] == 'playing':
                    existing_names = [p['name'] for s, p in room['seats'].items() if s != seat]
                    player['name'] = get_unique_bot_names(existing_names, count=1)[0]
                    await sio.emit('spectator_alert', {'msg': f"Player left. {player['name']} took over."}, room=room_code)
                else:
                    player['name'] = 'Waiting...'

                remaining_humans = [p['sid'] for p in room['seats'].values() if not p['is_bot'] and p['name'] != 'Waiting...']
                if not remaining_humans:
                    rooms_to_delete.append(room_code)
                    break
                if room.get('host_sid') == sid:
                    room['host_sid'] = remaining_humans[0]
                    if room['game_state'] == 'waiting':
                        await sio.emit('can_start_game', {}, to=room['host_sid'])
                await emit_room_info(room_code)
                await broadcast_scores(room_code)
                if room['game_state'] == 'playing' and room['turn_idx'] == seat:
                    asyncio.create_task(bot_play(room_code))
                return
    for rc in rooms_to_delete:
        active_rooms.pop(rc, None)


@sio.event
async def join_room(sid, data):
    if is_rate_limited(sid):
        return
    payload = data or {}
    if str(payload.get('password', '')).strip() != REQUIRED_PASSWORD:
        await sio.emit('error', {'msg': 'Incorrect room password!'}, to=sid)
        return

    room_code = normalize_room_code(payload.get('room_code', DEFAULT_ROOM_CODE))
    player_name = clean_text(payload.get('player_name'), 20, "Desi Hero")
    city = clean_text(payload.get('city'), 20, "")
    req_admit_mode = payload.get('admit_mode', 'auto')
    if req_admit_mode not in ('auto', 'ask_host'):
        req_admit_mode = 'auto'

    if room_code not in active_rooms:
        if len(active_rooms) >= MAX_ACTIVE_ROOMS:
            await sio.emit('error', {'msg': 'Server room limit reached. Try again later.'}, to=sid)
            return
        active_rooms[room_code] = {
            'seats': {
                0: {'sid': sid, 'is_bot': False, 'name': player_name, 'city': city},
                1: {'sid': None, 'is_bot': True, 'name': 'Waiting...', 'city': ''},
                2: {'sid': None, 'is_bot': True, 'name': 'Waiting...', 'city': ''},
                3: {'sid': None, 'is_bot': True, 'name': 'Waiting...', 'city': ''}
            },
            'game_state': 'waiting', 'host_sid': sid, 'admit_mode': req_admit_mode,
            'pending_requests': {}, 'waitlist': [], 'voice_peers': set(), 'last_active': time.monotonic(),
            'dealer_seat': 0, 'match_stats': {'games_played': 0, 'draws': 0, 'kots': {0: 0, 1: 0}},
            'captured_cards': {0: [], 1: []}, 'table_cards': [], 'trick': [],
            'hands': {0: [], 1: [], 2: [], 3: []}, 'trick_number': 1, 'turn_idx': 1,
            'trump_suit': None, 'lead_suit': None, 'phase': 1, 'pending_phase_2': False
        }
        await sio.enter_room(sid, room_code)
        await emit_room_info(room_code)
        await sio.emit('admit_mode_updated', {'admit_mode': req_admit_mode}, to=sid)
        await sio.emit('can_start_game', {}, to=sid)
        return

    room = active_rooms[room_code]
    room['last_active'] = time.monotonic()
    has_open_seat = any(p['is_bot'] or p['name'] == 'Waiting...' for p in room['seats'].values())
    if not has_open_seat:
        await sio.emit('room_full', {'msg': 'Room is full (4/4 human players)!', 'players': {s: p['name'] for s, p in room['seats'].items()}}, to=sid)
        return

    host_connected = get_host_seat(room) is not None
    if room.get('admit_mode') == 'ask_host' and host_connected and room['host_sid'] != sid:
        room['pending_requests'][sid] = {'sid': sid, 'name': player_name, 'city': city}
        await sio.emit('waiting_host_approval', {'room_code': room_code, 'msg': f"Request sent to Host for room {room_code}..."}, to=sid)
        await sio.emit('join_request_received', {'req_sid': sid, 'name': player_name, 'pending': list(room['pending_requests'].values())}, to=room['host_sid'])
        return

    await seat_human_into_room(room_code, sid, player_name, city)


@sio.event
async def start_game(sid, data):
    if is_rate_limited(sid):
        return
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    room = active_rooms.get(room_code)
    if not room or room['game_state'] != 'waiting' or room['host_sid'] != sid:
        return
    existing_names = [p['name'] for p in room['seats'].values() if p['name'] != 'Waiting...']
    bots_needed = sum(1 for p in room['seats'].values() if p['name'] == 'Waiting...')
    if bots_needed > 0:
        bot_names = get_unique_bot_names(existing_names, count=bots_needed)
        idx = 0
        for s, p in room['seats'].items():
            if p['name'] == 'Waiting...':
                p.update({'sid': f"bot_{s}", 'is_bot': True, 'name': bot_names[idx], 'city': ''})
                idx += 1
    await emit_room_info(room_code)
    await start_mindi_round(room_code)


async def start_mindi_round(room_code):
    room = active_rooms.get(room_code)
    if not room:
        return
    room['game_state'] = 'playing'
    room['deck'] = generate_shuffled_deck()
    room['turn_idx'] = (room['dealer_seat'] + 1) % 4
    room['hands'] = {0: [], 1: [], 2: [], 3: []}
    room['trick_number'] = 1; room['trick'] = []; room['table_cards'] = []; room['captured_cards'] = {0: [], 1: []}
    room['previous_winner_seat'] = None; room['lead_suit'] = None; room['trump_suit'] = None; room['phase'] = 1; room['pending_phase_2'] = False
    await sio.emit('new_round', {'dealer_seat': room['dealer_seat'], 'trick_number': 1}, room=room_code)
    await sio.emit('trump_revealed', {'trump': None}, room=room_code)
    await broadcast_scores(room_code)
    for seat in range(4):
        room['hands'][seat] = [room['deck'].pop() for _ in range(5)]
        if not room['seats'][seat]['is_bot']:
            await sio.emit('receive_cards', {'hand': room['hands'][seat], 'phase': 1}, to=room['seats'][seat]['sid'])
    await prompt_turn(room_code)


async def prompt_turn(room_code):
    room = active_rooms.get(room_code)
    if not room:
        return
    current_seat = room['turn_idx']
    await sio.emit('turn_update', {'turn_seat': current_seat}, room=room_code)
    if room['seats'][current_seat]['is_bot']:
        asyncio.create_task(bot_play(room_code))


async def bot_play(room_code):
    await asyncio.sleep(1.2)
    room = active_rooms.get(room_code)
    if not room or room['game_state'] != 'playing':
        return
    current_seat = room['turn_idx']
    if not room['seats'][current_seat]['is_bot'] or not room['hands'][current_seat]:
        return
    valid = room['hands'][current_seat]
    if room['lead_suit'] is not None:
        following = [c for c in valid if c['suit'] == room['lead_suit']]
        if following:
            valid = following
    await process_played_card(room_code, current_seat, random.choice(valid))


@sio.event
async def play_card(sid, data):
    if is_rate_limited(sid, limit=25):
        return
    room_code = normalize_room_code((data or {}).get('room_code', DEFAULT_ROOM_CODE))
    room = active_rooms.get(room_code)
    if not room:
        return
    human_seat = next((seat for seat, p in room['seats'].items() if p['sid'] == sid), None)
    if human_seat != room['turn_idx']:
        return
    played_card = (data or {}).get('card')
    if not isinstance(played_card, dict) or played_card not in room['hands'][human_seat]:
        return
    lead = room['lead_suit']
    if lead is not None and played_card.get('suit') != lead:
        has_lead = any(c['suit'] == lead for c in room['hands'][human_seat])
        if has_lead:
            valid_cards = [c for c in room['hands'][human_seat] if c['suit'] == lead]
            await sio.emit('cheating_alert', {'msg': f"Cheating! You must play a {lead} card.", 'valid_cards': valid_cards}, to=sid)
            return
    await process_played_card(room_code, human_seat, played_card)


async def process_played_card(room_code, seat, played_card):
    room = active_rooms.get(room_code)
    if not room:
        return
    room['last_active'] = time.monotonic()
    room['hands'][seat].remove(played_card)
    room['trick'].append({'seat': seat, 'card': played_card})
    await sio.emit('card_played', {'msg': f"{room['seats'][seat]['name']} played {played_card['rank']} of {played_card['suit']}", 'seat': seat}, room=room_code)
    if room['lead_suit'] is None:
        room['lead_suit'] = played_card['suit']
    elif played_card['suit'] != room['lead_suit'] and room['trump_suit'] is None:
        room['trump_suit'] = played_card['suit']
        room['pending_phase_2'] = True
        await sio.emit('trump_revealed', {'trump': room['trump_suit']}, room=room_code)
    if len(room['trick']) == 4:
        await asyncio.sleep(1.8)
        await evaluate_trick(room_code)
    else:
        room['turn_idx'] = (room['turn_idx'] + 1) % 4
        await prompt_turn(room_code)


async def evaluate_trick(room_code):
    room = active_rooms.get(room_code)
    if not room or len(room['trick']) != 4:
        return
    trick = room['trick']
    winning_card = trick[0]
    for item in trick[1:]:
        c_suit, c_val = item['card']['suit'], RANK_VALUES[item['card']['rank']]
        w_suit, w_val = winning_card['card']['suit'], RANK_VALUES[winning_card['card']['rank']]
        if (c_suit == room['trump_suit'] and w_suit != room['trump_suit']) or \
           (c_suit == room['trump_suit'] and w_suit == room['trump_suit'] and c_val > w_val) or \
           (c_suit == room['lead_suit'] and w_suit == room['lead_suit'] and c_val > w_val):
            winning_card = item
    winner_seat = winning_card['seat']
    winner_team = winner_seat % 2
    room['table_cards'].extend([item['card'] for item in trick])
    room['trick'] = []; room['lead_suit'] = None
    if winner_seat == room.get('previous_winner_seat') or room['trick_number'] == 13:
        room['captured_cards'][winner_team].extend(room['table_cards'])
        room['table_cards'] = []; room['previous_winner_seat'] = None
        await broadcast_scores(room_code)
        await sio.emit('table_cleared', {'team': winner_team}, room=room_code)
    else:
        room['previous_winner_seat'] = winner_seat
    room['trick_number'] += 1
    if room.get('pending_phase_2'):
        room['phase'] = 2; room['pending_phase_2'] = False
        for s in range(4):
            extra = [room['deck'].pop() for _ in range(8)]
            room['hands'][s].extend(extra)
            if not room['seats'][s]['is_bot']:
                await sio.emit('receive_cards', {'hand': extra, 'phase': 2}, to=room['seats'][s]['sid'])
        await asyncio.sleep(1.0)
    if room['trick_number'] > 13:
        await asyncio.sleep(2.0)
        await evaluate_round_end(room_code)
    else:
        room['turn_idx'] = winner_seat
        await prompt_turn(room_code)


async def evaluate_round_end(room_code):
    room = active_rooms.get(room_code)
    if not room:
        return
    tens = {0: 0, 1: 0}
    for team in [0, 1]:
        for card in room['captured_cards'][team]:
            if card['rank'] == '10':
                tens[team] += 1
    d_team = room['dealer_seat'] % 2
    nd_team = 1 if d_team == 0 else 0
    next_dealer_team = d_team
    if tens[d_team] == 4:
        room['match_stats']['kots'][d_team] += 1; next_dealer_team = nd_team
    elif tens[nd_team] == 4:
        room['match_stats']['kots'][nd_team] += 1; next_dealer_team = d_team
    elif tens[d_team] == 1:
        next_dealer_team = d_team
    elif tens[nd_team] == 1:
        next_dealer_team = nd_team
    elif tens[0] == 2 and tens[1] == 2:
        room['match_stats']['draws'] += 1
        t0_hands = len(room['captured_cards'][0]) // 4
        t1_hands = len(room['captured_cards'][1]) // 4
        next_dealer_team = d_team if (t0_hands if d_team == 0 else t1_hands) < (t1_hands if d_team == 0 else t0_hands) else nd_team
    room['match_stats']['games_played'] += 1
    await broadcast_scores(room_code)
    if room['match_stats']['games_played'] >= 10:
        await sio.emit('spectator_alert', {'msg': "MATCH OVER!"}, room=room_code)
        room['game_state'] = 'waiting'
        return
    room['dealer_seat'] = (room['dealer_seat'] + 2) % 4 if next_dealer_team == d_team else (room['dealer_seat'] + 1) % 4
    await asyncio.sleep(3.0)
    await start_mindi_round(room_code)


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    uvicorn.run(app, host='0.0.0.0', port=port)
