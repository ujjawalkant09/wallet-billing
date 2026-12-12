"""Django settings for the wallet / per-minute billing assignment."""

import os
import sys
from datetime import timedelta
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

# --- Fail closed ---------------------------------------------------------------
# DEBUG is OFF unless you turn it on (local dev: export DJANGO_DEBUG=1). With
# DEBUG off, the server refuses to start unless every secret is set: forgetting a
# variable in production must stop the deploy, not quietly run with dev values
# (DEBUG on would also expose the mock payment endpoint, i.e. free top-ups).
DEBUG = os.environ.get("DJANGO_DEBUG", "0") == "1"
TESTING = len(sys.argv) > 1 and sys.argv[1] == "test"  # `manage.py test` uses safe test values
PRODUCTION = not DEBUG and not TESTING

REQUIRED_IN_PRODUCTION = (
    "DJANGO_SECRET_KEY",
    "DJANGO_ALLOWED_HOSTS",
    "RECHARGE_WEBHOOK_SECRET",
    "REDIS_URL",
)
if PRODUCTION:
    missing = [name for name in REQUIRED_IN_PRODUCTION if not os.environ.get(name)]
    if missing:
        raise ImproperlyConfigured(
            f"DEBUG is off, so these must be set: {', '.join(missing)}. "
            "For local development, set DJANGO_DEBUG=1 instead."
        )


def _dev_default(name: str, value: str) -> str:
    """A setting's env value; outside production it may fall back to a dev value."""
    return os.environ.get(name) or ("" if PRODUCTION else value)


SECRET_KEY = _dev_default("DJANGO_SECRET_KEY", "dev-only-insecure-secret-key-change-me")
ALLOWED_HOSTS = _dev_default("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")

INSTALLED_APPS = [
    "daphne",  # ASGI server: makes `runserver` serve HTTP + WebSockets
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "drf_spectacular",
    "accounts",
    "wallet",
    "consultations",
]

MIDDLEWARE = [
    "core.middleware.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

# --- HTTPS and cookies (production) -----------------------------------------------
# Number of reverse proxies (load balancer, nginx) in front of the app. Used to find
# the real client IP for rate limiting, and to trust X-Forwarded-Proto from them.
NUM_PROXIES = int(os.environ.get("NUM_PROXIES", "0"))
if PRODUCTION:
    SECURE_SSL_REDIRECT = os.environ.get("SECURE_SSL_REDIRECT", "1") == "1"
    # Start small; raise to 31536000 (1 year) once HTTPS is confirmed everywhere.
    SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", "3600"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = os.environ.get("SECURE_HSTS_INCLUDE_SUBDOMAINS", "1") == "1"
    # Preloading asks browsers to hard-code HTTPS for the domain: a one-way choice for
    # the domain owner, so it is opt-in (and its check is silenced until then).
    SECURE_HSTS_PRELOAD = os.environ.get("SECURE_HSTS_PRELOAD", "0") == "1"
    if not SECURE_HSTS_PRELOAD:
        SILENCED_SYSTEM_CHECKS = ["security.W021"]
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    if NUM_PROXIES:  # only trust this header when a proxy we control sets it
        SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

ASGI_APPLICATION = "config.asgi.application"
TEST_RUNNER = "core.test_runner.TestRunner"

# Redis powers the Celery broker, the WebSocket channel layer and the shared
# rate-limit cache. Optional in development: without it the channel layer and
# cache fall back to in-process memory (fine for one process).
REDIS_URL = os.environ.get("REDIS_URL")

# SQLite by default (zero setup). Set DATABASE_URL to use PostgreSQL, e.g.
# DATABASE_URL=postgres://wallet:wallet@localhost:5432/wallet
DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=60,
    )
}

