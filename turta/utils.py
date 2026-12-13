"""Shared helpers for the Turta HTTP and WebSocket layers."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import unicodedata
from urllib.parse import urlparse

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse

logger = logging.getLogger(__name__)

ROOM_CODE_LENGTH = 6
_ROOM_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_ROOM_RE = re.compile(r'^[A-Z0-9]{6}$')
_WHITESPACE_RE = re.compile(r'\s+')


class ApiError(Exception):
    def __init__(self, message, status=400, code='invalid_request'):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def generate_room_code(length=ROOM_CODE_LENGTH):
    return ''.join(secrets.choice(_ROOM_ALPHABET) for _ in range(length))


def normalize_room_code(value):
    return str(value or '').upper().strip()


def valid_room_code(value):
    return bool(_ROOM_RE.fullmatch(normalize_room_code(value)))


def new_session_token():
    return secrets.token_urlsafe(32)


def hash_token(token):
    return hashlib.sha256((token or '').encode('utf-8')).hexdigest()


def clean_display_name(value):
    text = unicodedata.normalize('NFKC', str(value or ''))
    text = _CONTROL_RE.sub(' ', text)
    text = text.replace('<', '').replace('>', '')
    text = _WHITESPACE_RE.sub(' ', text).strip()
    if not text:
        raise ApiError('Görünen ad gerekli.', 400, 'name_required')
    return text[:30].strip()


def name_key(value):
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    text = _WHITESPACE_RE.sub(' ', text).strip()
    return text[:60]


def clean_answer_text(value, max_length=90):
    text = unicodedata.normalize('NFKC', str(value or ''))
    text = _CONTROL_RE.sub(' ', text)
    text = text.replace('<', '').replace('>', '')
    text = _WHITESPACE_RE.sub(' ', text).strip()
    text = text.strip(' "\'“”‘’')
    if not text:
        raise ApiError('Cevap boş olamaz.', 400, 'answer_required')
    if len(text) > max_length:
        text = text[:max_length].rstrip()
    return text


def parse_json_body(request, max_bytes=16384):
    if len(request.body or b'') > max_bytes:
        raise ApiError('İstek gövdesi çok büyük.', 413, 'payload_too_large')
    try:
        data = json.loads((request.body or b'{}').decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ApiError('Geçersiz JSON.', 400, 'invalid_json') from exc
    if not isinstance(data, dict):
        raise ApiError('Geçersiz istek.', 400, 'invalid_json')
    return data


def bearer_token(headers):
    raw = headers.get('Authorization') or headers.get('authorization') or ''
    if raw.lower().startswith('bearer '):
        return raw[7:].strip()
    return ''


def client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '') or 'unknown'


def allow_rate(key, limit, window):
    """Cache-backed fixed-window limiter; cache outages never stop play."""
    cache_key = 'turta:rl:%s' % key
    try:
        if cache.add(cache_key, 1, timeout=window):
            return True
        try:
            value = cache.incr(cache_key)
        except ValueError:
            cache.set(cache_key, 1, timeout=window)
            return True
        return value <= limit
    except Exception as exc:  # pragma: no cover - cache outage
        logger.warning('Turta rate limiter unavailable: %s', type(exc).__name__)
        return True


def _origin_host(value):
    return (urlparse(value).hostname or '').lower()


def origin_is_allowed(origin, request_host=None):
    if not origin:
        return True
    host = _origin_host(origin)
    if not host:
        return False
    if request_host:
        request_hostname = _origin_host('//%s' % request_host)
        if request_hostname and host == request_hostname:
            return True
    allowed_origins = {
        o.rstrip('/') for o in getattr(settings, 'CSRF_TRUSTED_ORIGINS', [])
    }
    if origin.rstrip('/') in allowed_origins:
        return True
    allowed_hosts = [h.lower() for h in getattr(settings, 'ALLOWED_HOSTS', [])]
    if '*' in allowed_hosts:
        return True
    for entry in allowed_hosts:
        if entry.startswith('.'):
            if host == entry[1:] or host.endswith(entry):
                return True
        elif host == entry:
            return True
    if getattr(settings, 'DEBUG', False) and host in ('localhost', '127.0.0.1', '::1'):
        return True
    return False


def error_response(error):
    if isinstance(error, ApiError):
        return JsonResponse(
            {'success': False, 'error': error.message, 'code': error.code},
            status=error.status,
        )
    logger.exception('Unhandled Turta API error')
    return JsonResponse(
        {'success': False, 'error': 'Beklenmeyen bir hata oluştu.', 'code': 'server_error'},
        status=500,
    )
