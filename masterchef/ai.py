"""Server-side dish generation and judging for the Masterchef game.

Talks to an OpenAI-compatible NVIDIA endpoint. The API key is read from Django
settings, sent only in the ``Authorization`` header, and never logged. Public
helpers degrade gracefully: generation falls back to a curated dish and judging
returns ``None`` so the caller can use deterministic scoring.
"""

from __future__ import annotations

import copy
import json
import logging
import random
import re

import requests
from django.conf import settings
from django.core.cache import cache

from .scoring import normalize_name

logger = logging.getLogger(__name__)

TRUE_COUNT = 6
DECOY_COUNT = 6
_DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
_DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
_MAX_RESPONSE_BYTES = 1_048_576
_MAX_NAME_LENGTH = 60
_MAX_RETRIES = 2


class AIError(RuntimeError):
    """Raised when the upstream model cannot produce a usable answer."""


def _api_key() -> str:
    return (getattr(settings, "NVIDIA_API_KEY", "") or "").strip()


def _base_url() -> str:
    return (getattr(settings, "NVIDIA_BASE_URL", "") or _DEFAULT_BASE_URL).rstrip("/")


def _model() -> str:
    return getattr(settings, "NVIDIA_MODEL", "") or _DEFAULT_MODEL


def _timeout() -> float:
    try:
        return float(getattr(settings, "NVIDIA_TIMEOUT", 45) or 45)
    except (TypeError, ValueError):
        return 45.0


def _max_tokens() -> int:
    try:
        return int(getattr(settings, "NVIDIA_MAX_TOKENS", 2048) or 2048)
    except (TypeError, ValueError):
        return 2048


def _content(body: dict) -> str:
    try:
        message = body["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AIError("missing_choices") from exc

    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, list):  # some providers return content parts
        content = "".join(
            part.get("text", "") if isinstance(part, dict) else str(part)
            for part in content
        )
    if isinstance(content, str) and content.strip():
        return content

    # Nemotron "thinking" variants can put the whole answer in
    # ``reasoning_content`` while ``content`` stays null. The JSON extractor
    # downstream is tolerant, so fall back to the reasoning trace instead of
    # dropping a perfectly usable answer.
    reasoning = message.get("reasoning_content") if isinstance(message, dict) else None
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning
    raise AIError("empty_content")


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise AIError("response_not_json")
    return text[start : end + 1]


def _chat_json(
    messages: list[dict], model: str, temperature: float, max_tokens: int
) -> dict:
    """POST a chat completion and return the parsed JSON object.

    A provider that rejects ``response_format`` / ``chat_template_kwargs`` with
    400/422 gets one retry using a minimal payload.
    """
    key = _api_key()
    if not key:
        raise AIError("api_key_missing")
    url = f"{_base_url()}/chat/completions"
    headers = {
        "Authorization": f"Bearer {key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    common = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "top_p": 0.95,
        "max_tokens": max_tokens,
        "stream": False,
    }

    def send(payload):
        try:
            return requests.post(url, headers=headers, json=payload, timeout=_timeout())
        except requests.RequestException as exc:
            raise AIError("request_failed") from exc

    response = send(
        {
            **common,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
        }
    )
    if response.status_code in (400, 422):
        logger.info(
            "NVIDIA rejected optional parameters (status=%s); retrying minimal payload",
            response.status_code,
        )
        response = send(common)
    if response.status_code >= 400:
        logger.warning("NVIDIA HTTP error (status=%s)", response.status_code)
        raise AIError(f"http_{response.status_code}")
    if len(response.content or b"") > _MAX_RESPONSE_BYTES:
        raise AIError("response_too_large")

    try:
        body = response.json()
    except ValueError as exc:
        raise AIError("invalid_json_response") from exc
    try:
        parsed = json.loads(_strip_fences(_content(body)))
    except (TypeError, ValueError) as exc:
        raise AIError("model_returned_invalid_json") from exc
    if not isinstance(parsed, dict):
        raise AIError("model_returned_non_object")
    return parsed


_SYSTEM_PROMPT = (
    "You are a careful menu designer for a Turkish cooking game. Always reply "
    "with a single valid JSON object only, never prose and never markdown fences."
)