AUTH_USER_MODEL = "accounts.User"
# Browsable API (debug only): where its login and logout pages send you afterwards.
LOGIN_REDIRECT_URL = "/api/"
LOGOUT_REDIRECT_URL = "/api/"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "EXCEPTION_HANDLER": "core.exceptions.api_exception_handler",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Rate limiting. Scoped limits apply to views that set `throttle_scope`.
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": os.environ.get("THROTTLE_ANON", "60/min"),
        "user": os.environ.get("THROTTLE_USER", "300/min"),
        "auth": os.environ.get("THROTTLE_AUTH", "10/min"),  # register + login, per client IP
        "login_username": os.environ.get("THROTTLE_LOGIN_USERNAME", "5/min"),  # per account
        "webhook": os.environ.get("THROTTLE_WEBHOOK", "120/min"),
    },
    # Lists (sessions, ledger, recharges) are paginated so they stay fast as data grows.
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    # Client IP = REMOTE_ADDR when 0; else the address that many proxies back in
    # X-Forwarded-For. Left unset, DRF trusts the whole header, which any client can
    # fake to dodge the per-IP limits.
    "NUM_PROXIES": NUM_PROXIES,
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(hours=1),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
}

# Dev convenience: in DEBUG, also allow browser (session) login so the DRF
# browsable API can be clicked through at /api/. Production stays JWT-only.
if DEBUG:
    REST_FRAMEWORK["DEFAULT_AUTHENTICATION_CLASSES"].append(
        "rest_framework.authentication.SessionAuthentication"
    )

SPECTACULAR_SETTINGS = {
    "TITLE": "Wallet & Per-Minute Session Billing API",
    "DESCRIPTION": (
        "Prepaid wallet, idempotent mock recharge (HMAC-signed webhook), consultation "
        "session state machine and per-minute billing.\n\n"
        "Live session events: WebSocket `ws/sessions/{id}/?token=<JWT access token>`."
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "COMPONENT_SPLIT_REQUEST": True,
}

# --- Cache (used by rate limiting) --------------------------------------------
# Throttle counters must be shared by all app processes in production -> Redis.
CACHES = {
    "default": (
        {"BACKEND": "django.core.cache.backends.redis.RedisCache", "LOCATION": REDIS_URL}
        if REDIS_URL
        else {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    )
}

# --- WebSockets (Django Channels) ---------------------------------------------
CHANNEL_LAYERS = {
    "default": (
        {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            # channels_redis blocks on Redis for 5 s waiting for messages; redis-py 8
            # defaults socket_timeout to 5 s too, which races and kills the socket
            # (close code 1011). A longer timeout fixes it and still detects dead links.
            "CONFIG": {"hosts": [{"address": REDIS_URL, "socket_timeout": 15}]},
        }
        if REDIS_URL
        else {"BACKEND": "channels.layers.InMemoryChannelLayer"}
    )
}

# --- Celery (scheduled billing) -----------------------------------------------
CELERY_BROKER_URL = REDIS_URL or "redis://localhost:6379/0"  # REDIS_URL is required in production
CELERY_TASK_IGNORE_RESULT = True
CELERY_WORKER_HIJACK_ROOT_LOGGER = False  # keep our JSON log format in the worker too
CELERY_TIMEZONE = TIME_ZONE
# How often the billing tick runs. Billing is idempotent, so ticking more often
# than once a minute is safe and ends unpaid sessions sooner.
BILLING_TICK_SECONDS = int(os.environ.get("BILLING_TICK_SECONDS", "10"))
CELERY_BEAT_SCHEDULE = {
    "bill-active-sessions": {
        "task": "consultations.tasks.bill_active_sessions",
        "schedule": BILLING_TICK_SECONDS,
        "options": {"expires": BILLING_TICK_SECONDS},  # drop stale ticks if workers fall behind
    },
}

# --- Structured logging -------------------------------------------------------
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"json": {"()": "core.jsonlog.JsonFormatter"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "json"}},
    "root": {"handlers": ["console"], "level": os.environ.get("LOG_LEVEL", "INFO")},
    "loggers": {
        # Our http.request access log replaces these plain-text ones.
        "django.server": {"level": "WARNING"},
        "django.channels.server": {"level": "WARNING"},
        "daphne": {"level": "WARNING"},
    },
}

# --- Business settings -------------------------------------------------------
# Minimum wallet balance needed to start a session = N x per-minute rate.
MIN_BALANCE_MINUTES = 5

# Secret shared with the (mock) payment gateway. It is never sent over the wire:
# the gateway signs each callback body with HMAC-SHA256 and we verify it.
RECHARGE_WEBHOOK_SECRET = _dev_default("RECHARGE_WEBHOOK_SECRET", "dev-webhook-secret")
# Reject callbacks whose signed timestamp is older/newer than this (blocks replays).
RECHARGE_WEBHOOK_TOLERANCE_SECONDS = 300
