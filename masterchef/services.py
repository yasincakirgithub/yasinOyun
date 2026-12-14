"""Room lifecycle, authoritative selection rules and result serialization."""

from __future__ import annotations

import logging
import random
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from .ai import fallback_rounds, judge_round
from .models import (
    CUISINE_CHOICES,
    DECOY_COUNT,
    DEFAULT_CUISINE,
    DEFAULT_DURATION,
    DEFAULT_TOTAL_ROUNDS,
    DURATION_CHOICES,
    MAX_PLAYERS,
    MIN_PLAYERS,
    ROOM_TTL_HOURS,
    TOTAL_ROUND_CHOICES,
    TRUE_COUNT,
    ChefPlayer,
    ChefRoom,
)
from .scoring import decide, score_selection
from .utils import (
    ApiError,
    build_image_url,
    clean_display_name,
    generate_room_code,
    hash_token,
    name_key,
    new_session_token,
    normalize_room_code,
    valid_room_code,
)

logger = logging.getLogger(__name__)

MAX_SELECTIONS = TRUE_COUNT
# Seat labels by join order: first player is "A", second "B", and so on.
LABELS = tuple(chr(ord('A') + index) for index in range(26))


def _labels_for(players) -> list[str]:
    return [LABELS[index] for index in range(len(players))]


def _initial_match_scores(room) -> dict:
    return {label: 0 for label in _labels_for(list(room.players.all()))}
GENERATION_STALE_SECONDS = 120
JUDGING_STALE_SECONDS = 120
# Result screen is shown this long before the next dish starts by itself.
AUTO_ADVANCE_SECONDS = 10


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now():
    return timezone.now()


def _new_expiry():
    return _now() + timedelta(hours=ROOM_TTL_HOURS)


def _lock_room(room_code: str) -> ChefRoom | None:
    return (
        ChefRoom.objects.select_for_update()
        .filter(room_code=normalize_room_code(room_code))
        .first()
    )


def default_duration() -> int:
    """Configured lobby default, constrained to the supported durations."""
    try:
        seconds = int(getattr(settings, 'MASTERCHEF_DEFAULT_DURATION', DEFAULT_DURATION))
    except (TypeError, ValueError):
        return DEFAULT_DURATION
    return seconds if seconds in DURATION_CHOICES else DEFAULT_DURATION


def _clean_duration(value) -> int:
    try:
        seconds = int(value)
    except (TypeError, ValueError):
        seconds = default_duration()
    return seconds if seconds in DURATION_CHOICES else default_duration()


def default_total_rounds() -> int:
    try:
        rounds = int(
            getattr(settings, 'MASTERCHEF_DEFAULT_ROUNDS', DEFAULT_TOTAL_ROUNDS)
        )
    except (TypeError, ValueError):
        return DEFAULT_TOTAL_ROUNDS
    return rounds if rounds in TOTAL_ROUND_CHOICES else DEFAULT_TOTAL_ROUNDS


def _clean_total_rounds(value) -> int:
    try:
        rounds = int(value)
    except (TypeError, ValueError):
        rounds = default_total_rounds()
    return rounds if rounds in TOTAL_ROUND_CHOICES else default_total_rounds()


def default_cuisine() -> str:
    value = str(
        getattr(settings, 'MASTERCHEF_DEFAULT_CUISINE', DEFAULT_CUISINE) or ''
    ).strip().lower()
    return value if value in dict(CUISINE_CHOICES) else DEFAULT_CUISINE


def _clean_cuisine(value) -> str:
    value = str(value or '').strip().lower()
    return value if value in dict(CUISINE_CHOICES) else default_cuisine()


def _build_options(round_data: dict) -> list[dict]:
    true_ingredients = round_data.get('true_ingredients') or []
    decoy_ingredients = round_data.get('decoy_ingredients') or []
    options = []
    for item in true_ingredients:
        name = str((item or {}).get('name') or '').strip()
        if not name:
            continue
        options.append({
            'id': f'o{secrets.token_hex(4)}',
            'name': name,
            'is_true': True,
        })
    for name in decoy_ingredients[:DECOY_COUNT]:
        name = str(name or '').strip()
        if not name:
            continue
        options.append({
            'id': f'o{secrets.token_hex(4)}',
            'name': name,
            'is_true': False,
        })
    random.shuffle(options)
    return options


