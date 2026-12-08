"""Server-side AI vocabulary generation with bounded retries + fallback.

The module keeps its historical ``codenames.deepseek`` name for backwards
compatibility, but it can talk to either the legacy DeepSeek endpoint or the
NVIDIA OpenAI-compatible endpoint depending on ``CODENAMES_AI_PROVIDER``.
"""

from __future__ import annotations

import json
import logging
import random
import time
import urllib.error
import urllib.request

from django.conf import settings

from .words import (
    WordValidationError,
    fallback_words,
    parse_model_json,
    validate_word_list,
)

logger = logging.getLogger(__name__)

_LANGUAGE_LABEL = {'tr': 'Turkish', 'en': 'English'}


class DeepSeekError(RuntimeError):
    pass


def _prompt(language: str) -> str:
    label = _LANGUAGE_LABEL.get(language, 'English')
    return (
        'You generate vocabulary for a Codenames-style word association game.\n\n'
        f'Generate exactly 25 distinct, recognizable, single-word entries in {label}.\n\n'
        f'Language: {label}\n\n'
        'Requirements:\n'
        '* Use common vocabulary suitable for a general audience.\n'
        '* Include a diverse mixture of objects, places, animals, professions, concepts, and everyday terms.\n'
        '* Avoid duplicates, near-duplicates, obscure terms, proper nouns, offensive terms, and overly technical vocabulary.\n'
        '* Prefer words that support multiple plausible associations.\n'
        '* Every entry must be one single word without spaces or punctuation (hyphens and apostrophes are allowed only inside a word).\n'
        '* Return only valid JSON in exactly this shape, with no extra fields and no markdown fences:\n'
        '{"words": ["word1", "word2"]}\n\n'
        'The words array must contain exactly 25 entries.'
    )


def _system_prompt() -> str:
    return (
        'You are a careful vocabulary generator. Always return valid JSON only, '
        'never prose. The JSON object must contain the single key "words".'
    )