_USER_PROMPT = f"""\
Invent ONE realistic, recognizable Turkish or Turkish home-cooking dish.

Return exactly this JSON shape:
{{"dish": "...", "description": "...", "cuisine": "...", "image_prompt": "...",
  "true_ingredients": [{{"name": "...", "aliases": ["..."]}}],
  "decoy_ingredients": ["..."]}}

Rules:
- "dish": Turkish dish name in title case.
- "description": 1-2 short sentences in Turkish describing the dish.
- "cuisine": short Turkish cuisine label, e.g. "Türk Mutfağı".
- "image_prompt": English photorealistic food photography, no text or watermark; name the dish.
- "true_ingredients": exactly {TRUE_COUNT} ingredients genuinely used in the dish. Turkish names in title case; each has "name" plus an optional "aliases" array of Turkish/English synonyms.
- "decoy_ingredients": exactly {DECOY_COUNT} plausible Turkish ingredients NOT in the dish. They must look tempting or easily confusable but must not be synonyms of any true ingredient.
- Keep every name short (max {_MAX_NAME_LENGTH} chars), unique, and avoid duplicates.
- Output only the JSON object.
"""


def _clean_text(value, field: str, max_length: int) -> str:
    if not isinstance(value, str):
        raise AIError(f"{field}_not_string")
    text = " ".join(value.split())
    if not text:
        raise AIError(f"{field}_empty")
    if len(text) > max_length:
        raise AIError(f"{field}_too_long")
    return text


def _parse_ingredient(item) -> dict:
    if isinstance(item, str):
        name, aliases = item, []
    elif isinstance(item, dict):
        name, aliases = item.get("name"), item.get("aliases") or []
    else:
        raise AIError("ingredient_not_object")
    name = _clean_text(name, "ingredient_name", _MAX_NAME_LENGTH)
    if not isinstance(aliases, (list, tuple)):
        raise AIError("aliases_not_list")
    # Drop aliases that differ from the name only by case/diacritics; they are
    # redundant, not a validation failure.
    seen = {normalize_name(name)}
    cleaned = []
    for alias in aliases:
        alias = _clean_text(alias, "alias", _MAX_NAME_LENGTH)
        key = normalize_name(alias)
        if key and key not in seen:
            seen.add(key)
            cleaned.append(alias)
    return {"name": name, "aliases": cleaned}


def _validate_round(payload: dict) -> dict:
    """Strictly validate a model round, raising :class:`AIError` on any issue."""
    fields = {
        "dish": _clean_text(payload.get("dish"), "dish", _MAX_NAME_LENGTH),
        "description": _clean_text(payload.get("description"), "description", 400),
        "cuisine": _clean_text(payload.get("cuisine"), "cuisine", 40),
        "image_prompt": _clean_text(payload.get("image_prompt"), "image_prompt", 600),
    }
    raw_true = payload.get("true_ingredients")
    raw_decoys = payload.get("decoy_ingredients")
    if not isinstance(raw_true, list) or len(raw_true) != TRUE_COUNT:
        raise AIError(f"expected_{TRUE_COUNT}_true_ingredients")
    if not isinstance(raw_decoys, list) or len(raw_decoys) != DECOY_COUNT:
        raise AIError(f"expected_{DECOY_COUNT}_decoy_ingredients")

    true_ingredients = [_parse_ingredient(item) for item in raw_true]
    seen = set()
    for ingredient in true_ingredients:
        for value in [ingredient["name"], *ingredient["aliases"]]:
            key = normalize_name(value)
            if not key:
                raise AIError("empty_ingredient_key")
            if key in seen:
                raise AIError("duplicate_ingredient")
            seen.add(key)

    decoys, decoy_keys = [], set()
    for item in raw_decoys:
        name = _clean_text(item, "decoy", _MAX_NAME_LENGTH)
        key = normalize_name(name)
        if not key:
            raise AIError("empty_decoy_key")
        if key in seen or key in decoy_keys:
            raise AIError("decoy_collides_with_truth_or_duplicate")
        decoy_keys.add(key)
        decoys.append(name)

    return {
        **fields,
        "true_ingredients": true_ingredients,
        "decoy_ingredients": decoys,
    }


def _fallback_dish(dish, description, image_prompt, truth, decoys) -> dict:
    ingredients = []
    for spec in truth.split(","):
        parts = [part.strip() for part in spec.split("|") if part.strip()]
        ingredients.append({"name": parts[0], "aliases": parts[1:]})
    return {
        "dish": dish,
        "description": description,
        "cuisine": "Türk Mutfağı",
        "image_prompt": image_prompt,
        "true_ingredients": ingredients,
        "decoy_ingredients": [name.strip() for name in decoys.split(",")],
    }


