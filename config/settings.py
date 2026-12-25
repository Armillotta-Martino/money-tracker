"""Django settings. Values that differ between PC and Raspberry Pi come from
environment variables (see .env.example)."""

import sys
import os
from pathlib import Path

from django.utils.translation import gettext_lazy as _

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)


def env_bool(name, default=False):
    return os.environ.get(name, str(default)).lower() in ("1", "true", "yes")


def env_list(name):
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


DEBUG = env_bool("DEBUG", True)
SECRET_KEY = os.environ.get("SECRET_KEY", "dev-only-not-secret")
if not DEBUG and SECRET_KEY == "dev-only-not-secret":
    raise RuntimeError("Set SECRET_KEY in the environment when DEBUG is off.")

# localhost is always allowed: the container health check and the tunnel on
# the same machine use it (the port is published on 127.0.0.1 only).
ALLOWED_HOSTS = env_list("ALLOWED_HOSTS") + ["localhost", "127.0.0.1"]
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "ledger",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.locale.LocaleMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "ledger.logs.RequestContextMiddleware",
    "ledger.middleware.UserLanguageMiddleware",
    "ledger.middleware.FxCacheMiddleware",
    "ledger.access.PageAccessMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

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
                "ledger.access.context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "db.sqlite3",
        "OPTIONS": {
            # WAL lets the app read while a backup or a write is running.
            "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
            "transaction_mode": "IMMEDIATE",
            # The nightly / 15-minute jobs and the website write at the same
            # time: wait up to 20 s for the lock instead of "database is locked".
            "timeout": 20,
        },
    }
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
     "OPTIONS": {"min_length": 10}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

LOGIN_URL = "login"
# Password guessing: refused for 15 minutes after too many wrong passwords
# (ledger/security.py), for the login page and /admin/.
# The standard backend stays listed after it: sessions opened before keep
# working (a session remembers its backend), and a locked login still stops at
# the first one (PermissionDenied ends the search).
AUTHENTICATION_BACKENDS = ["ledger.security.LockoutBackend",
                           "django.contrib.auth.backends.ModelBackend"]
# Shared by both web workers (login counters, browser-error limit).
CACHES = {"default": {"BACKEND": "django.core.cache.backends.filebased.FileBasedCache",
                      "LOCATION": str(DATA_DIR / "cache")}}
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "login"

# Stay logged in for 6 months on each phone.
SESSION_COOKIE_AGE = 60 * 60 * 24 * 180

LANGUAGE_CODE = "en"
LANGUAGES = [
    ("en", _("English")),
    ("it", _("Italian")),
    ("th", _("Thai")),
]
# Languages the admin added on the Languages page (ledger/languages.py): once
# their texts are built, data/languages.json lists them as ready.
def _added_languages():
    import json
    try:
        items = json.loads((DATA_DIR / "languages.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [(i["code"], i["name"]) for i in items
            if i.get("status") == "ready" and i["code"] not in ("en", "it", "th")]


LANGUAGES += _added_languages()
# data/locale first: texts of added languages and the admin's corrections win
# over the built-in translations.
LOCALE_PATHS = [DATA_DIR / "locale", BASE_DIR / "locale"]
USE_I18N = True
TIME_ZONE = os.environ.get("TIME_ZONE", "Asia/Bangkok")
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATIC_ROOT.mkdir(exist_ok=True)
STATICFILES_DIRS = [BASE_DIR / "static"]
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        if not DEBUG
        else "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}

# Uploaded bank statements are kept (not served publicly) for later checks.
MEDIA_ROOT = DATA_DIR / "media"
# A statement preview posts two fields per line; long statements have many lines.
DATA_UPLOAD_MAX_NUMBER_FIELDS = 20000

BACKUP_DIR = Path(os.environ.get("BACKUP_DIR", DATA_DIR / "backups"))
BACKUP_KEEP_DAYS = int(os.environ.get("BACKUP_KEEP_DAYS", "30"))

# Currencies offered in forms. Add more here when needed.
CURRENCIES = ["EUR", "THB", "USD"]

if not DEBUG:
    # Cloudflare terminates HTTPS and forwards plain HTTP through the tunnel.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    # Only reachable over https (Cloudflare): browsers must never try http.
    SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", str(30 * 24 * 3600)))


# Free-tier limits shown on the admin's Profile (Groq, openai/gpt-oss-120b).
AI_DAILY_TOKENS = int(os.environ.get("AI_DAILY_TOKENS", "200000"))
AI_DAILY_REQUESTS = int(os.environ.get("AI_DAILY_REQUESTS", "1000"))
# Of the daily tokens, this many are kept for voice entry: the background
# translations stop when only this much is left (about 20 voice entries).
AI_RESERVED_TOKENS = int(os.environ.get("AI_RESERVED_TOKENS", "40000"))

# -- Error log (ledger/logs.py) --------------------------------------------------
# Server errors with their traceback, security warnings and the app's warnings
# go to DATA_DIR/logs/app.log (small and rotated: the Pi runs on an SD card)
# and to the container's output. Each line says who and which page.
LOG_DIR = DATA_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"context": {"()": "ledger.logs.ContextFilter"}},
    "formatters": {
        "line": {"()": "ledger.logs.UTCFormatter",
                 "format": "%(asctime)s %(levelname)s %(name)s [%(where)s] %(message)s",
                 "datefmt": "%Y-%m-%d %H:%M:%S"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "level": "INFO",
                    "filters": ["context"], "formatter": "line"},
        "file": {"class": "logging.handlers.RotatingFileHandler", "level": "WARNING",
                 "filename": str(LOG_DIR / "app.log"), "maxBytes": 1024 * 1024,
                 "backupCount": 5, "encoding": "utf-8", "delay": True,
                 "filters": ["context"], "formatter": "line"},
        # One line per page opened or form sent (ledger.logs).
        "requests": {"class": "logging.handlers.RotatingFileHandler", "level": "INFO",
                     "filename": str(LOG_DIR / "requests.log"), "maxBytes": 2 * 1024 * 1024,
                     "backupCount": 5, "encoding": "utf-8", "delay": True,
                     "filters": ["context"], "formatter": "line"},
    },
    "root": {"handlers": ["console", "file"], "level": "WARNING"},
    "loggers": {
        # 500 errors (with traceback); 404s are WARNING and only noise from bots.
        "django.request": {"handlers": ["console", "file"], "level": "ERROR", "propagate": False},
        "django.security": {"handlers": ["console", "file"], "level": "WARNING", "propagate": False},
        "ledger": {"handlers": ["console", "file"], "level": "INFO", "propagate": False},
        "ledger.requests": {"handlers": ["requests"], "level": "INFO", "propagate": False},
    },
}
# Tests write no log (they trigger errors on purpose); they attach their own handlers.
if len(sys.argv) > 1 and sys.argv[1] == "test":
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    LOGGING["handlers"] = {"console": {"class": "logging.NullHandler"},
                           "file": {"class": "logging.NullHandler"},
                           "requests": {"class": "logging.NullHandler"}}