def _option_map(room: ChefRoom) -> dict:
    return {
        str(option.get('id')): option
        for option in (room.options or [])
        if option.get('id')
    }


def _selected_names(room: ChefRoom, player: ChefPlayer) -> list[str]:
    options = _option_map(room)
    names = []
    for option_id in player.selections or []:
        option = options.get(str(option_id))
        if option and option.get('name'):
            names.append(option['name'])
    return names


def _submitted_ms(room: ChefRoom, player: ChefPlayer) -> int | None:
    if not player.submitted_at or not room.started_at:
        return None
    return max(0, int((player.submitted_at - room.started_at).total_seconds() * 1000))


def _player_score(room: ChefRoom, player: ChefPlayer) -> dict:
    selected = _selected_names(room, player)
    scored = score_selection(room.true_ingredients or [], selected)
    scored['name'] = player.display_name
    scored['selected'] = selected
    scored['submitted'] = bool(player.submitted)
    scored['submitted_ms'] = _submitted_ms(room, player)
    return scored


# ---------------------------------------------------------------------------
# Room creation / joining / auth
# ---------------------------------------------------------------------------

def create_room(display_name, duration=None, total_rounds=None, cuisine=None):
    display_name = clean_display_name(display_name)
    seconds = _clean_duration(duration)
    rounds = _clean_total_rounds(
        total_rounds if total_rounds is not None else default_total_rounds()
    )
    theme = _clean_cuisine(cuisine if cuisine is not None else default_cuisine())

    room = None
    for _ in range(12):
        code = generate_room_code()
        if ChefRoom.objects.filter(room_code=code).exists():
            continue
        try:
            with transaction.atomic():
                room = ChefRoom.objects.create(
                    room_code=code,
                    status='WAITING',
                    duration_seconds=seconds,
                    total_rounds=rounds,
                    cuisine=theme,
                    expires_at=_new_expiry(),
                )
            break
        except IntegrityError:
            # Lost a race for this code; try another one.
            continue
    if room is None:
        raise ApiError('Oda kodu üretilemedi, tekrar dene.', 503, 'room_code_failed')

    token = new_session_token()
    player = ChefPlayer.objects.create(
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

        existing = ChefPlayer.objects.filter(room=room, name_key=key).first()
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
        player = ChefPlayer.objects.create(
            room=room,
            display_name=display_name,
            name_key=key,
            session_token_hash=hash_token(token),
            connected=False,
        )
        return room, player, token, False


def authenticate(room_code: str, token: str) -> ChefPlayer | None:
    if not token:
        return None
    code = normalize_room_code(room_code)
    return (
        ChefPlayer.objects.select_related('room')
        .filter(room__room_code=code, session_token_hash=hash_token(token))
        .first()
    )


def mark_connected(player_id, connected: bool):
    """Track live sockets instead of a single boolean.

    A refresh opens the new socket before the old one closes, so a plain
    ``connected = False`` on disconnect could leave a present player marked
    offline and block the host from starting. Counting sockets fixes that.
    """
    if connected:
        ChefPlayer.objects.filter(pk=player_id).update(
            connected=True,
            connection_count=F('connection_count') + 1,
            last_seen_at=_now(),
        )
        return
    with transaction.atomic():
        player = ChefPlayer.objects.select_for_update().filter(pk=player_id).first()
        if not player:
            return
        player.connection_count = max(0, (player.connection_count or 0) - 1)
        player.connected = player.connection_count > 0
        player.last_seen_at = _now()
        player.save(
            update_fields=['connection_count', 'connected', 'last_seen_at']
        )


# ---------------------------------------------------------------------------
# Host controls
# ---------------------------------------------------------------------------

def set_settings(room_code, player_id, duration=None, total_rounds=None, cuisine=None):
    """Update any lobby setting; only the host and only while waiting."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if not room.host_id or str(room.host_id) != str(player_id):
            raise ApiError('Ayarları yalnızca oda sahibi değiştirebilir.', 403, 'not_host')
        if room.status != 'WAITING':
            raise ApiError('Ayarlar yalnızca bekleme odasında değiştirilebilir.', 409, 'round_started')

        changed = ['updated_at']
        if duration is not None:
            room.duration_seconds = _clean_duration(duration)
            changed.append('duration_seconds')
        if total_rounds is not None:
            room.total_rounds = _clean_total_rounds(total_rounds)
            changed.append('total_rounds')
        if cuisine is not None:
            room.cuisine = _clean_cuisine(cuisine)
            changed.append('cuisine')
        room.save(update_fields=changed)
        return room


def set_duration(room_code, player_id, seconds):
    return set_settings(room_code, player_id, duration=seconds)


def start_game(room_code, player_id):
    """Validate and switch the room to GENERATING; the caller generates the dish."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if not room.host_id or str(room.host_id) != str(player_id):
            raise ApiError('Oyunu yalnızca oda sahibi başlatabilir.', 403, 'not_host')
        if room.status == 'GENERATING':
            raise ApiError('Yemek zaten hazırlanıyor.', 409, 'generating')
        if room.status != 'WAITING':
            raise ApiError('Oyun şu anda başlatılamaz.', 409, 'invalid_status')

        players = list(room.players.all())
        if len(players) < MIN_PLAYERS:
            raise ApiError('En az iki oyuncu gerekli.', 409, 'not_enough_players')
        if len(players) > MAX_PLAYERS:
            raise ApiError('Oda dolu.', 409, 'room_full')
        if not all(p.connected for p in players):
            raise ApiError('Bütün oyuncuların bağlantısı açık olmalı.', 409, 'player_disconnected')

        room.status = 'GENERATING'
        room.round_number = 1
        room.prepared_rounds = []
        room.match_scores = {}
        room.dish_name = ''
        room.dish_description = ''
        room.dish_cuisine = ''
        room.image_prompt = ''
        room.true_ingredients = []
        room.decoy_ingredients = []
        room.options = []
        room.winner = None
        room.result = {}
        room.started_at = None
        room.deadline_at = None
        room.finished_at = None
        room.expires_at = _new_expiry()
        room.save()

        for player in players:
            player.reset_round()
            player.save()
        return room


def _apply_dish_fields(room: ChefRoom, round_data: dict):
    room.dish_name = str(round_data.get('dish') or 'Gizemli Tabak')[:80]
    room.dish_description = str(round_data.get('description') or '')[:400]
    room.dish_cuisine = str(round_data.get('cuisine') or '')[:60]
    room.image_prompt = str(round_data.get('image_prompt') or '')[:400]
    room.true_ingredients = round_data.get('true_ingredients') or []
    room.decoy_ingredients = round_data.get('decoy_ingredients') or []
    room.options = _build_options(round_data)


def _start_round(room: ChefRoom, round_data: dict):
    """Apply one dish and start its timer without touching round numbering."""
    now = _now()
    _apply_dish_fields(room, round_data)
    room.status = 'IN_PROGRESS'
    room.started_at = now
    room.deadline_at = now + timedelta(seconds=room.duration_seconds)
    room.finished_at = None
    room.winner = None
    room.result = {}
    room.save()
    for player in room.players.all():
        player.reset_round()
        player.save()


def _normalise_batch(rounds, count: int, cuisine: str) -> list[dict]:
    clean, seen = [], set()
    for item in rounds or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get('dish') or '').strip()
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        clean.append(item)
        if len(clean) >= count:
            break
    if len(clean) < count:
        clean.extend(
            fallback_rounds(count - len(clean), cuisine, exclude=list(seen))
        )
    return clean[:count]


