"""Room lifecycle, bluff/pick rules, scoring and state serialization."""

from __future__ import annotations

import logging
import random
import secrets
from collections import Counter
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .ai import fallback_question
from .models import (
    CATEGORY_CHOICES,
    DEFAULT_CATEGORY,
    DEFAULT_DURATION,
    DEFAULT_PICK_DURATION,
    DEFAULT_TOTAL_ROUNDS,
    DURATION_CHOICES,
    MAX_PLAYERS,
    MIN_PLAYERS,
    PICK_DURATION_CHOICES,
    REVEAL_SECONDS,
    ROOM_TTL_HOURS,
    TOTAL_ROUND_CHOICES,
    TurtaPlayer,
    TurtaRoom,
)
from .scoring import answers_match, normalize_answer
from .utils import (
    ApiError,
    clean_answer_text,
    clean_display_name,
    generate_room_code,
    hash_token,
    name_key,
    new_session_token,
    normalize_room_code,
    valid_room_code,
)

logger = logging.getLogger(__name__)

GENERATION_STALE_SECONDS = 120
MAX_FAKE_ANSWER_LENGTH = 90


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def _now():
    return timezone.now()


def _new_expiry():
    return _now() + timedelta(hours=ROOM_TTL_HOURS)


def _lock_room(room_code):
    return (
        TurtaRoom.objects.select_for_update()
        .filter(room_code=normalize_room_code(room_code))
        .first()
    )


def _players(room):
    return list(room.players.all())


def _category_label(key):
    return dict(CATEGORY_CHOICES).get(key, 'Karışık')


def _default_category():
    value = str(getattr(settings, 'TURTA_DEFAULT_CATEGORY', DEFAULT_CATEGORY) or '')
    return value if value in dict(CATEGORY_CHOICES) else DEFAULT_CATEGORY


def _clean_category(value):
    value = str(value or '').strip().lower()
    return value if value in dict(CATEGORY_CHOICES) else _default_category()


def _default_duration():
    try:
        seconds = int(getattr(settings, 'TURTA_DEFAULT_DURATION', DEFAULT_DURATION))
    except (TypeError, ValueError):
        return DEFAULT_DURATION
    return seconds if seconds in DURATION_CHOICES else DEFAULT_DURATION


def _clean_duration(value):
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = _default_duration()
    return seconds if seconds in DURATION_CHOICES else _default_duration()


def _default_pick_duration():
    try:
        seconds = int(
            getattr(settings, 'TURTA_DEFAULT_PICK_DURATION', DEFAULT_PICK_DURATION)
        )
    except (TypeError, ValueError):
        return DEFAULT_PICK_DURATION
    return seconds if seconds in PICK_DURATION_CHOICES else DEFAULT_PICK_DURATION


def _clean_pick_duration(value):
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = _default_pick_duration()
    return seconds if seconds in PICK_DURATION_CHOICES else _default_pick_duration()


def _default_total_rounds():
    try:
        rounds = int(getattr(settings, 'TURTA_DEFAULT_ROUNDS', DEFAULT_TOTAL_ROUNDS))
    except (TypeError, ValueError):
        return DEFAULT_TOTAL_ROUNDS
    return rounds if rounds in TOTAL_ROUND_CHOICES else DEFAULT_TOTAL_ROUNDS


def _clean_total_rounds(value):
    try:
        rounds = int(value)
    except (TypeError, ValueError):
        rounds = _default_total_rounds()
    return rounds if rounds in TOTAL_ROUND_CHOICES else _default_total_rounds()


def _option_map(room):
    return {
        str(option.get('id')): option
        for option in (room.options or [])
        if option.get('id')
    }


def _sort_leaderboard(players):
    rows = [
        {
            'id': str(p.pk),
            'name': p.display_name,
            'score': int(p.score or 0),
            'round_score': int(p.round_score or 0),
        }
        for p in players
    ]
    rows.sort(key=lambda row: (-row['score'], row['name'].casefold()))
    return rows


def _connected(players):
    return [p for p in players if p.connected]


# ---------------------------------------------------------------------------
# Room creation / joining / authentication
# ---------------------------------------------------------------------------

