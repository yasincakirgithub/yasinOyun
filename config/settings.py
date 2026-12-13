"""
Django settings for the unified games platform.

Hosts all games in one project:

  - ``core``    : landing page (game selector)
  - ``sayi``    : 4-digit number guessing game (Bulls and Cows)
  - ``kim``     : "Kim Bu?" / Guess Who character guessing game
  - ``amiral``  : two-player Battleship game ("Amiral Battı")
  - ``satranc`` : two-player online chess game (python-chess)
  - ``okey101`` : multiplayer 101 Okey game
  - ``codenames``: real-time team word-association game
  - ``fcmanager``: two-player football squad-building and match simulation game
  - ``auction``: real-time multiplayer character auction game
  - ``bilardo``: two-player billiards (3 cushion, 8-ball, 9-ball, straight)
  - ``tetris`` : single-player classic Tetris (fully client-side)
  - ``masterchef``: two-player AI dish ingredient game (NVIDIA Nemotron)

The games share a single PostgreSQL database and Redis instance.
"""

from pathlib import Path
import os

import dj_database_url
from dotenv import load_dotenv

# Load environment variables from .env file (if present).
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# Core settings
# ---------------------------------------------------------------------------

SECRET_KEY = os.environ.get(
    'SECRET_KEY',
    'django-insecure-*-hvzy#^&*()_+=-0987654321qwertyuiopasdfghjklzxcvbnm',
)

DEBUG = os.environ.get('DEBUG', 'False').lower() == 'true'

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get('ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')
    if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('CSRF_TRUSTED_ORIGINS', '').split(',')
    if origin.strip()
]


# ---------------------------------------------------------------------------
# Applications
# ---------------------------------------------------------------------------

INSTALLED_APPS = [
    # Put Daphne first so `manage.py runserver` serves the ASGI application and
    # WebSocket routes work locally without a separate uvicorn/daphne process.
    'daphne',
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'channels',
    'core',
    'sayi',
    'kim',
    'amiral',
    'satranc',
    'okey101',
    'codenames',
    'fcmanager',
    'auction',
    'bilardo',
    'tetris',
    'masterchef',
    'turta',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'config.middleware.CorsMiddleware',  # Custom CORS middleware - must be before CommonMiddleware
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'
ASGI_APPLICATION = 'config.asgi.application'


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
# Single database shared by both games. Configure either with DATABASE_URL or
# with the individual DB_* variables. When neither is provided (e.g. local
# development without Docker) it falls back to SQLite.

CONN_MAX_AGE = int(os.environ.get('DB_CONN_MAX_AGE', '600'))
DATABASE_URL = os.environ.get('DATABASE_URL')

if DATABASE_URL:
    DATABASES = {
        'default': dj_database_url.parse(
            DATABASE_URL,
            conn_max_age=CONN_MAX_AGE,
            conn_health_checks=True,
        )
    }
elif os.environ.get('DB_ENGINE'):
    DATABASES = {
        'default': {
            'ENGINE': os.environ.get('DB_ENGINE', 'django.db.backends.postgresql'),
            'NAME': os.environ.get('DB_NAME', 'oyunlar'),
            'USER': os.environ.get('DB_USER', 'postgres'),
            'PASSWORD': os.environ.get('DB_PASSWORD', 'postgres'),
            'HOST': os.environ.get('DB_HOST', 'host.docker.internal'),
            'PORT': os.environ.get('DB_PORT', '5432'),
            'CONN_MAX_AGE': CONN_MAX_AGE,
            'CONN_HEALTH_CHECKS': True,
            'OPTIONS': {
                # RDS requires/supports TLS; `prefer` uses it when available.
                'sslmode': os.environ.get('DB_SSL_MODE', 'prefer'),
            },
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': BASE_DIR / 'db.sqlite3',
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]


# ---------------------------------------------------------------------------
# Internationalization
# ---------------------------------------------------------------------------

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'UTC'
USE_I18N = True
USE_TZ = True


# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------

STATIC_URL = '/static/'
STATIC_ROOT = BASE_DIR / 'staticfiles'
STATICFILES_DIRS = []

# WhiteNoise serves static files under ASGI (uvicorn/gunicorn).
WHITENOISE_USE_FINDERS = DEBUG
WHITENOISE_AUTOREFRESH = DEBUG

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'


# ---------------------------------------------------------------------------
# Channels (WebSocket) configuration
# ---------------------------------------------------------------------------
# NOTE: redis-py >= 8 defaults socket_timeout to 5s, which collides with the
# layer's blocking BZPOPMIN (brpop_timeout = 5s) and raises redis TimeoutError.
# Set socket_timeout=None so the blocking read never times out client-side.
#
# Redis is optional for local play. Without REDIS_URL we use the in-memory
# layer, which keeps WebSockets working in a single-process dev server instead
# of making every HTTP action wait for a failed Redis connection. Multi-process
# deployments must set REDIS_URL so broadcasts reach every worker.

REDIS_URL = os.environ.get('REDIS_URL', '').strip()
# A single-process DEBUG server does not need Redis, and an unreachable Redis
# would otherwise add its connect timeout to every HTTP action.
if REDIS_URL and not DEBUG:
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels_redis.core.RedisChannelLayer',
            'CONFIG': {
                'hosts': [{
                    'address': REDIS_URL,
                    'socket_timeout': None,
                    'socket_connect_timeout': 2,
                }],
            },
        },
    }
