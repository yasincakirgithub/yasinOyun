"""Deterministic scoring helpers for the Masterchef ingredient game.

The functions here are pure (no Django, no I/O) so the rules can be tested and
reused on their own. Ingredient comparison is Turkish-aware: ``Patlıcan`` and
``patlican`` are the same ingredient.
"""

from __future__ import annotations

import re
import unicodedata

_TURKISH_TRANSLATION = str.maketrans(
    {
        "ç": "c",
        "Ç": "c",
        "ğ": "g",
        "Ğ": "g",
        "ı": "i",
        "I": "i",
        "İ": "i",
        "ö": "o",
        "Ö": "o",
        "ş": "s",
        "Ş": "s",
        "ü": "u",
        "Ü": "u",
    }
)

_NAME_PUNCTUATION = re.compile(r"[^a-z0-9]+")


def normalize_name(value: str) -> str:
    """Return a comparison key for an ingredient name.

    Handles Turkish letters (``ı``/``i``/``İ``, ``ç``, ``ğ``, ``ö``, ``ş``,
    ``ü``), removes accents and punctuation, collapses whitespace and strips.
    Non-string / empty input yields ``""``.
    """
    if not isinstance(value, str):
        return ""
    text = unicodedata.normalize("NFKD", value)
    text = text.casefold()
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.translate(_TURKISH_TRANSLATION)
    text = _NAME_PUNCTUATION.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _ingredient_name(ingredient) -> str:
    if isinstance(ingredient, dict):
        name = ingredient.get("name")
    else:
        name = ingredient
    return name.strip() if isinstance(name, str) else ""


def _ingredient_keys(ingredient) -> set[str]:
    keys: set[str] = set()
    name_key = normalize_name(_ingredient_name(ingredient))
    if name_key:
        keys.add(name_key)
    aliases = ingredient.get("aliases") if isinstance(ingredient, dict) else None
    if isinstance(aliases, (list, tuple)):
        for alias in aliases:
            alias_key = normalize_name(alias)
            if alias_key:
                keys.add(alias_key)
    return keys


def score_selection(true_ingredients: list[dict], selected_names: list[str]) -> dict:
    """Compare a player's picks with the dish's real ingredients.

    ``correct``/``missed`` contain the canonical true-ingredient names, while
    ``wrong`` contains the selected names that did not match anything (or that
    repeated an already matched ingredient). A true ingredient can only be
    matched once. ``score`` is ``round(100 * correct / total) - 5 * wrong``,
    clamped to 0..100; an empty truth list scores 0.
    """
    truth = list(true_ingredients or [])
    names = [_ingredient_name(item) for item in truth]
    lookup: dict[str, int] = {}
    for index, item in enumerate(truth):
        for key in _ingredient_keys(item):
            lookup.setdefault(key, index)

    selected = list(selected_names or [])
    matched: set[int] = set()
    wrong: list[str] = []
    for raw in selected:
        key = normalize_name(raw)
        index = lookup.get(key) if key else None
        if index is not None and index not in matched:
            matched.add(index)
        else:
            wrong.append(raw if isinstance(raw, str) else str(raw or ""))

    correct = [names[i] for i in range(len(names)) if i in matched and names[i]]
    missed = [names[i] for i in range(len(names)) if i not in matched and names[i]]
    correct_count = len(correct)
    wrong_count = len(wrong)

    if not truth:
        score = 0
    else:
        score = round(100 * correct_count / len(truth)) - 5 * wrong_count
        score = max(0, min(100, score))

    return {
        "correct": correct,
        "wrong": wrong,
        "missed": missed,
        "correct_count": correct_count,
        "wrong_count": wrong_count,
        "missed_count": len(missed),
        "score": score,
    }


def _submission(scores: dict, key: str) -> tuple[int, int, int | None]:
    data = (scores or {}).get(key) or {}
    try:
        correct = int(data.get("correct_count") or 0)
    except (TypeError, ValueError):
        correct = 0
    try:
        wrong = int(data.get("wrong_count") or 0)
    except (TypeError, ValueError):
        wrong = 0
    submitted = data.get("submitted_ms")
    if submitted is None:
        return correct, wrong, None
    try:
        return correct, wrong, int(submitted)
    except (TypeError, ValueError):
        return correct, wrong, None


def _faster(first: int | None, second: int | None) -> str | None:
    """Return the key that submitted first, or ``None`` if it cannot tell."""
    if first is None and second is None:
        return None
    if first is None:
        return "B"
    if second is None:
        return "A"
    if first == second:
        return None
    return "A" if first < second else "B"


def _score_value(data: dict) -> int | None:
    """Optional 0..100 score; when both players have one it decides first."""
    if "score" not in data or data.get("score") is None:
        return None
    try:
        return max(0, min(100, int(data["score"])))
    except (TypeError, ValueError):
        return None


def decide(scores: dict) -> dict:
    """Pick the round winner from the deterministic score counters.

    With an explicit ``score`` on both sides, the combined completeness/penalty
    score decides first so selecting every option cannot win. Otherwise the
    priority is: more correct ingredients, then fewer wrong picks, then the
    earlier submission (``submitted_ms``; ``None`` counts as last). Otherwise
    the round is a tie.
    """
    data_a = (scores or {}).get("A") or {}
    data_b = (scores or {}).get("B") or {}
    score_a = _score_value(data_a)
    score_b = _score_value(data_b)

    correct_a, wrong_a, time_a = _submission(scores, "A")
    correct_b, wrong_b, time_b = _submission(scores, "B")

    winner = "TIE"
    reason = "İki oyuncu da aynı sonucu aldı."

    if score_a is not None and score_b is not None and score_a != score_b:
        winner = "A" if score_a > score_b else "B"
        reason = f"{winner} daha yüksek puanla daha dengeli seçim yaptı."
    elif correct_a != correct_b:
        winner = "A" if correct_a > correct_b else "B"
        reason = f"{winner} daha fazla doğru malzeme bildi."
    elif wrong_a != wrong_b:
        winner = "A" if wrong_a < wrong_b else "B"
        reason = f"{winner} aynı doğru sayısıyla daha az yanlış seçti."
    else:
        faster = _faster(time_a, time_b)
        if faster is not None:
            winner = faster
            reason = f"{winner} aynı sonucu daha hızlı gönderdi."

    return {
        "winner": winner,
        "reason": reason,
        "correct_counts": {"A": correct_a, "B": correct_b},
        "wrong_counts": {"A": wrong_a, "B": wrong_b},
    }