def create_room(display_name, category=None, total_rounds=None, duration=None,
                pick_seconds=None):
    display_name = clean_display_name(display_name)
    theme = _clean_category(category if category is not None else _default_category())
    rounds = _clean_total_rounds(
        total_rounds if total_rounds is not None else _default_total_rounds()
    )
    seconds = _clean_duration(duration if duration is not None else _default_duration())
    pick = _clean_pick_duration(
        pick_seconds if pick_seconds is not None else _default_pick_duration()
    )

    room = None
    for _ in range(12):
        code = generate_room_code()
        if TurtaRoom.objects.filter(room_code=code).exists():
            continue
        try:
            with transaction.atomic():
                room = TurtaRoom.objects.create(
                    room_code=code,
                    status='WAITING',
                    category=theme,
                    total_rounds=rounds,
                    duration_seconds=seconds,
                    pick_seconds=pick,
                    expires_at=_new_expiry(),
                )
            break
        except IntegrityError:
            continue
    if room is None:
        raise ApiError('Oda kodu üretilemedi, tekrar dene.', 503, 'room_code_failed')

    token = new_session_token()
    player = TurtaPlayer.objects.create(
        room=room,
        display_name=display_name,
        name_key=name_key(display_name),
        session_token_hash=hash_token(token),
        connected=False,
    )
    room.host = player
    room.save(update_fields=['host'])
    return room, player, token