def apply_match(room_code, rounds):
    """Store the whole AI-generated menu and start the first round."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if room.status != 'GENERATING':
            return room
        menu = _normalise_batch(rounds, room.total_rounds, room.cuisine)
        room.prepared_rounds = menu
        room.round_number = 1
        room.match_scores = _initial_match_scores(room)
        _start_round(room, menu[0])
        return room


def apply_fallback_match(room_code):
    """Start a room with curated fallback dishes (AI unavailable/timeout)."""
    room = ChefRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).first()
    if not room:
        return room
    apply_match(
        room.room_code,
        fallback_rounds(room.total_rounds, room.cuisine),
    )
    return room


def apply_round(room_code, round_data: dict):
    """Compatibility helper: treat a single dish as a one-dish match."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if room.status != 'GENERATING':
            return room
        room.prepared_rounds = [round_data]
        room.round_number = 1
        room.match_scores = _initial_match_scores(room)
        _start_round(room, round_data)
        return room


def recover_stale_generation(room_code):
    """Rescue a room left in GENERATING by a disconnected host.

    The dish request runs inside the host's WebSocket handler; if that socket
    dies mid-request the room would otherwise stay stuck forever. Once the
    generation is older than any realistic request, pay the round with the
    curated fallback dish so both players can keep playing.
    """
    room = ChefRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).first()
    if not room or room.status != 'GENERATING':
        return False
    age = (_now() - room.updated_at).total_seconds()
    if age < GENERATION_STALE_SECONDS:
        return False
    logger.warning(
        'Recovering stale dish generation for room %s (%.0fs)',
        room.room_code,
        age,
    )
    apply_match(
        room.room_code,
        fallback_rounds(room.total_rounds, room.cuisine),
    )
    return True


