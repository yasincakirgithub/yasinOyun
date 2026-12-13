"""Live trivia question generation for Turta.

The game asks NVIDIA Nemotron for one fresh question at the start of every
round. The endpoint is OpenAI compatible and the API key never leaves the
server. When the model or the network is unavailable the game keeps running
with a curated Turkish question bank so no room ever gets stuck.
"""

from __future__ import annotations

import json
import logging
import random
import re

import requests
from django.conf import settings

from .models import CATEGORY_CHOICES, DEFAULT_CATEGORY
from .scoring import normalize_answer

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = 'https://integrate.api.nvidia.com/v1'
_DEFAULT_MODEL = 'nvidia/nemotron-3.5-super-vl-120b-a12b'
_MAX_RESPONSE_BYTES = 1_048_576
_MAX_QUESTION_LENGTH = 220
_MAX_ANSWER_LENGTH = 70
_MAX_RETRIES = 2
_CATEGORY_LABELS = dict(CATEGORY_CHOICES)
_CATEGORY_LABEL_KEYS = {
    label.casefold(): key for key, label in CATEGORY_CHOICES
}
_CATEGORY_ALIASES = {
    'general': 'genel',
    'general knowledge': 'genel',
    'history': 'tarih',
    'geography': 'cografya',
    'science': 'bilim',
    'art': 'sanat',
    'art & literature': 'sanat',
    'literature': 'sanat',
    'sports': 'spor',
    'food': 'yemek',
    'food & drink': 'yemek',
    'music': 'muzik',
    'cinema': 'sinema',
    'movies': 'sinema',
    'film': 'sinema',
    'mythology': 'mitoloji',
    'technology': 'teknoloji',
    'mixed': 'karisik',
}


class AIError(RuntimeError):
    """Raised when the upstream model cannot produce a usable answer."""


def _api_key():
    return (
        getattr(settings, 'TURTA_API_KEY', '')
        or getattr(settings, 'NVIDIA_API_KEY', '')
        or ''
    ).strip()


def _base_url():
    return (
        getattr(settings, 'TURTA_BASE_URL', '')
        or getattr(settings, 'NVIDIA_BASE_URL', '')
        or _DEFAULT_BASE_URL
    ).rstrip('/')


def _model():
    return (
        getattr(settings, 'TURTA_MODEL', '')
        or getattr(settings, 'NVIDIA_MODEL', '')
        or _DEFAULT_MODEL
    )


def _timeout():
    for name in ('TURTA_TIMEOUT', 'NVIDIA_TIMEOUT'):
        try:
            return float(getattr(settings, name, 0) or 0)
        except (TypeError, ValueError):
            continue
    return 60.0


def _content(body):
    try:
        message = body['choices'][0]['message']
    except (KeyError, IndexError, TypeError) as exc:
        raise AIError('missing_choices') from exc

    content = message.get('content') if isinstance(message, dict) else None
    if isinstance(content, list):
        content = ''.join(
            part.get('text', '') if isinstance(part, dict) else str(part)
            for part in content
        )
    if isinstance(content, str) and content.strip():
        return content

    # Nemotron "thinking" variants may put the JSON in ``reasoning_content``.
    reasoning = message.get('reasoning_content') if isinstance(message, dict) else None
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning
    raise AIError('empty_content')


def _strip_fences(text):
    text = text.strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.IGNORECASE)
        text = re.sub(r'\s*```$', '', text)
    start, end = text.find('{'), text.rfind('}')
    if start == -1 or end <= start:
        raise AIError('response_not_json')
    return text[start:end + 1]