else:
    CHANNEL_LAYERS = {
        'default': {
            'BACKEND': 'channels.layers.InMemoryChannelLayer',
        },
    }


# ---------------------------------------------------------------------------
# Security
# ---------------------------------------------------------------------------

SECURE_SSL_REDIRECT = os.environ.get('SECURE_SSL_REDIRECT', 'False').lower() == 'true'

SECURE_CONTENT_TYPE_NOSNIFF = True

if SECURE_SSL_REDIRECT:
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_PRELOAD = True
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True


# ---------------------------------------------------------------------------
# Satranç (chess-api.com Stockfish analizi)
# ---------------------------------------------------------------------------
# Ücretsiz uzak Stockfish servisi; yerel engine kurulumu gerekmez.
SATRANC_STOCKFISH_API_URL = os.environ.get(
    'SATRANC_STOCKFISH_API_URL', 'https://chess-api.com/v1'
)
# Kısa analiz: düşük depth ve düşük düşünme süresi ile hızlı cevap alınır.
SATRANC_STOCKFISH_DEPTH = int(os.environ.get('SATRANC_STOCKFISH_DEPTH', '12'))
SATRANC_STOCKFISH_THINKING_TIME = int(
    os.environ.get('SATRANC_STOCKFISH_THINKING_TIME', '50')
)
# Yerel Stockfish: varsa uzak API yerine kullanılır (ağ gecikmesi olmadan hızlı
# bot hamleleri). Engine yolu verilmezse PATH ve bilinen konumlar denenir.
SATRANC_LOCAL_ENGINE = (
    os.environ.get('SATRANC_LOCAL_ENGINE', 'true').lower() == 'true'
)
SATRANC_STOCKFISH_PATH = os.environ.get('SATRANC_STOCKFISH_PATH', '')

# Oyun incelemesi (hamle bazlı Stockfish değerlendirmesi).
SATRANC_REVIEW_ENABLED = (
    os.environ.get('SATRANC_REVIEW_ENABLED', 'true').lower() == 'true'
)
SATRANC_REVIEW_DEPTH = int(os.environ.get('SATRANC_REVIEW_DEPTH', '10'))
SATRANC_REVIEW_THINKING_TIME = int(
    os.environ.get('SATRANC_REVIEW_THINKING_TIME', '50')
)
SATRANC_REVIEW_WORKERS = int(os.environ.get('SATRANC_REVIEW_WORKERS', '2'))


# ---------------------------------------------------------------------------
# Codenames vocabulary generation
# ---------------------------------------------------------------------------
# The API key is intentionally read only on the server. Never expose these
# values to templates or client-side code.
#
# ``CODENAMES_AI_PROVIDER`` selects the upstream model:
#   - ``nvidia``   : reuse the NVIDIA Nemotron endpoint/key below.
#   - ``deepseek`` : use the legacy DeepSeek endpoint/key.
#   - ``auto``     : prefer NVIDIA when its key is configured, else DeepSeek.
CODENAMES_AI_PROVIDER = os.environ.get(
    'CODENAMES_AI_PROVIDER', 'auto'
).strip().lower()
DEEPSEEK_API_KEY = (
    os.environ.get('DEEPSEEK_API_KEY', '')
    or os.environ.get('deepseek_api_key', '')
).strip()
DEEPSEEK_BASE_URL = os.environ.get('DEEPSEEK_BASE_URL', 'https://api.deepseek.com')
DEEPSEEK_MODEL = os.environ.get('DEEPSEEK_MODEL', 'deepseek-flash')
DEEPSEEK_TIMEOUT = float(os.environ.get('DEEPSEEK_TIMEOUT', '12'))
DEEPSEEK_MAX_RETRIES = int(os.environ.get('DEEPSEEK_MAX_RETRIES', '2'))

# Shared cache is required for distributed rate limiting. LocMem is safe for a
# single-process development server.
CACHE_URL = os.environ.get('CACHE_URL', '')
if CACHE_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': CACHE_URL,
        },
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'codenames-local',
        },
    }

DATA_UPLOAD_MAX_MEMORY_SIZE = int(os.environ.get('DATA_UPLOAD_MAX_MEMORY_SIZE', '262144'))