def join_room(room_code, display_name, session_token=''):
    code = normalize_room_code(room_code)
    if not valid_room_code(code):
        raise ApiError('Oda kodu 6 karakter olmalı.', 400, 'invalid_room_code')
    display_name = clean_display_name(display_name)
    token = str(session_token or '').strip()
    key = name_key(display_name)

    with transaction.atomic():
        room = _lock_room(code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if room.expires_at and room.expires_at <= _now():
            raise ApiError('Odanın süresi doldu; yeni bir oda kur.', 410, 'room_expired')
        room.expires_at = _new_expiry()
        room.save(update_fields=['expires_at', 'updated_at'])

        existing = TurtaPlayer.objects.filter(room=room, name_key=key).first()
        if existing:
            if token and existing.session_token_hash == hash_token(token):
                existing.last_seen_at = _now()
                existing.save(update_fields=['last_seen_at'])
                return room, existing, token, True
            raise ApiError(
                'Bu ad odada kullanılıyor. Farklı bir ad seç.',
                409,
                'name_taken',
            )

        if room.status != 'WAITING':
            raise ApiError(
                'Oyun başladı; yeni oyuncu katılamaz.',
                409,
                'round_started',
            )
        if room.players.count() >= MAX_PLAYERS:
            raise ApiError('Oda dolu.', 409, 'room_full')

        token = new_session_token()
        player = TurtaPlayer.objects.create(
            room=room,
            display_name=display_name,
            name_key=key,
            session_token_hash=hash_token(token),
            connected=False,
        )
        return room, player, token, False


def authenticate(room_code, token):
    if not token:
        return None
    code = normalize_room_code(room_code)
    return (
        TurtaPlayer.objects.select_related('room')
        .filter(room__room_code=code, session_token_hash=hash_token(token))
        .first()
    )


def mark_connected(player_id, connected):
    if connected:
        TurtaPlayer.objects.filter(pk=player_id).update(
            connected=True,
            connection_count=F('connection_count') + 1,
            last_seen_at=_now(),
        )
        return
    with transaction.atomic():
        player = TurtaPlayer.objects.select_for_update().filter(pk=player_id).first()
        if not player:
            return
        player.connection_count = max(0, (player.connection_count or 0) - 1)
        player.connected = player.connection_count > 0
        player.last_seen_at = _now()
        player.save(update_fields=['connection_count', 'connected', 'last_seen_at'])


# ---------------------------------------------------------------------------
# Lobby / host controls
# ---------------------------------------------------------------------------

def set_settings(room_code, player_id, category=None, total_rounds=None,
                 duration=None, pick_seconds=None):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if not room.host_id or str(room.host_id) != str(player_id):
            raise ApiError('Ayarları yalnızca oda sahibi değiştirebilir.', 403, 'not_host')
        if room.status != 'WAITING':
            raise ApiError(
                'Ayarlar yalnızca bekleme odasında değiştirilebilir.',
                409,
                'round_started',
            )
        changed = ['updated_at']
        if category is not None:
            room.category = _clean_category(category)
            changed.append('category')
        if total_rounds is not None:
            room.total_rounds = _clean_total_rounds(total_rounds)
            changed.append('total_rounds')
        if duration is not None:
            room.duration_seconds = _clean_duration(duration)
            changed.append('duration_seconds')
        if pick_seconds is not None:
            room.pick_seconds = _clean_pick_duration(pick_seconds)
            changed.append('pick_seconds')
        room.save(update_fields=changed)
        return room


def start_game(room_code, player_id):
    """Validate the lobby and switch to GENERATING; the caller asks the AI."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if not room.host_id or str(room.host_id) != str(player_id):
            raise ApiError('Oyunu yalnızca oda sahibi başlatabilir.', 403, 'not_host')
        if room.status == 'GENERATING':
            raise ApiError('Soru zaten hazırlanıyor.', 409, 'generating')
        if room.status != 'WAITING':
            raise ApiError('Oyun şu anda başlatılamaz.', 409, 'invalid_status')

        players = _players(room)
        if len(players) < MIN_PLAYERS:
            raise ApiError('En az iki oyuncu gerekli.', 409, 'not_enough_players')
        if len(players) > MAX_PLAYERS:
            raise ApiError('Oda dolu.', 409, 'room_full')
        if not all(p.connected for p in players):
            raise ApiError(
                'Bütün oyuncuların bağlantısı açık olmalı.',
                409,
                'player_disconnected',
            )

        room.status = 'GENERATING'
        room.round_number = 1
        room.question = {}
        room.options = []
        room.result = {}
        room.used_questions = []
        room.started_at = None
        room.deadline_at = None
        room.finished_at = None
        room.expires_at = _new_expiry()
        room.save()

        for player in players:
            player.score = 0
            player.reset_round()
            player.save()
        return room


def _apply_question_locked(room, question_data):
    now = _now()
    data = dict(question_data or {})
    data['question'] = str(data.get('question') or '').strip()
    data['answer'] = str(data.get('answer') or '').strip()
    if not data['question'] or not data['answer']:
        raise ApiError('Soru üretilemedi.', 503, 'question_invalid')

    used = list(room.used_questions or [])
    used.append(data['question'])
    room.used_questions = used[-80:]
    room.question = data
    room.options = []
    room.result = {}
    room.status = 'WRITING'
    room.started_at = now
    room.deadline_at = now + timedelta(seconds=room.duration_seconds)
    room.finished_at = None
    room.expires_at = _new_expiry()
    room.save()

    for player in _players(room):
        player.reset_round()
        player.save()
    return room


def apply_question(room_code, question_data):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if room.status != 'GENERATING':
            return room
        return _apply_question_locked(room, question_data)


def apply_fallback_question(room_code):
    room = TurtaRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).first()
    if not room or room.status != 'GENERATING':
        return room
    question = fallback_question(room.category, room.used_questions or [])
    return apply_question(room.room_code, question)


def recover_stale_generation(room_code):
    """Rescue a room stuck in GENERATING when the generating socket died."""
    room = TurtaRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).only('status', 'updated_at', 'room_code').first()
    if not room or room.status != 'GENERATING':
        return False
    age = (_now() - room.updated_at).total_seconds()
    if age < GENERATION_STALE_SECONDS:
        return False
    logger.warning(
        'Recovering stale Turta question for room %s (%.0fs)',
        room.room_code,
        age,
    )
    apply_fallback_question(room.room_code)
    return True


# ---------------------------------------------------------------------------
# Writing phase
# ---------------------------------------------------------------------------

def submit_bluff(room_code, player_id, text):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        player = TurtaPlayer.objects.select_for_update().filter(
            pk=player_id, room=room
        ).first()
        if not player:
            raise ApiError('Oyuncu bulunamadı.', 404, 'player_not_found')
        if room.status != 'WRITING':
            raise ApiError('Blöf yazma aşamasında değilsin.', 409, 'invalid_status')
        if room.deadline_at and _now() >= room.deadline_at:
            raise ApiError('Süre doldu.', 409, 'time_up')
        if player.submitted:
            raise ApiError('Blöfünü zaten gönderdin.', 409, 'already_submitted')

        answer = clean_answer_text(text, MAX_FAKE_ANSWER_LENGTH)
        true_answer = str((room.question or {}).get('answer') or '')
        if true_answer and answers_match(answer, true_answer):
            raise ApiError(
                'Bu gerçek cevap. Oyuncuları kandıracak farklı bir blöf yaz.',
                409,
                'answer_is_truth',
            )
        for other in _players(room):
            if other.pk == player.pk:
                continue
            if other.fake_answer and answers_match(answer, other.fake_answer):
                raise ApiError(
                    'Bu blöf başka bir oyuncu tarafından yazıldı. Farklı bir şey dene.',
                    409,
                    'duplicate_answer',
                )

        player.fake_answer = answer
        player.submitted = True
        player.submitted_at = _now()
        player.save(update_fields=['fake_answer', 'submitted', 'submitted_at'])
        return room, player


def _all_submitted(players):
    connected = _connected(players)
    if len(connected) < MIN_PLAYERS:
        return False
    return all(p.submitted for p in connected)


def all_bluffs_submitted(room_code):
    room = TurtaRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).prefetch_related('players').first()
    if not room:
        return False
    return _all_submitted(_players(room))


def _build_options(room, players):
    options = []
    true_answer = str((room.question or {}).get('answer') or '').strip()
    if true_answer:
        options.append({
            'id': 't%s' % secrets.token_hex(4),
            'text': true_answer,
            'author_id': '',
            'author_name': '',
            'is_true': True,
        })
    for player in players:
        text = (player.fake_answer or '').strip()
        if not text:
            continue
        options.append({
            'id': 'b%s' % secrets.token_hex(4),
            'text': text,
            'author_id': str(player.pk),
            'author_name': player.display_name,
            'is_true': False,
        })
    random.shuffle(options)
    return options


def _start_picking_locked(room):
    players = _players(room)
    room.options = _build_options(room, players)
    room.status = 'PICKING'
    room.deadline_at = _now() + timedelta(seconds=room.pick_seconds)
    room.finished_at = None
    room.result = {}
    room.save()
    for player in players:
        player.pick_option_id = ''
        player.picked = False
        player.picked_at = None
        player.correct_pick = None
        player.fooled_count = None
        player.round_score = 0
        player.save(update_fields=[
            'pick_option_id', 'picked', 'picked_at', 'correct_pick',
            'fooled_count', 'round_score',
        ])
    # Nobody wrote a bluff in time: there is nothing to pick from, reveal now.
    if sum(1 for option in room.options if not option.get('is_true')) < 1:
        return _reveal_locked(room)
    return room


def begin_picking(room_code):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if room.status != 'WRITING':
            return room
        return _start_picking_locked(room)


# ---------------------------------------------------------------------------
# Picking phase
# ---------------------------------------------------------------------------

def submit_pick(room_code, player_id, option_id):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        player = TurtaPlayer.objects.select_for_update().filter(
            pk=player_id, room=room
        ).first()
        if not player:
            raise ApiError('Oyuncu bulunamadı.', 404, 'player_not_found')
        if room.status != 'PICKING':
            raise ApiError('Cevap seçme aşamasında değilsin.', 409, 'invalid_status')
        if room.deadline_at and _now() >= room.deadline_at:
            raise ApiError('Süre doldu.', 409, 'time_up')
        if player.picked:
            raise ApiError('Cevabını zaten kilitledin.', 409, 'already_picked')

        option_id = str(option_id or '')
        option = _option_map(room).get(option_id)
        if not option:
            raise ApiError('Geçersiz cevap.', 400, 'invalid_option')
        if not option.get('is_true') and str(option.get('author_id') or '') == str(player.pk):
            raise ApiError('Kendi blöfünü seçemezsin.', 409, 'own_bluff')

        player.pick_option_id = option_id
        player.picked = True
        player.picked_at = _now()
        player.save(update_fields=['pick_option_id', 'picked', 'picked_at'])
        return room, player


def _all_picked(players):
    connected = _connected(players)
    if len(connected) < MIN_PLAYERS:
        return False
    return all(p.picked for p in connected)


def all_picks_in(room_code):
    room = TurtaRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).prefetch_related('players').first()
    if not room:
        return False
    return _all_picked(_players(room))


def _reveal_locked(room):
    players = _players(room)
    options = list(room.options or [])
    option_by_id = {str(o.get('id')): o for o in options}
    true_option = next((o for o in options if o.get('is_true')), None)
    picks = Counter(
        p.pick_option_id for p in players if p.picked and p.pick_option_id
    )
    picked_names = {}
    for player in players:
        if player.picked and player.pick_option_id:
            picked_names.setdefault(player.pick_option_id, []).append(player.display_name)

    for player in players:
        player.round_score = 0
        player.correct_pick = False
        player.fooled_count = 0

    # One point for spotting the truth.
    if true_option:
        for player in players:
            if player.picked and player.pick_option_id == str(true_option.get('id')):
                player.round_score += 1
                player.correct_pick = True

    # Two points for every player who fell for a bluff.
    author_by_id = {str(p.pk): p for p in players}
    for option in options:
        if option.get('is_true'):
            continue
        author_id = str(option.get('author_id') or '')
        author = author_by_id.get(author_id)
        if not author:
            continue
        fooled = int(picks.get(str(option.get('id')), 0))
        if fooled:
            author.round_score += 2 * fooled
            author.fooled_count = fooled

    for player in players:
        player.score = int(player.score or 0) + int(player.round_score or 0)
        player.save(update_fields=[
            'score', 'round_score', 'correct_pick', 'fooled_count',
        ])

    result_options = []
    for option in options:
        option_id = str(option.get('id'))
        picked_by = picked_names.get(option_id, [])
        is_true = bool(option.get('is_true'))
        result_options.append({
            'id': option_id,
            'text': option.get('text') or '',
            'author_id': option.get('author_id') or '',
            'author_name': option.get('author_name') or '',
            'is_true': is_true,
            'picked_by': picked_by,
            'picked_count': len(picked_by),
            'points': 0 if is_true else 2 * len(picked_by),
        })
    result_options.sort(key=lambda row: (-row['picked_count'], row['text'].casefold()))

    match_over = int(room.round_number or 1) >= int(room.total_rounds or 1)
    leaders = []
    if match_over:
        best = max(int(p.score or 0) for p in players) if players else 0
        leaders = [
            {'id': str(p.pk), 'name': p.display_name, 'score': int(p.score or 0)}
            for p in players if int(p.score or 0) == best
        ]

    result = {
        'round_number': int(room.round_number or 1),
        'total_rounds': int(room.total_rounds or 1),
        'true_answer': (true_option or {}).get('text', ''),
        'true_option_id': str((true_option or {}).get('id') or ''),
        'options': result_options,
        'players': [
            {
                'id': str(p.pk),
                'name': p.display_name,
                'round_points': int(p.round_score or 0),
                'score': int(p.score or 0),
                'fake_answer': p.fake_answer,
                'pick_option_id': p.pick_option_id,
                'pick_text': (option_by_id.get(p.pick_option_id) or {}).get('text', ''),
                'correct_pick': bool(p.correct_pick),
                'fooled_count': int(p.fooled_count or 0),
                'picked': bool(p.picked),
            }
            for p in players
        ],
        'leaderboard': _sort_leaderboard(players),
        'match_over': match_over,
        'leaders': leaders,
        'category': room.question.get('category') or room.category,
        'category_label': _category_label(
            room.question.get('category') or room.category
        ),
        'fun_fact': (room.question or {}).get('fun_fact') or '',
    }

    room.result = result
    room.status = 'REVEAL'
    room.deadline_at = None
    room.finished_at = _now()
    room.save()
    return room, result


def reveal_round(room_code):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if room.status != 'PICKING':
            return room, room.result if room.status in ('REVEAL', 'FINISHED') else None
        return _reveal_locked(room)


# ---------------------------------------------------------------------------
# Phase progression / next round
# ---------------------------------------------------------------------------

def advance_phase(room_code):
    """Finalize a WRITING/PICKING phase whose deadline has passed."""
    now = _now()
    snapshot = (
        TurtaRoom.objects.filter(room_code=normalize_room_code(room_code))
        .only('status', 'deadline_at')
        .first()
    )
    if not snapshot or snapshot.status not in ('WRITING', 'PICKING'):
        return None
    if not snapshot.deadline_at or now < snapshot.deadline_at:
        return None

    with transaction.atomic():
        room = _lock_room(room_code)
        if not room or room.status not in ('WRITING', 'PICKING'):
            return None
        if not room.deadline_at or _now() < room.deadline_at:
            return None
        if room.status == 'WRITING':
            _start_picking_locked(room)
        else:
            _reveal_locked(room)
        return room.status


def auto_advance_reveal(room_code):
    """Move from REVEAL to the next question (or the final leaderboard)."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room or room.status != 'REVEAL' or not room.finished_at:
            return None
        deadline = room.finished_at + timedelta(seconds=REVEAL_SECONDS)
        if _now() < deadline:
            return None

        players = _players(room)
        if int(room.round_number or 1) < int(room.total_rounds or 1):
            room.round_number = int(room.round_number or 1) + 1
            room.status = 'GENERATING'
            room.question = {}
            room.options = []
            room.result = {}
            room.started_at = None
            room.deadline_at = None
            room.finished_at = None
            room.expires_at = _new_expiry()
            room.save()
            for player in players:
                player.reset_round()
                player.save()
            return 'generate'

        room.status = 'FINISHED'
        room.deadline_at = None
        room.expires_at = _new_expiry()
        room.save(update_fields=[
            'status', 'deadline_at', 'expires_at', 'updated_at',
        ])
        return 'finished'


def rematch(room_code, player_id):
    """Host returns the finished room to the lobby with scores cleared."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if not room.host_id or str(room.host_id) != str(player_id):
            raise ApiError('Yeni oyunu yalnızca oda sahibi başlatabilir.', 403, 'not_host')
        if room.status != 'FINISHED':
            raise ApiError('Yeni oyun için önce oyunun bitmesi gerekir.', 409, 'game_running')

        room.status = 'WAITING'
        room.round_number = 0
        room.question = {}
        room.options = []
        room.result = {}
        room.used_questions = []
        room.started_at = None
        room.deadline_at = None
        room.finished_at = None
        room.expires_at = _new_expiry()
        room.save()
        for player in _players(room):
            player.score = 0
            player.reset_round()
            player.save()
        return room


def room_context(room_code):
    """Minimal snapshot the WebSocket worker needs before an AI call."""
    return (
        TurtaRoom.objects.filter(room_code=normalize_room_code(room_code))
        .values(
            'status', 'category', 'used_questions', 'round_number',
            'total_rounds', 'duration_seconds', 'pick_seconds',
        )
        .first()
    )


def timer_info(room_code):
    return (
        TurtaRoom.objects.filter(room_code=normalize_room_code(room_code))
        .values('status', 'deadline_at', 'finished_at', 'round_number', 'total_rounds')
        .first()
    )


def expire_phase_if_needed(room_code):
    """Idempotent self-heal used by HTTP polling and WebSocket state sends."""
    changed = advance_phase(room_code)
    advanced = auto_advance_reveal(room_code)
    return bool(changed or advanced)


# ---------------------------------------------------------------------------
# Joker
# ---------------------------------------------------------------------------

def consume_joker(room_code, player_id):
    """Atomically claim the player's one joker for this round."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        player = TurtaPlayer.objects.select_for_update().filter(
            pk=player_id, room=room
        ).first()
        if not player:
            raise ApiError('Oyuncu bulunamadı.', 404, 'player_not_found')
        if room.status != 'WRITING':
            raise ApiError('Joker yalnızca blöf yazarken kullanılabilir.', 409, 'invalid_status')
        if room.deadline_at and _now() >= room.deadline_at:
            raise ApiError('Süre doldu.', 409, 'time_up')
        if player.submitted:
            raise ApiError('Blöfünü gönderdikten sonra joker kullanılamaz.', 409, 'already_submitted')
        if player.joker_used:
            raise ApiError('Bu tur jokerini zaten kullandın.', 409, 'joker_used')

        player.joker_used = True
        player.save(update_fields=['joker_used'])
        return {
            'question': str((room.question or {}).get('question') or ''),
            'answer': str((room.question or {}).get('answer') or ''),
            'category': str((room.question or {}).get('category') or room.category),
        }