def _chat_json(messages, temperature=0.9, max_tokens=1200):
    key = _api_key()
    if not key:
        raise AIError('api_key_missing')
    url = '%s/chat/completions' % _base_url()
    headers = {
        'Authorization': 'Bearer %s' % key,
        'Content-Type': 'application/json',
        'Accept': 'application/json',
    }
    common = {
        'model': _model(),
        'messages': messages,
        'temperature': temperature,
        'top_p': 0.95,
        'max_tokens': max_tokens,
        'stream': False,
    }

    def send(payload):
        try:
            return requests.post(url, headers=headers, json=payload, timeout=_timeout())
        except requests.RequestException as exc:
            raise AIError('request_failed') from exc

    response = send({
        **common,
        'response_format': {'type': 'json_object'},
        'chat_template_kwargs': {'enable_thinking': False},
    })
    if response.status_code in (400, 422):
        logger.info(
            'NVIDIA rejected optional parameters (status=%s); retrying minimal payload',
            response.status_code,
        )
        response = send(common)
    if response.status_code >= 400:
        logger.warning('NVIDIA HTTP error (status=%s)', response.status_code)
        raise AIError('http_%s' % response.status_code)
    if len(response.content or b'') > _MAX_RESPONSE_BYTES:
        raise AIError('response_too_large')

    try:
        body = response.json()
        parsed = json.loads(_strip_fences(_content(body)))
    except (ValueError, TypeError) as exc:
        raise AIError('model_returned_invalid_json') from exc
    if not isinstance(parsed, dict):
        raise AIError('model_returned_non_object')
    return parsed


_SYSTEM_PROMPT = (
    'You are a meticulous Turkish trivia editor for a social bluffing party '
    'game. You write short, difficult but completely factual questions in '
    'fluent, natural Turkish, with one short and exact answer. You always '
    'reply with a single valid JSON object only, never prose and never '
    'markdown fences.'
)


def _question_prompt(category, recent):
    label = _CATEGORY_LABELS.get(category, 'Karışık')
    if category == DEFAULT_CATEGORY:
        topic_rule = (
            'Kategori serbest: genel kültür, tarih, coğrafya, bilim, sanat, '
            'spor, yemek, müzik, sinema, mitoloji veya teknoloji arasından '
            'ilginç bir konu seç. Aynı konuya saplanma.'
        )
    else:
        topic_rule = 'Soru mutlaka "%s" kategorisinden olsun.' % label

    recent_line = ', '.join(recent[-20:]) if recent else '(yok)'
    return """\
Turta adlı çok oyunculu bilgi ve blöf oyunu için TÜRKÇE, tek doğru cevaplı,
zor ama tartışmasız bir bilgi sorusu yaz.

{topic_rule}

İyi soru örnekleri:
{{"question": "Kürk Mantolu Madonna romanının yazarı kimdir?",
  "answer": "Sabahattin Ali", "category": "Sanat & Edebiyat",
  "difficulty": "zor", "hint": "Türk edebiyatının önemli bir romancısı.",
  "fun_fact": "Sabahattin Ali bu romanı 1943 yılında yayımlamıştır."}}
{{"question": "Panama Kanalı hangi iki okyanusu birbirine bağlar?",
  "answer": "Atlas ve Büyük Okyanus", "category": "Coğrafya",
  "difficulty": "zor", "hint": "İki büyük su kütlesi düşün.",
  "fun_fact": "Kanal 1914 yılında açıldı ve deniz yolculuğunu kısalttı."}}

Şu JSON nesnesini döndür:
{{"question": "...", "answer": "...", "category": "{category_label}",
  "difficulty": "zor", "hint": "...", "fun_fact": "..."}}

Kurallar:
- "question": Tek cümlelik, soru işaretiyle biten, 8-18 kelimelik, akıcı ve
  dil bilgisi hatasız bir Türkçe soru olsun. Kendi kendine yeterli olsun.
- Basit ve doğal bir kalıp kullan: "X kimdir?", "X hangi yılda ...?",
  "X nerede ...?", "X nedir?", "X hangi ...?" gibi.
- Uzun tamlama zincirleri; "olarak da bilinen", "adıyla bilinen",
  "söz konusu", "bahsi geçen" gibi dolambaçlı ifadeler kullanma.
- Çoktan seçmeli olmasın; "aşağıdakilerden hangisi" ve "hangisi değildir"
  kalıplarını kullanma. Görüş, güncel veya değişken veri sorma.
- "answer": 1-4 kelimelik, kısa ve kesin cevap (en fazla 60 karakter).
  Yıl, kişi, yer, eser veya nesne adı olabilir. Açıklama yazma.
- Cevap sorunun içinde geçmesin. Cevabı soru metninde ima eden ifadelerden kaçın.
- "category": {category_label} ya da sorunun gerçek kategorisi (Türkçe etiket).
- "hint": Cevabı vermeyen, oyuncuya yön veren kısa bir Türkçe ipucu.
- "fun_fact": Tur sonunda gösterilecek, cevabı açıklayan 1 cümlelik ilginç bilgi.
- Son derece zor, ezber bozan ama doğruluğu tartışılmayan bir soru seç.
- Şu soruları tekrar etme: {recent_line}
- Yalnızca JSON nesnesini yaz.
""".format(
        topic_rule=topic_rule,
        category_label=label,
        recent_line=recent_line,
    )