_FALLBACK_DISHES = [
    _fallback_dish(
        "Karnıyarık",
        "Fırında yumuşacık patlıcanların içine baharatlı kıyma harcı doldurulur. "
        "Üzerine domates ve biberle sıcak servis edilir.",
        "Photorealistic close-up of Turkish karniyarik, baked stuffed eggplants "
        "with minced meat, tomato and green pepper, rustic plate, no text, no watermark.",
        "Patlıcan|patlican|aubergine,Kıyma|kiyma|minced meat,Soğan|sogan|onion,"
        "Domates|tomato,Biber|sivri biber,Sarımsak|sarimsak|garlic",
        "Kabak,Havuç,Pirinç,Kaşar Peyniri,Bezelye,Nohut",
    ),
    _fallback_dish(
        "Menemen",
        "Domates, biber ve yumurtanın tavada buluştuğu klasik bir kahvaltılık. "
        "Sıcak ekmekle birlikte yenir.",
        "Photorealistic overhead shot of Turkish menemen, scrambled eggs with "
        "tomatoes and peppers in a cast iron pan, fresh bread, no text, no watermark.",
        "Yumurta|egg,Domates|tomato,Biber|sivri biber,Soğan|sogan|onion,"
        "Tereyağı|tereyagi|butter,Pul Biber|chili flakes",
        "Sucuk,Kaşar Peyniri,Mantar,Patates,Bezelye,Ispanak",
    ),
    _fallback_dish(
        "Mercimek Çorbası",
        "Kırmızı mercimek, sebze ve tereyağıyla pişen ipeksi kıvamda bir çorba. "
        "Üzerine limon sıkılarak servis edilir.",
        "Photorealistic bowl of creamy Turkish red lentil soup garnished with a "
        "lemon wedge and parsley, rustic table, soft light, no text, no watermark.",
        "Kırmızı Mercimek|red lentil,Soğan|sogan|onion,Havuç|carrot,Patates|potato,"
        "Tereyağı|tereyagi|butter,Un|flour",
        "Nohut,Pirinç,Domates,Kereviz,Yoğurt,Limon",
    ),
    _fallback_dish(
        "Mantı",
        "Küçük hamur parçalarının içine kıymalı harç konur ve suda haşlanır. "
        "Sarımsaklı yoğurt ve tereyağlı pul biberle servis edilir.",
        "Photorealistic close-up of Turkish manti dumplings covered with garlic "
        "yogurt and chili butter, ceramic bowl, no text, no watermark.",
        "Un|flour,Kıyma|kiyma|minced meat,Soğan|sogan|onion,Yoğurt|yogurt,"
        "Tereyağı|tereyagi|butter,Pul Biber|chili flakes",
        "Patates,Pirinç,Kaşar Peyniri,Domates,Bezelye,Havuç",
    ),
    _fallback_dish(
        "Kuru Fasulye",
        "Kuru fasulye, soğan ve domates salçasıyla uzun süre pişirilir. "
        "Yanında pirinç pilavı ve turşuyla sevilir.",
        "Photorealistic bowl of Turkish kuru fasulye, white beans in rich tomato "
        "sauce garnished with parsley, rustic setting, no text, no watermark.",
        "Kuru Fasulye|white beans,Domates Salçası|domates salcasi|tomato paste,"
        "Soğan|sogan|onion,Tereyağı|tereyagi|butter,Pul Biber|chili flakes,"
        "Sarımsak|sarimsak|garlic",
        "Nohut,Pirinç,Patlıcan,Havuç,Bezelye,Kaşar Peyniri",
    ),
    _fallback_dish(
        "Sütlaç",
        "Pirinç, süt ve şekerle pişen, fırında hafifçe kızartılan geleneksel bir "
        "sütlü tatlı. Üzerine tarçın serpilir.",
        "Photorealistic Turkish sutlac rice pudding in small clay bowls with a "
        "golden baked top dusted with cinnamon, no text, no watermark.",
        "Pirinç|rice,Süt|milk,Şeker|sugar,Su|water,Vanilya|vanilla,Tarçın|cinnamon",
        "Un,Yumurta,Kakao,Limon,Bal,Ceviz",
    ),
]


_FALLBACK_CACHE_KEY = "masterchef:last_fallback_dish"
_LAST_DISH_CACHE_KEY = "masterchef:last_dish"


def _cache_get(key):
    try:
        return cache.get(key)
    except Exception:  # pragma: no cover - cache backend outage
        return None


def _cache_set(key, value, timeout=60 * 60 * 24):
    try:
        cache.set(key, value, timeout)
    except Exception:  # pragma: no cover - cache backend outage
        pass


def fallback_round() -> dict:
    """Return a curated, valid round when the model is unavailable.

    The previous fallback dish is skipped when possible so repeated outages do
    not keep serving the same plate (e.g. always lentil soup).
    """
    last = _cache_get(_FALLBACK_CACHE_KEY)
    candidates = [dish for dish in _FALLBACK_DISHES if dish["dish"] != last]
    chosen = random.choice(candidates or _FALLBACK_DISHES)
    _cache_set(_FALLBACK_CACHE_KEY, chosen["dish"])
    return copy.deepcopy(chosen)