def _post_json(
    url: str, payload: dict, timeout: float, api_key: str | None = None
) -> dict:
    if api_key is None:
        api_key = getattr(settings, 'DEEPSEEK_API_KEY', '') or ''
    data = json.dumps(payload).encode('utf-8')
    request = urllib.request.Request(
        url,
        data=data,
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'Authorization': f'Bearer {api_key}',
            'User-Agent': 'codenames-server/1.0',
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read(262145)
    if len(raw) > 262144:
        raise DeepSeekError('response_too_large')
    try:
        return json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise DeepSeekError('invalid_json_response') from exc


def _config_for(provider: str) -> dict:
    """Build the connection config for a concrete provider label."""
    if provider == 'nvidia':
        base_url = getattr(settings, 'NVIDIA_BASE_URL', '') or (
            'https://integrate.api.nvidia.com/v1'
        )
        model = getattr(settings, 'NVIDIA_MODEL', '') or (
            'nvidia/nemotron-3.5-super-vl-120b-a12b'
        )
        max_tokens = int(getattr(settings, 'NVIDIA_MAX_TOKENS', 2000) or 2000)
        # Vocabulary generation runs inside the start-room request, so keep the
        # per-attempt timeout short even when Master Chef opts into a longer
        # NVIDIA_TIMEOUT.
        timeout = min(20.0, float(getattr(settings, 'NVIDIA_TIMEOUT', 60) or 60))
        return {
            'source': 'nvidia',
            'api_key': (getattr(settings, 'NVIDIA_API_KEY', '') or '').strip(),
            'base_url': base_url.rstrip('/'),
            'model': model,
            'timeout': timeout,
            # Keep the request bounded: the word list only needs a few hundred
            # tokens, so there is no need to request thousands.
            'max_tokens': max(1200, min(max_tokens, 2000)),
        }

    base_url = getattr(settings, 'DEEPSEEK_BASE_URL', '') or (
        'https://api.deepseek.com'
    )
    return {
        'source': 'deepseek',
        'api_key': (getattr(settings, 'DEEPSEEK_API_KEY', '') or '').strip(),
        'base_url': base_url.rstrip('/'),
        'model': getattr(settings, 'DEEPSEEK_MODEL', '') or 'deepseek-flash',
        'timeout': float(getattr(settings, 'DEEPSEEK_TIMEOUT', 12) or 12),
        'max_tokens': 1200,
    }


def _provider_config() -> dict | None:
    """Resolve the active provider, or ``None`` when none is configured.

    ``nvidia`` and ``deepseek`` are honoured explicitly. ``auto`` (and any
    unknown value) prefers NVIDIA when its key exists, then DeepSeek.
    """
    provider = (
        getattr(settings, 'CODENAMES_AI_PROVIDER', 'auto') or 'auto'
    ).strip().lower()
    if provider not in ('nvidia', 'deepseek'):
        provider = 'auto'

    if provider == 'auto':
        if (getattr(settings, 'NVIDIA_API_KEY', '') or '').strip():
            provider = 'nvidia'
        elif (getattr(settings, 'DEEPSEEK_API_KEY', '') or '').strip():
            provider = 'deepseek'
        else:
            return None

    config = _config_for(provider)
    if not config['api_key']:
        return None
    return config


def _request_once(language: str, config: dict | None = None) -> list[str]:
    config = config or _provider_config()
    if not config:
        raise DeepSeekError('provider_not_configured')
    payload = {
        'model': config['model'],
        'messages': [
            {'role': 'system', 'content': _system_prompt()},
            {'role': 'user', 'content': _prompt(language)},
        ],
        'temperature': 1.0,
        'max_tokens': config['max_tokens'],
        'stream': False,
        'response_format': {'type': 'json_object'},
        # Vocabulary generation needs the JSON answer, not a long reasoning
        # trace. Newer models enable thinking by default; leaving it on can
        # consume the token budget and truncate the word list.
        'thinking': {'type': 'disabled'},
    }
    body = _post_json(
        f"{config['base_url']}/chat/completions",
        payload,
        config['timeout'],
        config['api_key'],
    )
    try:
        choice = body['choices'][0]
        message = choice['message']
        content = message.get('content')
        if not content:
            # Some NVIDIA Nemotron variants put the answer in
            # ``reasoning_content`` instead of ``content``.
            content = message.get('reasoning_content')
        finish_reason = choice.get('finish_reason')
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise DeepSeekError('missing_choices') from exc
    if finish_reason == 'length':
        raise DeepSeekError('response_truncated')
    if not content:
        raise DeepSeekError('missing_content')
    return validate_word_list(parse_model_json(content), language)


def generate_words(language: str) -> tuple[list[str], str]:
    """Return ``(words, source)``; never blocks a game indefinitely on outages.

    Validation failures are retried, transient networking errors use bounded
    exponential backoff with jitter, and authentication/configuration errors
    fall back immediately. The caller receives a safe curated list when the
    configured provider cannot produce a valid board.
    """
    config = _provider_config()
    if not config:
        logger.info(
            'No Codenames AI provider is configured '
            '(CODENAMES_AI_PROVIDER=%r); using fallback vocabulary',
            getattr(settings, 'CODENAMES_AI_PROVIDER', 'auto'),
        )
        return fallback_words(language), 'fallback'

    label = config['source']
    retries = max(0, int(getattr(settings, 'DEEPSEEK_MAX_RETRIES', 2)))
    attempts = retries + 1

    for attempt in range(attempts):
        try:
            words = _request_once(language, config)
            logger.info(
                '%s generated %s words (language=%s, attempt=%s)',
                label, len(words), language, attempt + 1,
            )
            return words, label
        except WordValidationError as exc:
            logger.warning(
                '%s vocabulary validation failed (language=%s, attempt=%s): %s',
                label, language, attempt + 1, exc,
            )
        except urllib.error.HTTPError as exc:
            status = exc.code
            logger.warning(
                '%s HTTP error (language=%s, attempt=%s, status=%s)',
                label, language, attempt + 1, status,
            )
            if status in (400, 401, 402, 403, 404, 422):
                break
        except (urllib.error.URLError, TimeoutError, DeepSeekError, OSError) as exc:
            logger.warning(
                '%s transient error (language=%s, attempt=%s): %s',
                label, language, attempt + 1, type(exc).__name__,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception(
                'Unexpected %s error (language=%s, attempt=%s): %s',
                label, language, attempt + 1, type(exc).__name__,
            )
            break

        if attempt < attempts - 1:
            time.sleep(min(4.0, 0.6 * (2 ** attempt)) + random.uniform(0.05, 0.35))

    logger.warning(
        'Falling back to curated vocabulary (language=%s, provider=%s)',
        language, label,
    )
    return fallback_words(language), 'fallback'