_BANNED_QUESTION_PHRASES = (
    'olarak da bilinen',
    'adıyla bilinen',
    'ismiyle bilinen',
    'söz konusu',
    'bahsi geçen',
    'aşağıdakilerden',
    'hangisi değildir',
)


def _clean_text(value, field, max_length):
    if not isinstance(value, str):
        raise AIError('%s_not_string' % field)
    text = ' '.join(value.split())
    if not text:
        raise AIError('%s_empty' % field)
    return text[:max_length].strip()


def _clean_exact(value, field, max_length):
    text = _clean_text(value, field, max_length + 1)
    if len(text) > max_length:
        raise AIError('%s_too_long' % field)
    return text


def _category_key(value, requested):
    if isinstance(value, str):
        raw = value.strip()
        if raw in _CATEGORY_LABELS:
            return raw
        folded = raw.casefold()
        mapped = _CATEGORY_LABEL_KEYS.get(folded) or _CATEGORY_ALIASES.get(folded)
        if mapped:
            return mapped
    if requested in _CATEGORY_LABELS and requested != DEFAULT_CATEGORY:
        return requested
    return 'genel'


def _validate_question(payload, requested, exclude):
    question = _clean_exact(payload.get('question'), 'question', _MAX_QUESTION_LENGTH)
    answer = _clean_exact(payload.get('answer'), 'answer', _MAX_ANSWER_LENGTH)
    answer = answer.strip(' .!?:;"\'“”‘’')
    if len(question) < 12:
        raise AIError('question_too_short')
    words = question.split()
    if len(words) < 4 or len(words) > 30:
        raise AIError('question_word_count')
    lowered = question.casefold()
    if any(phrase in lowered for phrase in _BANNED_QUESTION_PHRASES):
        raise AIError('question_awkward_phrasing')
    if not answer:
        raise AIError('answer_empty')
    if not question.endswith('?'):
        question = question.rstrip('.') + '?'
    question_key = normalize_answer(question)
    answer_key = normalize_answer(answer)
    if not answer_key:
        raise AIError('answer_wordless')
    if answer_key in question_key:
        raise AIError('answer_inside_question')
    if question_key in {normalize_answer(item) for item in exclude}:
        raise AIError('question_repeated')

    hint = ''
    fun_fact = ''
    try:
        hint = _clean_text(payload.get('hint') or '', 'hint', 160)
    except AIError:
        hint = ''
    try:
        fun_fact = _clean_text(payload.get('fun_fact') or '', 'fun_fact', 240)
    except AIError:
        fun_fact = ''

    return {
        'question': question,
        'answer': answer,
        'category': _category_key(payload.get('category'), requested),
        'difficulty': 'zor',
        'hint': hint,
        'fun_fact': fun_fact,
        'source': 'nvidia',
    }