def generate_round() -> dict:
    """Generate one validated dish round, falling back to a curated dish."""
    if not _api_key():
        logger.info("NVIDIA_API_KEY is not configured; using fallback dish")
        return fallback_round()

    last_dish = _cache_get(_LAST_DISH_CACHE_KEY)
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _USER_PROMPT},
    ]
    for attempt in range(_MAX_RETRIES + 1):
        try:
            payload = _chat_json(messages, _model(), 0.9, _max_tokens())
            round_data = _validate_round(payload)
            # The model occasionally latches onto one popular dish. Ask once
            # more when the same plate would be served twice in a row.
            repeated = (
                last_dish
                and normalize_name(round_data["dish"]) == normalize_name(last_dish)
            )
            if repeated and attempt < _MAX_RETRIES:
                logger.info(
                    "Model repeated the previous dish (%s); asking for another",
                    round_data["dish"],
                )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f'"{round_data["dish"]}" was served in the previous '
                            "round. Invent a clearly different Turkish dish and "
                            "return ONLY the JSON object."
                        ),
                    }
                )
                continue
            logger.info(
                "Generated Masterchef round (attempt=%s, dish=%s)",
                attempt + 1,
                round_data["dish"],
            )
            _cache_set(_LAST_DISH_CACHE_KEY, round_data["dish"])
            return round_data
        except AIError as exc:
            code = str(exc)
            logger.warning(
                "Masterchef round generation failed (attempt=%s): %s", attempt + 1, code
            )
            if code.startswith("http_4") or code in (
                "api_key_missing",
                "response_too_large",
            ):
                break
            if attempt < _MAX_RETRIES:
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            f"That answer was rejected ({code}). Return ONLY the "
                            "corrected JSON object with exactly 6 true ingredients "
                            "and exactly 6 decoy ingredients."
                        ),
                    }
                )
    logger.warning("Falling back to curated Masterchef dish")
    return fallback_round()


_JUDGE_SYSTEM_PROMPT = (
    "You are an impartial culinary judge. You are given the real ingredients of "
    "a dish and each player's ingredient picks. Judge how completely each player "
    "found the actual ingredients; picking an ingredient that is not in the dish "
    "is a mistake. Treat both players equally and do not favour whichever one is "
    "listed first. Refer to players by their names in the reason. Reply with "
    "valid JSON only, never prose or markdown."
)


def _judge_payload(dish: str, true_ingredients: list[dict], submissions: dict) -> str:
    truth = []
    for item in true_ingredients or []:
        name = item.get("name") if isinstance(item, dict) else item
        if isinstance(name, str) and name.strip():
            truth.append(name.strip()[:60])
    lines = [f"Dish: {str(dish or '')[:60]}", "Actual ingredients: " + ", ".join(truth), ""]
    for key in ("A", "B"):
        submission = (submissions or {}).get(key) or {}
        picks = [
            str(pick)[:60]
            for pick in (submission.get("selected") or [])
            if isinstance(pick, str) and pick.strip()
        ]
        name = str(submission.get("name") or key)[:40]
        lines.append(f"Player {key} ({name}) selected: " + (", ".join(picks) or "(none)"))
    lines.append(
        "\nChoose the winner. Return strictly:\n"
        '{"winner": "A"|"B"|"TIE", '
        '"reason": "<1-2 Turkish sentences using the player names>"}'
    )
    return "\n".join(lines)


def judge_round(
    dish: str, true_ingredients: list[dict], submissions: dict
) -> dict | None:
    """Ask the model to referee a round; ``None`` means use deterministic scoring."""
    if not _api_key():
        logger.info("NVIDIA_API_KEY is not configured; skipping AI judging")
        return None
    model = getattr(settings, "MASTERCHEF_JUDGE_MODEL", "") or _model()
    # Position bias guard: half of the calls see the players swapped, and the
    # verdict is mapped back afterwards.
    submissions = submissions or {}
    swapped = random.random() < 0.5
    if swapped:
        view = {"A": submissions.get("B") or {}, "B": submissions.get("A") or {}}
    else:
        view = submissions
    messages = [
        {"role": "system", "content": _JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": _judge_payload(dish, true_ingredients, view)},
    ]
    try:
        payload = _chat_json(messages, model, 0.2, 500)
        winner = str(payload.get("winner") or "").strip().upper()
        if winner not in ("A", "B", "TIE"):
            raise AIError("invalid_winner")
        reason = payload.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise AIError("invalid_reason")
        if swapped:
            winner = {"A": "B", "B": "A", "TIE": "TIE"}[winner]
        return {
            "winner": winner,
            "reason": " ".join(reason.split())[:300],
        }
    except (AIError, TypeError, ValueError) as exc:
        logger.warning("Masterchef AI judging failed: %s", type(exc).__name__)
        return None
    except Exception as exc:  # pragma: no cover - defensive
        logger.exception("Unexpected Masterchef judging error: %s", type(exc).__name__)
        return None