def recover_stale_judging(room_code):
    """Finish a round left in JUDGING by a worker that died mid-scoring."""
    room = ChefRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).first()
    if not room or room.status != 'JUDGING':
        return False
    age = (_now() - room.updated_at).total_seconds()
    if age < JUDGING_STALE_SECONDS:
        return False
    logger.warning(
        'Recovering stale judging for room %s (%.0fs)', room.room_code, age
    )
    _, result = finish_round(room.room_code, already_claimed=True)
    return result is not None


def _advance_round_locked(room: ChefRoom):
    """Start the next prepared dish, or reset to the lobby after the last one."""
    if room.round_number < room.total_rounds:
        next_index = room.round_number
        prepared = list(room.prepared_rounds or [])
        if next_index < len(prepared):
            next_round = prepared[next_index]
        else:
            next_round = fallback_rounds(1, room.cuisine)[0]
        room.round_number += 1
        room.expires_at = _new_expiry()
        _start_round(room, next_round)
        return room

    room.status = 'WAITING'
    room.dish_name = ''
    room.dish_description = ''
    room.dish_cuisine = ''
    room.image_prompt = ''
    room.true_ingredients = []
    room.decoy_ingredients = []
    room.options = []
    room.prepared_rounds = []
    room.match_scores = {}
    room.round_number = 0
    room.winner = None
    room.result = {}
    room.started_at = None
    room.deadline_at = None
    room.finished_at = None
    room.expires_at = _new_expiry()
    room.save()
    for player in room.players.all():
        player.reset_round()
        player.save()
    return room


def auto_advance(room_code):
    """Start the next dish automatically after a result screen.

    Safe to call from any socket or retry loop: the status check inside the
    transaction makes the FINISHED -> IN_PROGRESS transition happen once.
    Returns the room when it advanced, ``None`` otherwise.
    """
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room or room.status != 'FINISHED':
            return None
        if room.round_number >= room.total_rounds:
            return None
        players = list(room.players.all())
        if len(players) < MIN_PLAYERS or not all(p.connected for p in players):
            return None
        return _advance_round_locked(room)


