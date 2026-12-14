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

    Works for any number of players (keys of ``scores``, in order). When every
    player has an explicit ``score``, the combined completeness/penalty score
    decides first so selecting every option cannot win. Otherwise the
    priority is: more correct ingredients, then fewer wrong picks, then the
    earlier submission (``submitted_ms``; ``None`` counts as last). Each stage
    narrows the tied candidates; a still-tied group is a tie overall.
    """
    scores = scores or {}
    labels = list(scores.keys()) or ["A", "B"]

    entries = {}
    for label in labels:
        correct, wrong, submitted_ms = _submission(scores, label)
        entries[label] = {
            "correct": correct,
            "wrong": wrong,
            "time": submitted_ms,
            "score": _score_value(scores.get(label) or {}),
        }

    winner = "TIE"
    reason = (
        "İki oyuncu da aynı sonucu aldı."
        if len(labels) == 2
        else "Oyuncular aynı sonucu aldı."
    )
    candidates = list(labels)

    def narrow(cands, key, best):
        target = best(key(c) for c in cands)
        return [c for c in cands if key(c) == target]

    # Combined score first, but only when every player carries one.
    if all(entries[c]["score"] is not None for c in candidates):
        candidates = narrow(candidates, lambda c: entries[c]["score"], max)
        if len(candidates) == 1:
            winner = candidates[0]
            reason = f"{winner} daha yüksek puanla daha dengeli seçim yaptı."

    if winner == "TIE":
        candidates = narrow(candidates, lambda c: entries[c]["correct"], max)
        if len(candidates) == 1:
            winner = candidates[0]
            reason = f"{winner} daha fazla doğru malzeme bildi."

    if winner == "TIE":
        candidates = narrow(candidates, lambda c: entries[c]["wrong"], min)
        if len(candidates) == 1:
            winner = candidates[0]
            reason = f"{winner} aynı doğru sayısıyla daha az yanlış seçti."

    if winner == "TIE":
        def time_key(label):
            submitted_ms = entries[label]["time"]
            return submitted_ms if submitted_ms is not None else float("inf")

        candidates = narrow(candidates, time_key, min)
        if len(candidates) == 1:
            winner = candidates[0]
            reason = f"{winner} aynı sonucu daha hızlı gönderdi."

    return {
        "winner": winner,
        "reason": reason,
        "correct_counts": {label: entries[label]["correct"] for label in labels},
        "wrong_counts": {label: entries[label]["wrong"] for label in labels},
    }
