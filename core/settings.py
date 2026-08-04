"""
Django settings for core project.
"""

from pathlib import Path
import os

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: str = "False") -> bool:
    return os.getenv(name, default).lower() in ("true", "1", "yes")


SECRET_KEY = os.getenv(
    "SECRET_KEY",
    "django-insecure-dev-only-change-in-production",
)

DEBUG = _env_bool("DEBUG", "True")

REGISTRATION_ENABLED = _env_bool("REGISTRATION_ENABLED", "True")

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "CSRF_TRUSTED_ORIGINS",
        "http://localhost,http://127.0.0.1",
    ).split(",")
    if origin.strip()
]

LOGIN_URL = "/login/"
LOGOUT_REDIRECT_URL = "/"

OLLAMA_API_URL = os.getenv("OLLAMA_API_URL", "http://localhost:11434/api")
TEOR_ENABLED = _env_bool("TEOR_ENABLED", "False")
TEOR_API_URL = os.getenv("TEOR_API_URL", "http://localhost:59977")
TEOR_API_KEY = os.getenv("TEOR_API_KEY", "")
TEOR_REQUEST_TIMEOUT = int(os.getenv("TEOR_REQUEST_TIMEOUT", "300"))
CHAT_MAX_CONTEXT_MESSAGES = int(os.getenv("CHAT_MAX_CONTEXT_MESSAGES", "50"))
OLLAMA_MODELS_CACHE_SECONDS = int(os.getenv("OLLAMA_MODELS_CACHE_SECONDS", "60"))
CHAT_MAX_IMAGE_SIZE_BYTES = int(
    os.getenv("CHAT_MAX_IMAGE_SIZE_BYTES", str(10 * 1024 * 1024))
)
CHAT_STREAM_RATE = os.getenv("CHAT_STREAM_RATE", "30/m")

_metrics_ips = os.getenv("METRICS_ALLOWED_IPS", "127.0.0.1")
METRICS_ALLOWED_IPS = [ip.strip() for ip in _metrics_ips.split(",") if ip.strip()]

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]

STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "ollama",
    "accounts",
    "django_prometheus",
]

MIDDLEWARE = [
    "django_prometheus.middleware.PrometheusBeforeMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_prometheus.middleware.PrometheusAfterMiddleware",
]

ROOT_URLCONF = "core.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "ollama.context_processors.ollama_status",
                "accounts.context_processors.registration_settings",
            ],
        },
    },
]

WSGI_APPLICATION = "core.wsgi.application"

# Postgres when DATABASE_URL is set; otherwise SQLite for local development.
_postgres_host = os.getenv("POSTGRES_HOST", "").strip()
_database_url = os.getenv("DATABASE_URL", "").strip()
if _postgres_host:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("POSTGRES_DB", "ollamawebhub"),
            "USER": os.getenv("POSTGRES_USER", "ollamawebhub"),
            "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
            "HOST": _postgres_host,
            "PORT": os.getenv("POSTGRES_PORT", "5432"),
            "CONN_MAX_AGE": 600,
            "CONN_HEALTH_CHECKS": True,
        }
    }
elif _database_url:
    DATABASES = {
        "default": dj_database_url.parse(
            _database_url,
            conn_max_age=600,
            conn_health_checks=True,
        )
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

_redis_url = os.getenv("REDIS_URL", "").strip()
if _redis_url:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": _redis_url,
            "OPTIONS": {
                "CLIENT_CLASS": "django_redis.client.DefaultClient",
            },
            "KEY_PREFIX": "ollamawebhub",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "ollama-webhub",
        }
    }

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

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

DATA_UPLOAD_MAX_MEMORY_SIZE = CHAT_MAX_IMAGE_SIZE_BYTES
FILE_UPLOAD_MAX_MEMORY_SIZE = CHAT_MAX_IMAGE_SIZE_BYTES

# Trust Apache / reverse-proxy headers when terminating TLS upstream.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = _env_bool("USE_X_FORWARDED_HOST", "True")

if not DEBUG:
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    X_FRAME_OPTIONS = "DENY"
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_REFERRER_POLICY = "same-origin"
    # Default False: TLS usually terminates at Apache; enabling redirect breaks
    # direct HTTP healthchecks to Gunicorn (e.g. Docker HEALTHCHECK).
    SECURE_SSL_REDIRECT = _env_bool("SECURE_SSL_REDIRECT", "False")
    SECURE_HSTS_SECONDS = int(os.getenv("SECURE_HSTS_SECONDS", "31536000"))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = _env_bool(
        "SECURE_HSTS_INCLUDE_SUBDOMAINS", "False"
    )
    SECURE_HSTS_PRELOAD = _env_bool("SECURE_HSTS_PRELOAD", "False")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {"class": "logging.StreamHandler"},
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "ollama": {"level": "DEBUG" if DEBUG else "INFO", "propagate": True},
    },
}