def release_joker(player_id):
    TurtaPlayer.objects.filter(pk=player_id).update(joker_used=False)


# ---------------------------------------------------------------------------
# Serialization (per viewer)
# ---------------------------------------------------------------------------

def state_for(room_code, token):
    room = (
        TurtaRoom.objects.filter(room_code=normalize_room_code(room_code))
        .prefetch_related('players')
        .first()
    )
    if not room:
        return None
    player = authenticate(room.room_code, token)
    if not player:
        return None

    players = _players(room)
    connected = _connected(players)
    status = room.status
    show_question = status in ('WRITING', 'PICKING', 'REVEAL', 'FINISHED')
    show_reveal = status in ('REVEAL', 'FINISHED')
    show_pick_options = status == 'PICKING'

    question = None
    if show_question and (room.question or {}).get('question'):
        category_key = room.question.get('category') or room.category
        question = {
            'text': room.question.get('question') or '',
            'category': category_key,
            'category_label': _category_label(category_key),
            'difficulty': room.question.get('difficulty') or 'zor',
        }
        if show_reveal:
            question['answer'] = room.question.get('answer') or ''
            question['fun_fact'] = room.question.get('fun_fact') or ''

    options = []
    if show_pick_options:
        for option in room.options or []:
            if (
                not option.get('is_true')
                and str(option.get('author_id') or '') == str(player.pk)
            ):
                continue
            options.append({
                'id': str(option.get('id')),
                'text': option.get('text') or '',
            })

    auto_advance_at = None
    if status == 'REVEAL' and room.finished_at:
        auto_advance_at = room.finished_at + timedelta(seconds=REVEAL_SECONDS)

    submitted_count = sum(1 for p in players if p.submitted)
    picked_count = sum(1 for p in players if p.picked)

    state = {
        'type': 'state',
        'room_code': room.room_code,
        'status': status,
        'category': room.category,
        'category_label': _category_label(room.category),
        'category_choices': [
            {'id': key, 'label': label} for key, label in CATEGORY_CHOICES
        ],
        'total_rounds': room.total_rounds,
        'total_round_choices': list(TOTAL_ROUND_CHOICES),
        'round_number': int(room.round_number or 0),
        'duration_seconds': room.duration_seconds,
        'duration_choices': list(DURATION_CHOICES),
        'pick_seconds': room.pick_seconds,
        'pick_duration_choices': list(PICK_DURATION_CHOICES),
        'host_id': str(room.host_id) if room.host_id else '',
        'min_players': MIN_PLAYERS,
        'max_players': MAX_PLAYERS,
        'server_now': _now().isoformat(),
        'started_at': room.started_at.isoformat() if room.started_at else None,
        'deadline_at': room.deadline_at.isoformat() if room.deadline_at else None,
        'auto_advance_at': auto_advance_at.isoformat() if auto_advance_at else None,
        'auto_advance_seconds': REVEAL_SECONDS,
        'question': question,
        'options': options,
        'players': [
            {
                'id': str(p.pk),
                'name': p.display_name,
                'is_host': str(p.pk) == str(room.host_id or ''),
                'connected': bool(p.connected),
                'score': int(p.score or 0),
                'round_score': int(p.round_score or 0),
                'submitted': bool(p.submitted),
                'picked': bool(p.picked),
            }
            for p in players
        ],
        'you': {
            'id': str(player.pk),
            'name': player.display_name,
            'is_host': str(player.pk) == str(room.host_id or ''),
            'score': int(player.score or 0),
            'round_score': int(player.round_score or 0),
            'fake_answer': player.fake_answer or '',
            'submitted': bool(player.submitted),
            'joker_used': bool(player.joker_used),
            'pick_option_id': player.pick_option_id or '',
            'picked': bool(player.picked),
            'correct_pick': player.correct_pick,
            'fooled_count': player.fooled_count,
        },
        'submitted_count': submitted_count,
        'picked_count': picked_count,
        'connected_count': len(connected),
        'leaderboard': _sort_leaderboard(players),
        'can_start': (
            str(player.pk) == str(room.host_id or '')
            and status == 'WAITING'
            and len(players) >= MIN_PLAYERS
            and all(p.connected for p in players)
        ),
        'can_rematch': (
            str(player.pk) == str(room.host_id or '') and status == 'FINISHED'
        ),
        'result': room.result if show_reveal else None,
    }
    return state


# ---------------------------------------------------------------------------
# Public default helpers (used by views/templates)
# ---------------------------------------------------------------------------

def default_category():
    return _default_category()


def default_duration():
    return _default_duration()


def default_pick_duration():
    return _default_pick_duration()


def default_total_rounds():
    return _default_total_rounds()