def rematch(room_code, player_id):
    """Advance to the next prepared dish, or open a fresh match after the last one."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        if not room.host_id or str(room.host_id) != str(player_id):
            raise ApiError('Yeni eli yalnızca oda sahibi başlatabilir.', 403, 'not_host')
        if room.status != 'FINISHED':
            raise ApiError('Yeni el için önce elin bitmesi gerekir.', 409, 'round_running')
        if room.players.count() < MIN_PLAYERS:
            raise ApiError('En az iki oyuncu gerekli.', 409, 'not_enough_players')
        return _advance_round_locked(room)


# ---------------------------------------------------------------------------
# Player actions
# ---------------------------------------------------------------------------

def toggle_selection(room_code, player_id, option_id):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        player = ChefPlayer.objects.select_for_update().filter(
            pk=player_id, room=room
        ).first()
        if not player:
            raise ApiError('Oyuncu bulunamadı.', 404, 'player_not_found')
        if room.status != 'IN_PROGRESS':
            raise ApiError('Seçim aşamasında değilsin.', 409, 'invalid_status')
        if room.deadline_at and _now() >= room.deadline_at:
            raise ApiError('Süre doldu.', 409, 'time_up')
        if player.submitted:
            raise ApiError('Seçimlerini zaten gönderdin.', 409, 'already_submitted')

        option_id = str(option_id or '')
        if option_id not in _option_map(room):
            raise ApiError('Geçersiz malzeme.', 400, 'invalid_option')

        selections = list(player.selections or [])
        if option_id in selections:
            selections.remove(option_id)
        else:
            if len(selections) >= MAX_SELECTIONS:
                raise ApiError('Daha fazla malzeme seçemezsin.', 409, 'selection_limit')
            selections.append(option_id)

        player.selections = selections
        player.save(update_fields=['selections'])
        return room, player


def submit_selections(room_code, player_id):
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room:
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        player = ChefPlayer.objects.select_for_update().filter(
            pk=player_id, room=room
        ).first()
        if not player:
            raise ApiError('Oyuncu bulunamadı.', 404, 'player_not_found')
        if room.status != 'IN_PROGRESS':
            raise ApiError('Seçim aşamasında değilsin.', 409, 'invalid_status')
        if player.submitted:
            return room, player
        if room.deadline_at and _now() >= room.deadline_at:
            raise ApiError('Süre doldu.', 409, 'time_up')

        player.submitted = True
        player.submitted_at = _now()
        player.save(update_fields=['submitted', 'submitted_at'])
        return room, player


def all_submitted(room_code) -> bool:
    room = ChefRoom.objects.filter(room_code=normalize_room_code(room_code)).first()
    if not room:
        return False
    players = list(room.players.all())
    return len(players) >= MIN_PLAYERS and all(p.submitted for p in players)


# Backwards-compatible name (the WebSocket consumer and older tests use it).
def both_submitted(room_code) -> bool:
    return all_submitted(room_code)


# ---------------------------------------------------------------------------
# Round finalization
# ---------------------------------------------------------------------------

def claim_finish(room_code):
    """Atomically move IN_PROGRESS -> JUDGING. Returns the room or None."""
    with transaction.atomic():
        room = _lock_room(room_code)
        if not room or room.status != 'IN_PROGRESS':
            return None
        room.status = 'JUDGING'
        room.save(update_fields=['status', 'updated_at'])
        return room


def finish_round(room_code, already_claimed=False):
    """Score the round. Idempotent: returns ``(room, result)``.

    ``result`` is ``None`` when another worker already finished the round or
    the room was not in a playable state. Pass ``already_claimed=True`` when
    the caller has just moved the room to JUDGING (so the UI can show the
    evaluating state before the slow referee call).
    """
    if already_claimed:
        room = ChefRoom.objects.filter(
            room_code=normalize_room_code(room_code)
        ).first()
        if not room or room.status != 'JUDGING':
            return room, (room.result if room and room.status == 'FINISHED' else None)
    else:
        room = claim_finish(room_code)
        if room is None:
            current = ChefRoom.objects.filter(
                room_code=normalize_room_code(room_code)
            ).first()
            return current, (
                current.result
                if current and current.status == 'FINISHED'
                else None
            )

    players = list(room.players.all())
    if len(players) < MIN_PLAYERS:
        with transaction.atomic():
            room = _lock_room(room_code)
            room.status = 'ABANDONED'
            room.save(update_fields=['status', 'updated_at'])
        return room, None

    labels = _labels_for(players)
    scored = {label: _player_score(room, player) for label, player in zip(labels, players)}
    deterministic = decide({
        label: {
            'correct_count': scored[label]['correct_count'],
            'wrong_count': scored[label]['wrong_count'],
            'submitted_ms': scored[label]['submitted_ms'],
            'score': scored[label]['score'],
        }
        for label in labels
    })

    judge = None
    # The objective counts decide the round. The AI referee is only consulted
    # for an otherwise exact tie, so a model hallucination can never overturn a
    # clearly more complete selection (the reference decision pattern).
    if deterministic['winner'] == 'TIE':
        try:
            judge = judge_round(
                room.dish_name,
                room.true_ingredients or [],
                {
                    label: {
                        'name': scored[label]['name'],
                        'selected': scored[label]['selected'],
                    }
                    for label in labels
                },
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning('Master Chef judge failed for %s: %s', room.room_code, type(exc).__name__)

    winner = deterministic['winner']
    reason = deterministic['reason']
    # Reasons start with the seat label ("A ..."); show the player's name.
    if winner in labels and reason.startswith(winner + ' '):
        reason = scored[winner]['name'] + reason[len(winner):]
    judged_by = 'rules'
    scores = {
        label: scored[label]['score'] for label in labels
    }
    if judge:
        judged_by = 'nvidia'
        reason = judge.get('reason') or reason
        judge_winner = judge.get('winner')
        if judge_winner in (*labels, 'TIE'):
            winner = judge_winner

    total_rounds = max(1, int(room.total_rounds or 1))
    round_number = max(1, int(room.round_number or 1))
    match_scores = {label: int((room.match_scores or {}).get(label, 0)) for label in labels}
    if winner in labels:
        match_scores[winner] += 1
    match_over = round_number >= total_rounds
    match_winner = 'TIE'
    leaders = []
    if match_over:
        best = max(match_scores.values())
        leaders = [label for label in labels if match_scores[label] == best]
        match_winner = leaders[0] if len(leaders) == 1 else 'TIE'

    result = {
        'winner': winner,
        'reason': reason,
        'judged_by': judged_by,
        'round_number': round_number,
        'total_rounds': total_rounds,
        'match_over': match_over,
        'match_winner': match_winner,
        'match_leaders': leaders,
        'match_scores': match_scores,
        'scores': scores,
        'players': {
            label: {
                'name': scored[label]['name'],
                'correct': scored[label]['correct'],
                'wrong': scored[label]['wrong'],
                'missed': scored[label]['missed'],
                'correct_count': scored[label]['correct_count'],
                'wrong_count': scored[label]['wrong_count'],
                'missed_count': scored[label]['missed_count'],
                'score': scored[label]['score'],
                'submitted': scored[label]['submitted'],
            }
            for label in labels
        },
        'true_ingredients': [
            str((item or {}).get('name') or '')
            for item in (room.true_ingredients or [])
            if (item or {}).get('name')
        ],
        'decoy_ingredients': list(room.decoy_ingredients or []),
    }

    winner_player = None
    if winner in labels:
        winner_player = players[labels.index(winner)]

    with transaction.atomic():
        room = _lock_room(room_code)
        if not room or room.status != 'JUDGING':
            return room, None
        room.status = 'FINISHED'
        room.winner = winner_player
        room.result = result
        room.match_scores = match_scores
        room.finished_at = _now()
        room.save()
        for label, player in zip(labels, players):
            ChefPlayer.objects.filter(pk=player.pk).update(
                score=scored[label]['score'],
                correct_count=scored[label]['correct_count'],
                wrong_count=scored[label]['wrong_count'],
                missed_count=scored[label]['missed_count'],
            )
    return room, result


def timer_info(room_code):
    """Lightweight status/deadline snapshot used by WebSocket timer tasks."""
    return (
        ChefRoom.objects.filter(room_code=normalize_room_code(room_code))
        .values('status', 'deadline_at')
        .first()
    )


def expire_round_if_needed(room_code):
    """Finalize an IN_PROGRESS round whose deadline has passed.

    Idempotent: any worker (WebSocket timer or HTTP poll) may call this. The
    atomic transition in :func:`finish_round` ensures only one scores it.
    """
    room = ChefRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).only('status', 'deadline_at').first()
    if not room or room.status != 'IN_PROGRESS' or not room.deadline_at:
        return False
    if _now() < room.deadline_at:
        return False
    _, result = finish_round(room.room_code)
    return result is not None


# ---------------------------------------------------------------------------
# Serialization (per viewer)
# ---------------------------------------------------------------------------

def state_for(room_code: str, token: str) -> dict | None:
    room = ChefRoom.objects.filter(
        room_code=normalize_room_code(room_code)
    ).prefetch_related('players').first()
    if not room:
        return None
    player = authenticate(room.room_code, token)
    if not player:
        return None

    players = list(room.players.all())
    labels = _labels_for(players)
    label_by_id = {str(p.pk): labels[i] for i, p in enumerate(players)}
    show_options = room.status in ('IN_PROGRESS', 'JUDGING', 'FINISHED')
    show_result = room.status == 'FINISHED'
    players_ready = len(players) >= MIN_PLAYERS and all(p.connected for p in players)
    total_rounds = max(1, int(room.total_rounds or 1))
    round_number = int(room.round_number or 0)
    auto_advance_at = None
    if (
        room.status == 'FINISHED'
        and round_number < total_rounds
        and room.finished_at
    ):
        auto_advance_at = room.finished_at + timedelta(
            seconds=AUTO_ADVANCE_SECONDS
        )

    state = {
        'type': 'state',
        'room_code': room.room_code,
        'status': room.status,
        'duration_seconds': room.duration_seconds,
        'duration_choices': list(DURATION_CHOICES),
        'total_rounds': room.total_rounds,
        'total_round_choices': list(TOTAL_ROUND_CHOICES),
        'cuisine': room.cuisine,
        'cuisine_choices': [
            {'id': key, 'label': label} for key, label in CUISINE_CHOICES
        ],
        'is_final_round': (room.round_number or 0) >= (room.total_rounds or 1),
        'match_scores': {
            label: int((room.match_scores or {}).get(label, 0))
            for label in labels
        },
        'min_players': MIN_PLAYERS,
        'max_players': MAX_PLAYERS,
        'max_selections': MAX_SELECTIONS,
        'round_number': room.round_number,
        'host_id': str(room.host_id) if room.host_id else '',
        'server_now': _now().isoformat(),
        'started_at': room.started_at.isoformat() if room.started_at else None,
        'deadline_at': room.deadline_at.isoformat() if room.deadline_at else None,
        'dish': {
            'name': room.dish_name,
            'description': room.dish_description,
            'cuisine': room.dish_cuisine,
            'image_url': build_image_url(room.image_prompt, room.room_code),
        } if room.dish_name else None,
        'options': [
            {'id': str(option.get('id')), 'name': option.get('name')}
            for option in (room.options or [])
        ] if show_options else [],
        'players': [
            {
                'id': str(p.pk),
                'label': label_by_id.get(str(p.pk), ''),
                'name': p.display_name,
                'is_host': str(p.pk) == str(room.host_id or ''),
                'connected': p.connected,
                'submitted': p.submitted,
                'selection_count': len(p.selections or []),
            }
            for p in players
        ],
        'you': {
            'id': str(player.pk),
            'label': label_by_id.get(str(player.pk), ''),
            'name': player.display_name,
            'is_host': str(player.pk) == str(room.host_id or ''),
            'selections': list(player.selections or []),
            'submitted': player.submitted,
            'score': player.score,
            'correct_count': player.correct_count,
            'wrong_count': player.wrong_count,
            'missed_count': player.missed_count,
        },
        'result': room.result if show_result else None,
        'auto_advance_at': auto_advance_at.isoformat() if auto_advance_at else None,
        'auto_advance_seconds': AUTO_ADVANCE_SECONDS,
        'auto_advance_ready': players_ready,
        'can_start': (
            str(player.pk) == str(room.host_id or '')
            and room.status == 'WAITING'
            and len(players) >= MIN_PLAYERS
            and all(p.connected for p in players)
        ),
        'can_rematch': (
            str(player.pk) == str(room.host_id or '')
            and room.status == 'FINISHED'
            and len(players) >= MIN_PLAYERS
        ),
    }
    return state
