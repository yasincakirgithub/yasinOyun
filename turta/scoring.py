"""Turkish-aware answer comparison for Turta."""

from __future__ import annotations

import re
import unicodedata

_TURKISH_TRANSLATION = str.maketrans(
    {
        'ç': 'c', 'Ç': 'c',
        'ğ': 'g', 'Ğ': 'g',
        'ı': 'i', 'I': 'i', 'İ': 'i',
        'ö': 'o', 'Ö': 'o',
        'ş': 's', 'Ş': 's',
        'ü': 'u', 'Ü': 'u',
    }
)

_PUNCTUATION = re.compile(r'[^a-z0-9]+')


def normalize_answer(value):
    """Return a comparison key: ``Ankara``, ``ANKARA`` and ``ankara`` match."""
    if not isinstance(value, str):
        return ''
    text = unicodedata.normalize('NFKD', value)
    text = text.casefold()
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    text = text.translate(_TURKISH_TRANSLATION)
    text = _PUNCTUATION.sub(' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def answers_match(first, second):
    key = normalize_answer(first)
    return bool(key) and key == normalize_answer(second)
