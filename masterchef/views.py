"""HTTP entry points for Master Chef (room creation, joining and state)."""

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
    CUISINE_CHOICES,
    DECOY_COUNT,
    DURATION_CHOICES,
    MAX_PLAYERS,
    MIN_PLAYERS,
    TOTAL_ROUND_CHOICES,
    TRUE_COUNT,
    ChefRoom,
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


def home(request):
    invite_code = normalize_room_code(
        request.GET.get('oda') or request.GET.get('room') or ''
    )
    return render(request, 'masterchef/home.html', {
        'duration_choices': list(DURATION_CHOICES),
        'default_duration': services.default_duration(),
        'total_round_choices': list(TOTAL_ROUND_CHOICES),
        'default_total_rounds': services.default_total_rounds(),
        'cuisine_choices': [
            {'id': key, 'label': label} for key, label in CUISINE_CHOICES
        ],
        'default_cuisine': services.default_cuisine(),
        'min_players': MIN_PLAYERS,
        'max_players': MAX_PLAYERS,
        'true_count': TRUE_COUNT,
        'decoy_count': DECOY_COUNT,
        'invite_code': invite_code if valid_room_code(invite_code) else '',
    })


def game_room(request, room_code):
    code = normalize_room_code(room_code)
    room = ChefRoom.objects.filter(room_code=code).first() if valid_room_code(code) else None
    return render(request, 'masterchef/game_room.html', {
        'room_code': code,
        'room_exists': bool(room),
        'min_players': MIN_PLAYERS,
        'max_players': MAX_PLAYERS,
        'duration_choices': list(DURATION_CHOICES),
        'default_duration': services.default_duration(),
        'total_round_choices': list(TOTAL_ROUND_CHOICES),
        'default_total_rounds': services.default_total_rounds(),
        'cuisine_choices': [
            {'id': key, 'label': label} for key, label in CUISINE_CHOICES
        ],
        'default_cuisine': services.default_cuisine(),
    })


def _broadcast_state(room_code: str):
    layer = get_channel_layer()
    if not layer:
        return
    try:
        async_to_sync(layer.group_send)(
            f'masterchef_room_{room_code}',
            {'type': 'state_changed'},
        )
    except Exception as exc:  # pragma: no cover - Redis optional in dev
        logger.warning(
            'Could not broadcast Master Chef room %s: %s',
            room_code,
            type(exc).__name__,
        )


@csrf_exempt
@require_http_methods(['POST'])
def api_create_room(request):
    try:
        if not allow_rate(f'create:{client_ip(request)}', 10, 60):
            raise ApiError('Çok fazla oda oluşturma isteği. Biraz bekle.', 429, 'rate_limited')
        data = parse_json_body(request)
        room, player, token = services.create_room(
            data.get('name'), data.get('duration')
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
            logger.exception('Master Chef create room failed')
        return error_response(exc)


@csrf_exempt
@require_http_methods(['POST'])
def api_join_room(request):
    try:
        if not allow_rate(f'join:{client_ip(request)}', 30, 60):
            raise ApiError('Çok fazla katılma isteği. Biraz bekle.', 429, 'rate_limited')
        data = parse_json_body(request)
        room_code = normalize_room_code(data.get('room_code'))
        if not valid_room_code(room_code):
            raise ApiError('Oda kodu 6 karakter olmalı.', 400, 'invalid_room_code')
        if not allow_rate(f'join-room:{room_code}:{client_ip(request)}', 12, 60):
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
            logger.exception('Master Chef join room failed')
        return error_response(exc)


@csrf_exempt
@require_http_methods(['POST'])
def api_set_settings(request, room_code):
    try:
        if not allow_rate(f'settings:{client_ip(request)}', 30, 60):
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
        room = services.set_settings(
            code,
            player.pk,
            data.get('duration', data.get('seconds')),
            data.get('total_rounds'),
            data.get('cuisine'),
        )
        _broadcast_state(room.room_code)
        response = JsonResponse({'success': True})
        response['Cache-Control'] = 'no-store'
        return response
    except Exception as exc:
        if not isinstance(exc, ApiError):
            logger.exception('Master Chef set settings failed')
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
        finished = services.expire_round_if_needed(code)
        finished = services.recover_stale_judging(code) or finished
        if finished:
            _broadcast_state(code)
        state = services.state_for(code, token)
        if state is None:
            if ChefRoom.objects.filter(room_code=code).exists():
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
            logger.exception('Master Chef state failed')
        return error_response(exc)
