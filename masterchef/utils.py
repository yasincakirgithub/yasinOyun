"""Small shared helpers for the Master Chef HTTP and WebSocket layers."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import unicodedata
from urllib.parse import quote, urlparse

from django.conf import settings
from django.core.cache import cache
from django.http import JsonResponse

logger = logging.getLogger(__name__)

ROOM_CODE_LENGTH = 6
_ROOM_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_ROOM_RE = re.compile(r'^[A-Z0-9]{6}$')


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = 'invalid_request'):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


def generate_room_code(length: int = ROOM_CODE_LENGTH) -> str:
    return ''.join(secrets.choice(_ROOM_ALPHABET) for _ in range(length))


def normalize_room_code(value) -> str:
    return str(value or '').upper().strip()


def valid_room_code(value) -> bool:
    return bool(_ROOM_RE.fullmatch(normalize_room_code(value)))


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256((token or '').encode('utf-8')).hexdigest()


def clean_display_name(value) -> str:
    text = unicodedata.normalize('NFKC', str(value or ''))
    text = _CONTROL_RE.sub(' ', text)
    text = text.replace('<', '').replace('>', '')
    text = re.sub(r'\s+', ' ', text).strip()
    if not text:
        raise ApiError('Görünen ad gerekli.', 400, 'name_required')
    return text[:30].strip()


def name_key(value: str) -> str:
    text = unicodedata.normalize('NFKC', str(value or '')).casefold()
    text = re.sub(r'\s+', ' ', text).strip()
    return text[:60]


def parse_json_body(request, max_bytes: int = 16384) -> dict:
    if len(request.body or b'') > max_bytes:
        raise ApiError('İstek gövdesi çok büyük.', 413, 'payload_too_large')
    try:
        data = json.loads((request.body or b'{}').decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ApiError('Geçersiz JSON.', 400, 'invalid_json') from exc
    if not isinstance(data, dict):
        raise ApiError('Geçersiz istek.', 400, 'invalid_json')
    return data


def bearer_token(headers) -> str:
    raw = headers.get('Authorization') or headers.get('authorization') or ''
    if raw.lower().startswith('bearer '):
        return raw[7:].strip()
    return ''


def client_ip(request) -> str:
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if forwarded:
        return forwarded.split(',')[0].strip()
    return request.META.get('REMOTE_ADDR', '') or 'unknown'


def allow_rate(key: str, limit: int, window: int) -> bool:
    """Cache-backed fixed-window limiter; cache outages never stop play."""
    cache_key = f'masterchef:rl:{key}'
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
        logger.warning('Master Chef rate limiter unavailable: %s', type(exc).__name__)
        return True


def _origin_host(value: str) -> str:
    return (urlparse(value).hostname or '').lower()


def origin_is_allowed(origin: str | None, request_host: str | None = None) -> bool:
    if not origin:
        return True
    host = _origin_host(origin)
    if not host:
        return False
    if request_host:
        request_hostname = _origin_host(f'//{request_host}')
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


def error_response(error: Exception) -> JsonResponse:
    if isinstance(error, ApiError):
        return JsonResponse(
            {'success': False, 'error': error.message, 'code': error.code},
            status=error.status,
        )
    logger.exception('Unhandled Master Chef API error')
    return JsonResponse(
        {'success': False, 'error': 'Beklenmeyen bir hata oluştu.', 'code': 'server_error'},
        status=500,
    )


def build_image_url(prompt: str, seed: str) -> str:
    """Return a client-side illustration URL, or '' when disabled."""
    template = getattr(settings, 'MASTERCHEF_IMAGE_URL_TEMPLATE', '') or ''
    prompt = (prompt or '').strip()
    if not template or not prompt:
        return ''
    try:
        return template.format(prompt=quote(prompt, safe=''), seed=quote(seed, safe=''))
    except (KeyError, ValueError):
        return ''