def generate_question(category=DEFAULT_CATEGORY, exclude=None):
    """Return one validated question, generated live by NVIDIA Nemotron."""
    exclude = [str(item) for item in (exclude or []) if item]
    category = category if category in _CATEGORY_LABELS else DEFAULT_CATEGORY
    messages = [
        {'role': 'system', 'content': _SYSTEM_PROMPT},
        {'role': 'user', 'content': _question_prompt(category, exclude)},
    ]
    last_error = None
    for attempt in range(_MAX_RETRIES + 1):
        try:
            payload = _chat_json(messages, temperature=0.8, max_tokens=1400)
            return _validate_question(payload, category, exclude)
        except AIError as exc:
            last_error = exc
            logger.info('Turta question attempt %s failed: %s', attempt + 1, exc)
        except Exception as exc:  # pragma: no cover - defensive
            last_error = exc
            logger.warning(
                'Turta question generation error: %s', type(exc).__name__
            )
    raise AIError('question_generation_failed: %s' % (last_error or 'unknown'))


def suggest_bluff(question, answer, category=DEFAULT_CATEGORY):
    """Return a convincing wrong answer (Zarta's joker)."""
    messages = [
        {
            'role': 'system',
            'content': (
                'You write believable but completely WRONG short answers for a '
                'Turkish trivia bluffing game. Reply with one JSON object only.'
            ),
        },
        {
            'role': 'user',
            'content': """\
Soru: {question}
Gerçek cevap: {answer}
Kategori: {category}

Bu soruya, oyuncuların gerçek cevap sanabileceği inandırıcı ama YANLIŞ bir
kısa cevap yaz. Gerçek cevabın eş anlamlısı, çevirisi veya birebir kopyası
olmasın. 1-4 kelime, en fazla 60 karakter olsun.

Yalnızca şu JSON nesnesini döndür: {{"bluff": "..."}}
""".format(
                question=question,
                answer=answer,
                category=_CATEGORY_LABELS.get(category, 'Karışık'),
            ),
        },
    ]
    payload = _chat_json(messages, temperature=1.0, max_tokens=300)
    bluff = _clean_text(payload.get('bluff'), 'bluff', 90)
    bluff = bluff.strip(' .!?:;"\'“”‘’')
    if not bluff:
        raise AIError('bluff_empty')
    if normalize_answer(bluff) == normalize_answer(answer):
        raise AIError('bluff_is_answer')
    return bluff


# ---------------------------------------------------------------------------
# Curated fallback bank (used only when the model/key is unavailable)
# ---------------------------------------------------------------------------