# ---------------------------------------------------------------------------
# Master Chef / NVIDIA Nemotron
# ---------------------------------------------------------------------------
# The key is server-side only; it must never be exposed to templates or JS.
# Both spellings are accepted so deployments that expose ``nvidia_api_key``
# keep working.
NVIDIA_API_KEY = (
    os.environ.get('NVIDIA_API_KEY', '')
    or os.environ.get('nvidia_api_key', '')
).strip()
NVIDIA_BASE_URL = os.environ.get(
    'NVIDIA_BASE_URL', 'https://integrate.api.nvidia.com/v1'
).rstrip('/')
NVIDIA_MODEL = os.environ.get(
    'NVIDIA_MODEL', 'nvidia/nemotron-3.5-super-vl-120b-a12b'
)
NVIDIA_TIMEOUT = float(os.environ.get('NVIDIA_TIMEOUT', '60'))
NVIDIA_MAX_TOKENS = int(os.environ.get('NVIDIA_MAX_TOKENS', '4096'))

# The referee can use a different (cheaper/faster) model when desired.
MASTERCHEF_JUDGE_MODEL = os.environ.get(
    'MASTERCHEF_JUDGE_MODEL', NVIDIA_MODEL
).strip()
MASTERCHEF_DEFAULT_DURATION = int(
    os.environ.get('MASTERCHEF_DEFAULT_DURATION', '90')
)
# Number of dishes per match and the default menu theme.
MASTERCHEF_DEFAULT_ROUNDS = int(
    os.environ.get('MASTERCHEF_DEFAULT_ROUNDS', '3')
)
MASTERCHEF_DEFAULT_CUISINE = os.environ.get(
    'MASTERCHEF_DEFAULT_CUISINE', 'world'
).strip().lower()
# Optional client-side dish illustration. ``{prompt}`` and ``{seed}`` are
# substituted; leave empty to always use the local SVG fallback.
MASTERCHEF_IMAGE_URL_TEMPLATE = os.environ.get(
    'MASTERCHEF_IMAGE_URL_TEMPLATE',
    'https://image.pollinations.ai/prompt/{prompt}?width=768&height=512'
    '&seed={seed}&nologo=true',
).strip()


# ---------------------------------------------------------------------------
# Turta / NVIDIA Nemotron
# ---------------------------------------------------------------------------
# A fresh trivia question is generated for every round. The NVIDIA values are
# shared with Master Chef by default; each one can be overridden per game.
TURTA_API_KEY = os.environ.get('TURTA_API_KEY', NVIDIA_API_KEY).strip()
TURTA_BASE_URL = os.environ.get('TURTA_BASE_URL', NVIDIA_BASE_URL).rstrip('/')
TURTA_MODEL = os.environ.get('TURTA_MODEL', NVIDIA_MODEL).strip()
TURTA_TIMEOUT = float(os.environ.get('TURTA_TIMEOUT', str(NVIDIA_TIMEOUT)))
TURTA_DEFAULT_DURATION = int(os.environ.get('TURTA_DEFAULT_DURATION', '90'))
TURTA_DEFAULT_PICK_DURATION = int(
    os.environ.get('TURTA_DEFAULT_PICK_DURATION', '45')
)
TURTA_DEFAULT_ROUNDS = int(os.environ.get('TURTA_DEFAULT_ROUNDS', '3'))
TURTA_DEFAULT_CATEGORY = os.environ.get(
    'TURTA_DEFAULT_CATEGORY', 'karisik'
).strip().lower()


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
        },
    },
    'root': {
        'handlers': ['console'],
    },
    'loggers': {
        'sayi': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'kim': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'amiral': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'satranc': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'codenames': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'fcmanager': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'auction': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'tetris': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'masterchef': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'turta': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
    },
}

# ---------------------------------------------------------------------------
# CSRF & Cross-Origin Configuration for Flutter Web
# ---------------------------------------------------------------------------
# Custom CORS middleware (config.middleware.CorsMiddleware) handles all CORS headers:
# - Access-Control-Allow-Origin: *
# - Access-Control-Allow-Methods: GET, POST, PUT, PATCH, DELETE, OPTIONS, HEAD
# - Access-Control-Allow-Headers: all common headers
# - Access-Control-Allow-Credentials: true
# - Access-Control-Max-Age: 3600

# CSRF trusted origins for Flutter web
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('CSRF_TRUSTED_ORIGINS', 'http://localhost:8080,http://127.0.0.1:8080,https://www.yasincakir.com.tr').split(',')
    if origin.strip()
]

# Session/CSRF cookie settings for cross-origin
SESSION_COOKIE_SAMESITE = 'None' if not DEBUG else 'Lax'
CSRF_COOKIE_SAMESITE = 'None' if not DEBUG else 'Lax'

# Secure cookies in production
if not DEBUG:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
