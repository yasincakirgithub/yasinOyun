"""HTTP entry points for Turta (room creation, joining and state)."""

from __future__ import annotations

import logging

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from . import services
from .models import (
    CATEGORY_CHOICES,
    DURATION_CHOICES,
    MAX_PLAYERS,
    MIN_PLAYERS,
    PICK_DURATION_CHOICES,
    TOTAL_ROUND_CHOICES,
    TurtaRoom,
)
from .utils import (
    ApiError,
    allow_rate,
    bearer_token,
    client_ip,
    error_response,
    normalize_room_code,
    parse_json_body,
    valid_room_code,
)

logger = logging.getLogger(__name__)


def _choices():
    return [{'id': key, 'label': label} for key, label in CATEGORY_CHOICES]


def home(request):
    invite_code = normalize_room_code(
        request.GET.get('oda') or request.GET.get('room') or ''
    )
    return render(request, 'turta/home.html', {
        'category_choices': _choices(),
        'default_category': services.default_category(),
        'total_round_choices': list(TOTAL_ROUND_CHOICES),
        'default_total_rounds': services.default_total_rounds(),
        'duration_choices': list(DURATION_CHOICES),
        'default_duration': services.default_duration(),
        'pick_duration_choices': list(PICK_DURATION_CHOICES),
        'default_pick_duration': services.default_pick_duration(),
        'min_players': MIN_PLAYERS,
        'max_players': MAX_PLAYERS,
        'invite_code': invite_code if valid_room_code(invite_code) else '',
    })


def game_room(request, room_code):
    code = normalize_room_code(room_code)
    room = TurtaRoom.objects.filter(room_code=code).first() if valid_room_code(code) else None
    return render(request, 'turta/game_room.html', {
        'room_code': code,
        'room_exists': bool(room),
        'category_choices': _choices(),
        'default_category': services.default_category(),
        'total_round_choices': list(TOTAL_ROUND_CHOICES),
        'default_total_rounds': services.default_total_rounds(),
        'duration_choices': list(DURATION_CHOICES),
        'default_duration': services.default_duration(),
        'pick_duration_choices': list(PICK_DURATION_CHOICES),
        'default_pick_duration': services.default_pick_duration(),
        'min_players': MIN_PLAYERS,
        'max_players': MAX_PLAYERS,
    })


def _broadcast_state(room_code):
    layer = get_channel_layer()
    if not layer:
        return
    try:
        async_to_sync(layer.group_send)(
            'turta_room_%s' % room_code,
            {'type': 'state_changed'},
        )
    except Exception as exc:  # pragma: no cover - Redis optional in dev
        logger.warning(
            'Could not broadcast Turta room %s: %s',
            room_code,
            type(exc).__name__,
        )


@csrf_exempt
@require_http_methods(['POST'])
def api_create_room(request):
    try:
        if not allow_rate('create:%s' % client_ip(request), 10, 60):
            raise ApiError('Çok fazla oda oluşturma isteği. Biraz bekle.', 429, 'rate_limited')
        data = parse_json_body(request)
        room, player, token = services.create_room(
            data.get('name'),
            data.get('category'),
            data.get('total_rounds'),
            data.get('duration'),
            data.get('pick_seconds', data.get('pick_duration')),
        )
        _broadcast_state(room.room_code)
        response = JsonResponse({
            'success': True,
            'room_code': room.room_code,
            'player_id': str(player.pk),
            'session_token': token,
        }, status=201)
        response['Cache-Control'] = 'no-store'
        return response
    except Exception as exc:
        if not isinstance(exc, ApiError):
            logger.exception('Turta create room failed')
        return error_response(exc)


@csrf_exempt
@require_http_methods(['POST'])
def api_join_room(request):
    try:
        if not allow_rate('join:%s' % client_ip(request), 30, 60):
            raise ApiError('Çok fazla katılma isteği. Biraz bekle.', 429, 'rate_limited')
        data = parse_json_body(request)
        room_code = normalize_room_code(data.get('room_code'))
        if not valid_room_code(room_code):
            raise ApiError('Oda kodu 6 karakter olmalı.', 400, 'invalid_room_code')
        if not allow_rate(
            'join-room:%s:%s' % (room_code, client_ip(request)), 12, 60
        ):
            raise ApiError('Bu odaya çok fazla katılma denemesi yapıldı.', 429, 'rate_limited')
        room, player, token, rejoined = services.join_room(
            room_code,
            data.get('name'),
            data.get('session_token') or data.get('token') or '',
        )
        _broadcast_state(room.room_code)
        response = JsonResponse({
            'success': True,
            'room_code': room.room_code,
            'player_id': str(player.pk),
            'session_token': token,
            'rejoined': rejoined,
        })
        response['Cache-Control'] = 'no-store'
        return response
    except Exception as exc:
        if not isinstance(exc, ApiError):
            logger.exception('Turta join room failed')
        return error_response(exc)


@csrf_exempt
@require_http_methods(['POST'])
def api_set_settings(request, room_code):
    try:
        if not allow_rate('settings:%s' % client_ip(request), 30, 60):
            raise ApiError('Çok fazla ayar değiştirme isteği. Biraz bekle.', 429, 'rate_limited')
        code = normalize_room_code(room_code)
        if not valid_room_code(code):
            raise ApiError('Geçersiz oda kodu.', 400, 'invalid_room_code')
        data = parse_json_body(request)
        token = bearer_token(request.headers) or (
            request.headers.get('X-Player-Token') or ''
        ).strip()
        player = services.authenticate(code, token)
        if not player:
            raise ApiError('Oturum geçersiz; odaya yeniden katıl.', 401, 'invalid_session')
        services.set_settings(
            code,
            player.pk,
            data.get('category'),
            data.get('total_rounds'),
            data.get('duration', data.get('seconds')),
            data.get('pick_seconds', data.get('pick_duration')),
        )
        _broadcast_state(code)
        response = JsonResponse({'success': True})
        response['Cache-Control'] = 'no-store'
        return response
    except Exception as exc:
        if not isinstance(exc, ApiError):
            logger.exception('Turta set settings failed')
        return error_response(exc)


@csrf_exempt
@require_http_methods(['GET'])
def api_state(request, room_code):
    try:
        code = normalize_room_code(room_code)
        if not valid_room_code(code):
            raise ApiError('Geçersiz oda kodu.', 400, 'invalid_room_code')
        token = bearer_token(request.headers) or (
            request.headers.get('X-Player-Token') or ''
        ).strip()
        changed = services.expire_phase_if_needed(code)
        if changed:
            _broadcast_state(code)
        state = services.state_for(code, token)
        if state is None:
            if TurtaRoom.objects.filter(room_code=code).exists():
                raise ApiError(
                    'Oturum geçersiz; odaya yeniden katıl.',
                    401,
                    'invalid_session',
                )
            raise ApiError('Oda bulunamadı.', 404, 'room_not_found')
        response = JsonResponse({'success': True, 'state': state})
        response['Cache-Control'] = 'no-store'
        return response
    except Exception as exc:
        if not isinstance(exc, ApiError):
            logger.exception('Turta state failed')
        return error_response(exc)