_FALLBACK_QUESTIONS = [
    ('İstanbul\'un fethi hangi yılda gerçekleşti?', '1453', 'tarih'),
    ('Magna Carta hangi ülkede imzalanmıştır?', 'İngiltere', 'tarih'),
    ('Roma İmparatorluğu hangi yılda ikiye ayrıldı?', '395', 'tarih'),
    ('Osmanlı Devleti\'nin son padişahı kimdir?', 'VI. Mehmed', 'tarih'),
    ('Fransız Devrimi hangi yılda başladı?', '1789', 'tarih'),
    ('Türkiye\'nin en büyük gölü hangisidir?', 'Van Gölü', 'cografya'),
    ('Everest Dağı hangi iki ülkenin sınırındadır?', 'Nepal ve Çin', 'cografya'),
    ('Atlas Okyanusu ile Büyük Okyanus\'u birbirine bağlayan kanal hangisidir?', 'Panama Kanalı', 'cografya'),
    ('Avustralya\'nın başkenti hangi şehirdir?', 'Canberra', 'cografya'),
    ('Türkiye\'nin en yüksek dağı hangisidir?', 'Ağrı Dağı', 'cografya'),
    ('İnsan vücudundaki en büyük organ hangisidir?', 'Deri', 'bilim'),
    ('Işık hızı yaklaşık kaç km/s\'dir?', '300.000 km/s', 'bilim'),
    ('Periyodik tabloda "Au" sembolü hangi elementi gösterir?', 'Altın', 'bilim'),
    ('DNA\'nın çift sarmal yapısını bulan bilim insanlarından biri kimdir?', 'James Watson', 'bilim'),
    ('Güneş sistemindeki en büyük gezegen hangisidir?', 'Jüpiter', 'bilim'),
    ('İlk Nobel Ödülleri hangi yılda verildi?', '1901', 'bilim'),
    ('Sefiller romanının yazarı kimdir?', 'Victor Hugo', 'sanat'),
    ('Kürk Mantolu Madonna\'nın yazarı kimdir?', 'Sabahattin Ali', 'sanat'),
    ('"Yıldızlı Gece" tablosu hangi ressamındır?', 'Vincent van Gogh', 'sanat'),
    ('Don Kişot romanının yazarı kimdir?', 'Miguel de Cervantes', 'sanat'),
    ('Mona Lisa tablosu hangi müzede sergilenmektedir?', 'Louvre Müzesi', 'sanat'),
    ('İlk modern Olimpiyat Oyunları hangi şehirde düzenlendi?', 'Atina', 'spor'),
    ('Wimbledon tenis turnuvası hangi ülkede düzenlenir?', 'İngiltere', 'spor'),
    ('NBA\'de bir periyot kaç dakikadır?', '12 dakika', 'spor'),
    ('Pizza Margherita\'nın ana peyniri hangisidir?', 'Mozzarella', 'yemek'),
    ('Sushi hangi ülkenin mutfağına aittir?', 'Japonya', 'yemek'),
    ('Guacamole hangi meyveyle yapılır?', 'Avokado', 'yemek'),
    ('İmambayıldı hangi sebzeyle yapılır?', 'Patlıcan', 'yemek'),
    ('"Moonlight Sonata"yı kim bestelemiştir?', 'Ludwig van Beethoven', 'muzik'),
    ('Türkiye\'nin Eurovision\'daki ilk birinciliğini hangi sanatçı kazandı?', 'Sertab Erener', 'muzik'),
    ('Dünyada en çok satan müzik albümü hangisidir?', 'Thriller', 'muzik'),
    ('Yüzüklerin Efendisi üçlemesinin yönetmeni kimdir?', 'Peter Jackson', 'sinema'),
    ('Titanic filminde Jack karakterini kim canlandırdı?', 'Leonardo DiCaprio', 'sinema'),
    ('Hababam Sınıfı filminin yönetmeni kimdir?', 'Ertem Eğilmez', 'sinema'),
    ('Yunan mitolojisinde gök gürültüsü tanrısı kimdir?', 'Zeus', 'mitoloji'),
    ('İskandinav mitolojisinde tanrıların yurdu nedir?', 'Asgard', 'mitoloji'),
    ('Kader tanrıçaları olan Moiralar kaç kardeştir?', 'Üç', 'mitoloji'),
    ('İlk programlanabilir elektronik bilgisayarın adı nedir?', 'ENIAC', 'teknoloji'),
    ('HTTP\'nin açılımı nedir?', 'HyperText Transfer Protocol', 'teknoloji'),
    ('Linux çekirdeğini geliştiren kişi kimdir?', 'Linus Torvalds', 'teknoloji'),
    ('Birleşmiş Milletler\'in merkezi hangi şehirdedir?', 'New York', 'genel'),
    ('Japonya\'nın para birimi nedir?', 'Yen', 'genel'),
    ('İnsan kalbinde kaç odacık bulunur?', 'Dört', 'genel'),
]


def fallback_question(category=DEFAULT_CATEGORY, exclude=None):
    """Pick a curated question, preferring the requested category."""
    exclude_keys = {normalize_answer(item) for item in (exclude or []) if item}
    pool = [
        item for item in _FALLBACK_QUESTIONS
        if normalize_answer(item[0]) not in exclude_keys
    ]
    if not pool:
        pool = list(_FALLBACK_QUESTIONS)
    if category in _CATEGORY_LABELS and category != DEFAULT_CATEGORY:
        themed = [item for item in pool if item[2] == category]
        if themed:
            pool = themed
    question, answer, key = random.choice(pool)
    return {
        'question': question,
        'answer': answer,
        'category': key,
        'difficulty': 'zor',
        'hint': '',
        'fun_fact': '',
        'source': 'fallback',
    }
