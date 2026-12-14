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

from .models import CUISINE_CHOICES, DEFAULT_CUISINE, TOTAL_ROUND_CHOICES
from .scoring import normalize_name

logger = logging.getLogger(__name__)

TRUE_COUNT = 6
DECOY_COUNT = 6
_DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
_DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl-120b-a12b"
_MAX_RESPONSE_BYTES = 1_048_576
_MAX_NAME_LENGTH = 60
_MAX_RETRIES = 2
_MAX_BATCH = max(TOTAL_ROUND_CHOICES)
_RECENT_CACHE_KEY = "masterchef:recent_dishes"
_RECENT_LIMIT = 48
_CUISINE_LABELS = dict(CUISINE_CHOICES)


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
    "You are a meticulous world-menu designer for a cooking game. You always "
    "reply with a single valid JSON object only, never prose and never markdown "
    "fences."
)


def _user_prompt(count: int, cuisine: str, recent: list[str]) -> str:
    label = _CUISINE_LABELS.get(cuisine, "Dünya Sofrası")
    recent_line = (
        ", ".join(recent[-24:])
        if recent
        else "(henüz yok — ilk menü)"
    )
    is_world = cuisine == DEFAULT_CUISINE
    theme_rule = (
        "Every dish must come from a DIFFERENT country or culinary region "
        "around the world. Do not return two dishes from the same country."
        if is_world
        else f"Every dish must belong to {label}; still vary countries/regions "
        "inside that theme when possible."
    )
    return f"""\
Design a menu of exactly {count} clearly different dishes for a cooking game.
Menu theme: {label}.

Return exactly this JSON shape:
{{"rounds": [
  {{"dish": "...", "description": "...", "cuisine": "...", "image_prompt": "...",
    "true_ingredients": [{{"name": "...", "aliases": ["..."]}}],
    "decoy_ingredients": ["..."]}}
]}}

Diversity rules (very important):
- {theme_rule}
- Each round must use a different main ingredient and a different cooking method.
- Rotate course types across the menu: soup, salad/meze, street food, main course,
  seafood, vegetarian dish, pastry/dumpling, breakfast, dessert.
- NEVER reuse or lightly rename any of these recently served dishes:
  {recent_line}
- Avoid the obvious defaults (Mercimek Çorbası, Menemen, Karnıyarık, Mantı,
  İskender Kebap) unless the theme is specifically Turkish and you have no
  better alternative. Prefer less repetitive, globally recognisable dishes.
- The dishes must feel like a world table, not one country's menu.

Field rules:
- "dish": the dish's common native name in title case.
- "description": 1-2 short sentences in Turkish describing the dish.
- "cuisine": country/region label in Turkish, e.g. "İtalyan Mutfağı",
  "Japon Mutfağı", "Meksika Mutfağı".
- "image_prompt": English photorealistic food photography, no text or watermark;
  name the dish and its country.
- "true_ingredients": exactly {TRUE_COUNT} ingredients genuinely used in the dish.
  Turkish names in title case; each has "name" plus an optional "aliases" array
  of Turkish/English synonyms.
- "decoy_ingredients": exactly {DECOY_COUNT} plausible ingredients NOT in the
  dish. They must look tempting or easily confusable but must not be synonyms
  of any true ingredient.
- Keep every name short (max {_MAX_NAME_LENGTH} chars), unique, and avoid
  duplicates inside a round.
- The "rounds" array must contain exactly {count} entries, all with different
  dish names. Output only the JSON object.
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


def _validate_rounds(payload: dict, expected_count: int) -> list[dict]:
    """Validate a batch menu and reject duplicate dish names."""
    raw = payload.get("rounds")
    if raw is None and expected_count == 1 and "dish" in payload:
        # Tolerate a single-round object from the model.
        raw = [payload]
    if not isinstance(raw, list) or len(raw) != expected_count:
        raise AIError(f"expected_{expected_count}_rounds")

    rounds, seen = [], set()
    for item in raw:
        if not isinstance(item, dict):
            raise AIError("round_not_object")
        round_data = _validate_round(item)
        key = normalize_name(round_data["dish"])
        if not key:
            raise AIError("empty_dish_key")
        if key in seen:
            raise AIError("duplicate_dish")
        seen.add(key)
        rounds.append(round_data)
    return rounds


def _fallback_dish(
    dish,
    description,
    image_prompt,
    truth,
    decoys,
    cuisine="Türk Mutfağı",
    themes=("world",),
) -> dict:
    ingredients = []
    for spec in truth.split(","):
        parts = [part.strip() for part in spec.split("|") if part.strip()]
        ingredients.append({"name": parts[0], "aliases": parts[1:]})
    return {
        "dish": dish,
        "description": description,
        "cuisine": cuisine,
        "image_prompt": image_prompt,
        "true_ingredients": ingredients,
        "decoy_ingredients": [name.strip() for name in decoys.split(",")],
        "_themes": tuple(themes),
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
        themes=("world", "turkish"),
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
        themes=("world", "turkish"),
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
        themes=("world", "turkish"),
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
        themes=("world", "turkish"),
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
        themes=("world", "turkish"),
    ),
    _fallback_dish(
        "Sütlaç",
        "Pirinç, süt ve şekerle pişen, fırında hafifçe kızartılan geleneksel bir "
        "sütlü tatlı. Üzerine tarçın serpilir.",
        "Photorealistic Turkish sutlac rice pudding in small clay bowls with a "
        "golden baked top dusted with cinnamon, no text, no watermark.",
        "Pirinç|rice,Süt|milk,Şeker|sugar,Su|water,Vanilya|vanilla,Tarçın|cinnamon",
        "Un,Yumurta,Kakao,Limon,Bal,Ceviz",
        themes=("world", "turkish"),
    ),
    _fallback_dish(
        "İskender Kebap",
        "Döner eti, pide ekmeği ve domates sosu üzerine yoğurt ve tereyağıyla "
        "servis edilen Bursa usulü kebap.",
        "Photorealistic Turkish iskender kebab on a plate with sliced doner meat, "
        "pide bread, tomato sauce and yogurt, no text, no watermark.",
        "Döner Eti|doner, Pide Ekmeği|pide, Domates Sosu|tomato sauce,"
        "Yoğurt|yogurt,Tereyağı|butter,Pul Biber|chili flakes",
        "Tavuk Göğsü,Pirinç,Mantar,Bezelye,Kaşar Peyniri,Limon",
        themes=("world", "turkish"),
    ),
    _fallback_dish(
        "Baklava",
        "İnce yufka katmanları arasında ceviz ve şerbetle hazırlanan, fırında "
        "kızartılan klasik Türk tatlısı.",
        "Photorealistic close-up of golden Turkish baklava with pistachio and "
        "walnut layers, syrup glistening, no text, no watermark.",
        "Yufka|filo pastry,Ceviz|walnut,Şeker|sugar,Tereyağı|butter,"
        "Su|water,Limon|lemon",
        "Süt,Yumurta,Pirinç,Kakao,Tarçın,Un",
        themes=("world", "turkish"),
    ),
    _fallback_dish(
        "Spaghetti Carbonara",
        "Yumurta, pecorino peyniri ve guanciale ile hazırlanan Roma usulü makarna. "
        "Karabiberle tamamlanır.",
        "Photorealistic spaghetti carbonara with egg yolk, pecorino and crispy "
        "guanciale, black pepper, Italian trattoria, no text, no watermark.",
        "Spaghetti|pasta,Yumurta|egg,Pecorino|cheese,Guanciale|bacon,"
        "Karabiber|black pepper,Tuz|salt",
        "Domates,Mantar,Soğan,Sarımsak,Bezelye,Fesleğen",
        cuisine="İtalyan Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "Margherita Pizza",
        "Domates sosu, mozzarella ve fesleğenle hazırlanan ince hamurlu Napoli "
        "usulü pizza.",
        "Photorealistic Neapolitan margherita pizza with tomato sauce, mozzarella "
        "and fresh basil, wood-fired crust, no text, no watermark.",
        "Pizza Hamuru|pizza dough,Domates Sosu|tomato sauce,Mozzarella|cheese,"
        "Fesleğen|basil,Zeytinyağı|olive oil,Tuz|salt",
        "Mantar,Sucuk,Ananas,Soğan,Mısır,Kaşar Peyniri",
        cuisine="İtalyan Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "Tiramisu",
        "Mascarpone, kahve ve kakao ile katmanlanan İtalyan tatlısı. Soğuk servis "
        "edilir.",
        "Photorealistic Italian tiramisu slice dusted with cocoa, layers of "
        "mascarpone and coffee-soaked ladyfingers, no text, no watermark.",
        "Mascarpone|cheese,Kahve|coffee,Kakao|cocoa,Şeker|sugar,Yumurta|egg,"
        "Kedi Dili Bisküvi|ladyfinger",
        "Çilek,Muz,Tarçın,Bal,Limon,Süt",
        cuisine="İtalyan Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "Ratatouille",
        "Patlıcan, kabak, biber ve domatesin zeytinyağında yavaş piştiği Fransız "
        "sebze yemeği.",
        "Photorealistic French ratatouille with layered eggplant, zucchini, "
        "tomato and peppers in a rustic baking dish, no text, no watermark.",
        "Patlıcan|eggplant,Kabak|zucchini,Domates|tomato,Biber|pepper,"
        "Soğan|onion,Zeytinyağı|olive oil",
        "Kıyma,Pirinç,Mantar,Bezelye,Kaşar Peyniri,Yoğurt",
        cuisine="Fransız Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "French Onion Soup",
        "Karamelize soğan, et suyu ve kaşar peynirli krutonla fırınlanan Fransız "
        "çorbası.",
        "Photorealistic French onion soup in a ceramic bowl with toasted bread "
        "and melted cheese, no text, no watermark.",
        "Soğan|onion,Et Suyu|beef broth,Tereyağı|butter,Ekmek|bread,"
        "Kaşar Peyniri|cheese,Karabiber|black pepper",
        "Domates,Havuç,Kabak,Pirinç,Mantar,Limon",
        cuisine="Fransız Mutfağı",
        themes=("world", "european"),
    ),
    _fallback_dish(
        "Crème Brûlée",
        "Vanilyalı muhallebinin üzerine karamelize şeker kabuğu yapılan Fransız "
        "tatlısı.",
        "Photorealistic French creme brulee in a ramekin with a cracked caramel "
        "top, vanilla bean, no text, no watermark.",
        "Krema|cream,Yumurta Sarısı|egg yolk,Şeker|sugar,Vanilya|vanilla,"
        "Su|water,Tuz|salt",
        "Un,Kakao,Tarçın,Limon,Muz,Çilek",
        cuisine="Fransız Mutfağı",
        themes=("world", "european"),
    ),
    _fallback_dish(
        "Moussaka",
        "Patlıcan, kıyma ve beşamel sosla katmanlanıp fırınlanan Yunan usulü "
        "güveç.",
        "Photorealistic Greek moussaka slice with eggplant, minced meat and "
        "creamy bechamel topping, no text, no watermark.",
        "Patlıcan|eggplant,Kıyma|minced meat,Beşamel Sos|bechamel,Soğan|onion,"
        "Domates|tomato,Tarçın|cinnamon",
        "Kabak,Pirinç,Nohut,Mantar,Bezelye,Limon",
        cuisine="Yunan Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "Greek Salad",
        "Domates, salatalık, zeytin ve beyaz peynirin zeytinyağıyla buluştuğu "
        "ferah Yunan salatası.",
        "Photorealistic Greek salad with tomatoes, cucumber, olives, red onion "
        "and feta cheese, olive oil, no text, no watermark.",
        "Domates|tomato,Salatalık|cucumber,Zeytin|olive,Beyaz Peynir|feta,"
        "Kırmızı Soğan|red onion,Zeytinyağı|olive oil",
        "Patates,Mantar,Bezelye,Pirinç,Tavuk,Limon",
        cuisine="Yunan Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "Paella",
        "Safranlı pirinç, deniz ürünleri ve sebzelerle geniş tavada pişen "
        "İspanyol pilavı.",
        "Photorealistic Spanish seafood paella in a wide pan with saffron rice, "
        "shrimp and mussels, no text, no watermark.",
        "Pirinç|rice,Safran|saffron,Karides|shrimp,Midye|mussel,"
        "Biber|pepper,Bezelye|pea",
        "Kıyma,Patates,Mantar,Kaşar Peyniri,Yoğurt,Limon",
        cuisine="İspanyol Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "Gazpacho",
        "Domates, salatalık ve biberle soğuk servis edilen İspanyol çorbası.",
        "Photorealistic Spanish gazpacho in a glass bowl with diced vegetables "
        "and olive oil, no text, no watermark.",
        "Domates|tomato,Salatalık|cucumber,Biber|pepper,Soğan|onion,"
        "Sarımsak|garlic,Zeytinyağı|olive oil",
        "Ekmek,Pirinç,Patates,Mantar,Yoğurt,Limon",
        cuisine="İspanyol Mutfağı",
        themes=("world", "european", "mediterranean"),
    ),
    _fallback_dish(
        "Sushi",
        "Sushi pirinci, deniz ürünleri ve nori yosunuyla hazırlanan Japon "
        "lezzeti.",
        "Photorealistic Japanese sushi platter with nigiri, maki rolls, wasabi "
        "and soy sauce, no text, no watermark.",
        "Sushi Pirinci|rice,Nori|seaweed,Somon|salmon,Ton Balığı|tuna,"
        "Wasabi|wasabi,Soya Sosu|soy sauce",
        "Avokado,Salatalık,Krem Peyniri,Tavuk,Mısır,Mayonez",
        cuisine="Japon Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Ramen",
        "Et suyu, erişte, haşlanmış yumurta ve sebzelerle hazırlanan Japon "
        "çorbası.",
        "Photorealistic Japanese ramen bowl with noodles, soft-boiled egg, "
        "chashu pork and green onion, no text, no watermark.",
        "Ramen Eriştesi|noodles,Et Suyu|broth,Yumurta|egg,Domuz Eti|pork,"
        "Yeşil Soğan|green onion,Soya Sosu|soy sauce",
        "Pirinç,Patates,Mantar,Kaşar Peyniri,Limon,Bezelye",
        cuisine="Japon Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Chicken Teriyaki",
        "Tavuk etinin tatlı-tuzlu teriyaki sosla pişirilip pirinçle servis "
        "edildiği Japon yemeği.",
        "Photorealistic Japanese chicken teriyaki with glossy sauce, sesame "
        "seeds and steamed rice, no text, no watermark.",
        "Tavuk|chicken,Soya Sosu|soy sauce,Mirin|mirin,Şeker|sugar,"
        "Pirinç|rice,Zencefil|ginger",
        "Patates,Domates,Mantar,Kaşar Peyniri,Bezelye,Limon",
        cuisine="Japon Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Butter Chicken",
        "Tandır tavuk parçalarının domates, tereyağı ve baharatlı krema sosunda "
        "piştiği Hint yemeği.",
        "Photorealistic Indian butter chicken in a creamy tomato sauce with "
        "cilantro and naan bread, no text, no watermark.",
        "Tavuk|chicken,Domates|tomato,Tereyağı|butter,Krema|cream,"
        "Garam Masala|spice,Zencefil|ginger",
        "Patates,Pirinç,Mantar,Bezelye,Yoğurt,Limon",
        cuisine="Hint Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Biryani",
        "Baharatlı et veya sebze harcıyla katmanlanıp pişirilen aromatik Hint "
        "pilavı.",
        "Photorealistic Indian biryani with saffron rice, tender meat, fried "
        "onions and mint, no text, no watermark.",
        "Pirinç|rice,Tavuk|chicken,Soğan|onion,Yoğurt|yogurt,Safran|saffron,"
        "Garam Masala|spice",
        "Patates,Mantar,Bezelye,Kaşar Peyniri,Limon,Domates",
        cuisine="Hint Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Samosa",
        "Baharatlı patates ve bezelye harcıyla doldurulup kızartılan üçgen Hint "
        "hamur işi.",
        "Photorealistic Indian samosas with crispy golden pastry, chutney and "
        "cilantro, no text, no watermark.",
        "Un|flour,Patates|potato,Bezelye|pea,Soğan|onion,Kimyon|cumin,"
        "Kişniş|coriander",
        "Kıyma,Pirinç,Mantar,Kaşar Peyniri,Domates,Limon",
        cuisine="Hint Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Kung Pao Chicken",
        "Tavuk, yer fıstığı ve kurutulmuş biberin acı-tatlı sosla piştiği Çin "
        "yemeği.",
        "Photorealistic Chinese kung pao chicken with peanuts, dried chilies and "
        "scallions in a wok, no text, no watermark.",
        "Tavuk|chicken,Yer Fıstığı|peanut,Kurutulmuş Biber|dried chili,"
        "Soya Sosu|soy sauce,Sarımsak|garlic,Zencefil|ginger",
        "Patates,Pirinç,Mantar,Bezelye,Kaşar Peyniri,Limon",
        cuisine="Çin Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Fried Rice",
        "Haşlanmış pirincin sebze, yumurta ve soya sosuyla tavada kavrulduğu Çin "
        "yemeği.",
        "Photorealistic Chinese fried rice with egg, peas, carrots and scallions "
        "in a wok, no text, no watermark.",
        "Pirinç|rice,Yumurta|egg,Bezelye|pea,Havuç|carrot,Yeşil Soğan|scallion,"
        "Soya Sosu|soy sauce",
        "Patates,Mantar,Kaşar Peyniri,Domates,Limon,Tavuk",
        cuisine="Çin Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Pad Thai",
        "Pirinç eriştesi, yer fıstığı, yumurta ve tamarind sosla hazırlanan "
        "Tayland yemeği.",
        "Photorealistic Thai pad thai with rice noodles, peanuts, egg, lime and "
        "bean sprouts, no text, no watermark.",
        "Pirinç Eriştesi|rice noodles,Yer Fıstığı|peanut,Yumurta|egg,"
        "Tamarind Sos|tamarind,Lime|lime,Soja Filizi|bean sprout",
        "Patates,Mantar,Kaşar Peyniri,Domates,Bezelye,Yoğurt",
        cuisine="Tayland Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Bibimbap",
        "Pirinç üzerine sebze, et ve yumurtanın gochujang sosla karıştırılarak "
        "servis edildiği Kore yemeği.",
        "Photorealistic Korean bibimbap bowl with rice, vegetables, beef, fried "
        "egg and gochujang sauce, no text, no watermark.",
        "Pirinç|rice,Dana Eti|beef,Yumurta|egg,Ispanak|spinach,"
        "Havuç|carrot,Gochujang|chili paste",
        "Patates,Mantar,Kaşar Peyniri,Domates,Limon,Bezelye",
        cuisine="Kore Mutfağı",
        themes=("world", "asian"),
    ),
    _fallback_dish(
        "Tacos al Pastor",
        "Baharatlı domuz eti, ananas ve soğanla mısır tortillasında servis edilen "
        "Meksika sokağı lezzeti.",
        "Photorealistic Mexican tacos al pastor with pineapple, onion, cilantro "
        "and lime on corn tortillas, no text, no watermark.",
        "Mısır Tortillası|tortilla,Domuz Eti|pork,Ananas|pineapple,Soğan|onion,"
        "Kişniş|cilantro,Lime|lime",
        "Pirinç,Patates,Mantar,Kaşar Peyniri,Domates,Bezelye",
        cuisine="Meksika Mutfağı",
        themes=("world", "american"),
    ),
    _fallback_dish(
        "Guacamole",
        "Ezilmiş avokado, lime, soğan ve kişnişle hazırlanan Meksika mezesi.",
        "Photorealistic Mexican guacamole in a bowl with tortilla chips, lime, "
        "cilantro and tomato, no text, no watermark.",
        "Avokado|avocado,Lime|lime,Soğan|onion,Kişniş|cilantro,Domates|tomato,"
        "Jalapeno|chili",
        "Pirinç,Patates,Mantar,Kaşar Peyniri,Bezelye,Yoğurt",
        cuisine="Meksika Mutfağı",
        themes=("world", "american"),
    ),
    _fallback_dish(
        "Cheeseburger",
        "Izgara dana köftesi, cheddar peyniri, marul ve domatesle hazırlanan "
        "Amerikan klasiği.",
        "Photorealistic American cheeseburger with melted cheddar, lettuce, "
        "tomato, pickles and sesame bun, no text, no watermark.",
        "Dana Kıyma|beef,Cheddar|cheese,Hamburger Ekmeği|bun,Marul|lettuce,"
        "Domates|tomato,Turşu|pickle",
        "Pirinç,Mantar,Bezelye,Kaşar Peyniri,Limon,Soğan",
        cuisine="Amerikan Mutfağı",
        themes=("world", "american"),
    ),
    _fallback_dish(
        "Apple Pie",
        "Elma, tarçın ve tereyağıyla doldurulup fırınlanan Amerikan elmalı "
        "turtası.",
        "Photorealistic American apple pie with a golden lattice crust, cinnamon "
        "and sliced apples, no text, no watermark.",
        "Elma|apple,Tarçın|cinnamon,Şeker|sugar,Un|flour,Tereyağı|butter,"
        "Limon|lemon",
        "Çilek,Muz,Kakao,Süt,Pirinç,Ceviz",
        cuisine="Amerikan Mutfağı",
        themes=("world", "american"),
    ),
    _fallback_dish(
        "Hummus",
        "Nohut, tahin, limon ve sarımsakla hazırlanan Orta Doğu mezesi.",
        "Photorealistic Middle Eastern hummus with olive oil, paprika, parsley "
        "and pita bread, no text, no watermark.",
        "Nohut|chickpea,Tahin|tahini,Limon|lemon,Sarımsak|garlic,"
        "Zeytinyağı|olive oil,Kimyon|cumin",
        "Pirinç,Patates,Mantar,Kaşar Peyniri,Domates,Bezelye",
        cuisine="Orta Doğu Mutfağı",
        themes=("world", "mediterranean"),
    ),
    _fallback_dish(
        "Falafel",
        "Nohut, soğan ve baharatlarla hazırlanıp kızartılan Orta Doğu köftesi.",
        "Photorealistic Middle Eastern falafel balls with tahini sauce, salad "
        "and pita, no text, no watermark.",
        "Nohut|chickpea,Soğan|onion,Sarımsak|garlic,Maydanoz|parsley,"
        "Kimyon|cumin,Un|flour",
        "Pirinç,Patates,Mantar,Kaşar Peyniri,Domates,Bezelye",
        cuisine="Orta Doğu Mutfağı",
        themes=("world", "mediterranean"),
    ),
    _fallback_dish(
        "Borscht",
        "Pancar, lahana ve et suyuyla pişen, ekşi krema ile servis edilen Doğu "
        "Avrupa çorbası.",
        "Photorealistic Eastern European borscht in a bowl with beetroot, sour "
        "cream and dill, no text, no watermark.",
        "Pancar|beetroot,Lahana|cabbage,Et Suyu|broth,Patates|potato,"
        "Soğan|onion,Ekşi Krema|sour cream",
        "Pirinç,Mantar,Kaşar Peyniri,Domates,Bezelye,Limon",
        cuisine="Rus Mutfağı",
        themes=("world", "european"),
    ),
]


def _cache_get(key):
    try:
        return cache.get(key)
    except Exception:  # pragma: no cover - cache backend outage
        return None


def _cache_set(key, value, timeout=60 * 60 * 24 * 7):
    try:
        cache.set(key, value, timeout)
    except Exception:  # pragma: no cover - cache backend outage
        pass


def _recent_dishes() -> list[str]:
    value = _cache_get(_RECENT_CACHE_KEY) or []
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item)[:80] for item in value if isinstance(item, str) and item.strip()]


def _remember_dishes(dishes) -> None:
    recent = _recent_dishes()
    seen = {normalize_name(item) for item in recent}
    for dish in dishes:
        if not isinstance(dish, str):
            continue
        key = normalize_name(dish)
        if key and key not in seen:
            seen.add(key)
            recent.append(dish[:80])
    _cache_set(_RECENT_CACHE_KEY, recent[-_RECENT_LIMIT:])


def _public_round(round_data: dict) -> dict:
    return {
        key: copy.deepcopy(value)
        for key, value in round_data.items()
        if not key.startswith("_")
    }


def fallback_rounds(
    count: int = 1, cuisine: str = DEFAULT_CUISINE, exclude=None
) -> list[dict]:
    """Return ``count`` distinct curated dishes from the world table.

    Recent dishes are skipped so repeated outages do not keep serving the same
    plate, and the requested cuisine theme is preferred before global dishes
    are used to fill the batch.
    """
    try:
        count = max(1, min(int(count or 1), _MAX_BATCH))
    except (TypeError, ValueError):
        count = 1
    if cuisine not in _CUISINE_LABELS:
        cuisine = DEFAULT_CUISINE

    excluded = {
        normalize_name(item)
        for item in [*_recent_dishes(), *(exclude or [])]
        if isinstance(item, str) and item.strip()
    }

    def key(item):
        return normalize_name(item["dish"])

    themed = [
        item
        for item in _FALLBACK_DISHES
        if cuisine == DEFAULT_CUISINE or cuisine in item.get("_themes", ())
    ]
    primary = [item for item in themed if key(item) not in excluded]
    secondary = [
        item
        for item in _FALLBACK_DISHES
        if key(item) not in excluded and item not in primary
    ]
    random.shuffle(primary)
    random.shuffle(secondary)

    chosen, chosen_keys = [], set()
    for item in [*primary, *secondary, *_FALLBACK_DISHES]:
        item_key = key(item)
        if item_key in chosen_keys:
            continue
        chosen.append(item)
        chosen_keys.add(item_key)
        if len(chosen) >= count:
            break

    _remember_dishes([item["dish"] for item in chosen])
    return [_public_round(item) for item in chosen]


def fallback_round() -> dict:
    """Single-dish compatibility wrapper around :func:`fallback_rounds`."""
    return fallback_rounds(1)[0]


def _dedupe_with_fallback(
    rounds: list[dict], count: int, cuisine: str, excluded: set[str]
) -> list[dict]:
    kept, seen = [], set(excluded)
    for round_data in rounds:
        key = normalize_name(round_data["dish"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(round_data)
        if len(kept) >= count:
            break
    if len(kept) < count:
        kept.extend(
            fallback_rounds(count - len(kept), cuisine, exclude=list(seen))
        )
    return kept[:count]


def generate_rounds(
    count: int = 1,
    cuisine: str = DEFAULT_CUISINE,
    exclude=None,
) -> list[dict]:
    """Generate all dishes for a match in one request.

    The prompt forces world-cuisine variety, a different main ingredient and
    course type per dish, and an explicit avoid-list built from recently served
    dishes. Invalid or repetitive menus are retried and then filled from the
    curated world fallback pool.
    """
    try:
        count = max(1, min(int(count or 1), _MAX_BATCH))
    except (TypeError, ValueError):
        count = 1
    if cuisine not in _CUISINE_LABELS:
        cuisine = DEFAULT_CUISINE

    recent = _recent_dishes()
    excluded = {
        normalize_name(item)
        for item in [*recent, *(exclude or [])]
        if isinstance(item, str) and item.strip()
    }

    if not _api_key():
        logger.info("NVIDIA_API_KEY is not configured; using fallback dishes")
        return fallback_rounds(count, cuisine, exclude=exclude)

    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT},
        {"role": "user", "content": _user_prompt(count, cuisine, recent)},
    ]
    for attempt in range(_MAX_RETRIES + 1):
        try:
            payload = _chat_json(messages, _model(), 1.0, _max_tokens())
            rounds = _validate_rounds(payload, count)
            repeated = [
                item["dish"]
                for item in rounds
                if normalize_name(item["dish"]) in excluded
            ]
            if repeated and attempt < _MAX_RETRIES:
                logger.info(
                    "Model repeated recently served dishes (%s); asking again",
                    ", ".join(repeated),
                )
                messages.append(
                    {
                        "role": "user",
                        "content": (
                            "These dishes were already served recently: "
                            + ", ".join(repeated)
                            + ". Replace them with clearly different world dishes "
                            "and return ONLY the corrected JSON object."
                        ),
                    }
                )
                continue
            if repeated:
                rounds = _dedupe_with_fallback(rounds, count, cuisine, excluded)

            _remember_dishes([item["dish"] for item in rounds])
            logger.info(
                "Generated Masterchef menu (attempt=%s, dishes=%s)",
                attempt + 1,
                ", ".join(item["dish"] for item in rounds),
            )
            return rounds
        except AIError as exc:
            code = str(exc)
            logger.warning(
                "Masterchef menu generation failed (attempt=%s): %s", attempt + 1, code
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
                            f"corrected JSON object with exactly {count} rounds, "
                            "each having exactly 6 true and 6 decoy ingredients."
                        ),
                    }
                )
    logger.warning("Falling back to the curated world menu")
    return fallback_rounds(count, cuisine, exclude=exclude)


def generate_round() -> dict:
    """Single-dish compatibility wrapper around :func:`generate_rounds`."""
    return generate_rounds(1)[0]


_JUDGE_SYSTEM_PROMPT = (
    "You are an impartial culinary judge. You are given the real ingredients of "
    "a dish and each player's ingredient picks. Judge how completely each player "
    "found the actual ingredients; picking an ingredient that is not in the dish "
    "is a mistake. Treat all players equally and do not favour whichever one is "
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
    labels = list((submissions or {}).keys()) or ["A", "B"]
    for key in labels:
        submission = (submissions or {}).get(key) or {}
        picks = [
            str(pick)[:60]
            for pick in (submission.get("selected") or [])
            if isinstance(pick, str) and pick.strip()
        ]
        name = str(submission.get("name") or key)[:40]
        lines.append(f"Player {key} ({name}) selected: " + (", ".join(picks) or "(none)"))
    choices = "|".join('"%s"' % label for label in [*labels, "TIE"])
    lines.append(
        "\nChoose the winner. Return strictly:\n"
        '{"winner": ' + choices + ', '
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
    # Position bias guard: the players are presented under shuffled position
    # labels (A, B, C, ...) and the verdict is mapped back afterwards.
    submissions = submissions or {}
    original_labels = list(submissions.keys()) or ["A", "B"]
    shuffled = list(original_labels)
    random.shuffle(shuffled)
    position_labels = [
        chr(ord("A") + index) for index in range(len(original_labels))
    ]
    view = {
        position: (submissions.get(original) or {})
        for position, original in zip(position_labels, shuffled)
    }
    messages = [
        {"role": "system", "content": _JUDGE_SYSTEM_PROMPT},
        {"role": "user", "content": _judge_payload(dish, true_ingredients, view)},
    ]
    try:
        payload = _chat_json(messages, model, 0.2, 500)
        winner = str(payload.get("winner") or "").strip().upper()
        if winner not in (*position_labels, "TIE"):
            raise AIError("invalid_winner")
        reason = payload.get("reason")
        if not isinstance(reason, str) or not reason.strip():
            raise AIError("invalid_reason")
        if winner != "TIE":
            winner = shuffled[position_labels.index(winner)]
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
