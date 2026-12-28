"""Django settings for controle_interno project."""

from __future__ import annotations

import os
import socket
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

load_dotenv(BASE_DIR / ".env")


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_list(name: str, default: list[str]) -> list[str]:
    raw = os.getenv(name)
    if not raw:
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


SECRET_KEY = os.getenv(
    "DJANGO_SECRET_KEY",
    "django-insecure-$k7+92(aun91*6#t!+amj7m2b^)_z&^az5-f_0&@8et_dgb)s2",
)

DEBUG = _env_bool("DJANGO_DEBUG", default=True)

ALLOWED_HOSTS = _env_list(
    "DJANGO_ALLOWED_HOSTS",
    default=["localhost", "127.0.0.1", "0.0.0.0"],
)

CSRF_TRUSTED_ORIGINS = _env_list("DJANGO_CSRF_TRUSTED_ORIGINS", default=[])
for _origin in [
    "https://*.ngrok-free.dev",
    "https://*.ngrok-free.app",
    "https://plow-marbling-dancing.ngrok-free.dev",
    "http://plow-marbling-dancing.ngrok-free.dev",
]:
    if _origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_origin)

# Permite que o Django reconheca HTTPS quando servido atraves de tunel ou proxy reverso (Ngrok, Cloudflare, etc.)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
USE_X_FORWARDED_HOST = True


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "geral",
    "fazendaria",
    "accounts",
    "auditoria",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Serve /static/ em produção (Waitress não expõe STATIC_ROOT sozinho).
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "auditoria.middleware.CurrentRequestMiddleware",
    "core.middleware.BackupStatusFlashMiddleware",
]

ROOT_URLCONF = "controle_interno.urls"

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
                "core.context_processors.theme",
                "core.context_processors.sync_status",
                "accounts.context_processors.nivel_acesso",
            ],
        },
    },
]

WSGI_APPLICATION = "controle_interno.wsgi.application"


# Database engine is selectable via ``DB_ENGINE`` (default: sqlite). Existing
# installations keep working unchanged because SQLite remains the default; set
# ``DB_ENGINE=postgres`` in the ``.env`` only when migrating to PostgreSQL or
# Supabase. See core.services.db and the README migration section.
DB_ENGINE = os.getenv("DB_ENGINE", "sqlite").strip().lower()

if DB_ENGINE in {"postgres", "postgresql"}:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("DB_NAME", "controle_interno"),
            "USER": os.getenv("DB_USER", "postgres"),
            "PASSWORD": os.getenv("DB_PASSWORD", ""),
            "HOST": os.getenv("DB_HOST", "127.0.0.1"),
            "PORT": os.getenv("DB_PORT", "5432"),
            "CONN_MAX_AGE": _env_int("DB_CONN_MAX_AGE", 60),
            "OPTIONS": {
                "sslmode": os.getenv("DB_SSLMODE", "prefer"),
                "connect_timeout": _env_int("DB_CONNECT_TIMEOUT", 10),
            },
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
            "OPTIONS": {
                "timeout": 20,
            },
        }
    }


AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


LANGUAGE_CODE = "pt-br"
TIME_ZONE = "America/Sao_Paulo"
USE_I18N = True
USE_TZ = True


STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
    },
}

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"


DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "core:dashboard"
LOGOUT_REDIRECT_URL = "login"


# Security: only enforce HTTPS-oriented flags when explicitly enabled.
# Instalacoes na rede local (http://IP:8088) devem manter DJANGO_SECURE_SSL=false.
SECURE_SSL = _env_bool("DJANGO_SECURE_SSL", default=False)
if not DEBUG and SECURE_SSL:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 60 * 60 * 24 * 30
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"
elif not DEBUG:
    # Rede interna em HTTP: ainda aplica protecoes que nao exigem TLS.
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_REFERRER_POLICY = "same-origin"
    X_FRAME_OPTIONS = "DENY"


LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "[{asctime}] {levelname} {name}: {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.getenv("DJANGO_LOG_LEVEL", "INFO"),
    },
}


# Backup (Git privado) configuration. Read by core.management.commands.backup_git.
BACKUP_GIT_REMOTE = os.getenv(
    "BACKUP_GIT_REMOTE",
    "https://github.com/DanielRangel27/backups.git",
)
BACKUP_GIT_BRANCH = os.getenv("BACKUP_GIT_BRANCH", "main")
BACKUP_GIT_DIR = Path(os.getenv("BACKUP_GIT_DIR", BASE_DIR / "_backup_repo"))
BACKUP_GIT_TARGET_SUBDIR = os.getenv("BACKUP_GIT_TARGET_SUBDIR", "procuradoria")
# GitHub PAT (ou token equivalente) para fetch/push sem prompt interativo.
# Necessario quando o app roda como servico Windows (LocalSystem).
BACKUP_GIT_TOKEN = os.getenv("BACKUP_GIT_TOKEN", "").strip()
# Timeout (segundos) para cada comando git de rede/local; evita UI travada.
BACKUP_GIT_TIMEOUT_SECONDS = _env_int("BACKUP_GIT_TIMEOUT_SECONDS", 60)
BACKUP_GIT_AUTO_ON_PROCESS_CHANGE = _env_bool(
    "BACKUP_GIT_AUTO_ON_PROCESS_CHANGE",
    default=False,
)
BACKUP_GIT_AUTO_COOLDOWN_SECONDS = _env_int("BACKUP_GIT_AUTO_COOLDOWN_SECONDS", 120)
BACKUP_GIT_AUTO_COOLDOWN_STATE_FILE = Path(
    os.getenv("BACKUP_GIT_AUTO_COOLDOWN_STATE_FILE", BASE_DIR / ".backup_auto_last_run")
)


# Multi-node synchronization (read by core.services.sync_git).
# Each installation (server or workstation) runs locally and exchanges data
# through the shared private Git repository above. NODE_ID must be unique
# per machine so nodes never overwrite each other's snapshots.
SYNC_NODE_ID = os.getenv("SYNC_NODE_ID", socket.gethostname() or "node").strip() or "node"
# server | workstation. Only used for UI hints today; both roles sync the same way.
SYNC_NODE_ROLE = os.getenv("SYNC_NODE_ROLE", "workstation").strip() or "workstation"
SYNC_ENABLED = _env_bool("SYNC_ENABLED", default=False)
SYNC_INTERVAL_MINUTES = _env_int("SYNC_INTERVAL_MINUTES", 15)
# Subdirectory inside the backup repo where per-node snapshots are stored.
SYNC_NODES_SUBDIR = os.getenv("SYNC_NODES_SUBDIR", "nodes").strip() or "nodes"
# Local file tracking the last successful sync (timestamp + per-node hashes).
SYNC_STATE_FILE = Path(os.getenv("SYNC_STATE_FILE", BASE_DIR / ".sync_state.json"))
# Business models synchronized between nodes, in dependency order (catalogs
# first, then processes). Every model listed must expose ``atualizado_em``.
SYNC_MODELS = [
    "core.Procurador",
    "core.Setor",
    "core.Assunto",
    "core.TipoParecer",
    "fazendaria.ProcessoFazendaria",
    "geral.ProcessoGeral",
]


# Supabase connection URL (shared by legacy sync and offline backup).
SUPABASE_DB_URL = os.getenv("SUPABASE_DB_URL", "").strip()

# Offline backup to Supabase (read by core.services.supabase_backup). Safe
# default: disabled until explicitly enabled on the server.
SUPABASE_BACKUP_ENABLED = _env_bool("SUPABASE_BACKUP_ENABLED", default=False)
SUPABASE_BACKUP_RETENTION = _env_int("SUPABASE_BACKUP_RETENTION", 30)
# Business models only — never include auth.User (password hashes).
SUPABASE_BACKUP_MODELS = [
    "core.Procurador",
    "core.Setor",
    "core.Assunto",
    "core.TipoParecer",
    "fazendaria.ProcessoFazendaria",
    "geral.ProcessoGeral",
]
SUPABASE_BACKUP_STATE_FILE = Path(
    os.getenv("SUPABASE_BACKUP_STATE_FILE", BASE_DIR / ".supabase_backup_state.json")
)

# LEGACY / DEPRECATED: multi-node hub sync (core.services.sync_supabase).
# Keep false; prefer SUPABASE_BACKUP_ENABLED. Not removed yet.
SUPABASE_SYNC_ENABLED = _env_bool("SUPABASE_SYNC_ENABLED", default=False)
SUPABASE_SYNC_INTERVAL_SECONDS = _env_int("SUPABASE_SYNC_INTERVAL_SECONDS", 60)
SUPABASE_SYNC_FALLBACK_GIT = _env_bool("SUPABASE_SYNC_FALLBACK_GIT", default=True)
SUPABASE_SYNC_MODELS = [
    "auth.User",
    "core.Procurador",
    "core.Setor",
    "core.Assunto",
    "core.TipoParecer",
    "fazendaria.ProcessoFazendaria",
    "geral.ProcessoGeral",
]
SUPABASE_SYNC_STATE_FILE = Path(
    os.getenv("SUPABASE_SYNC_STATE_FILE", BASE_DIR / ".supabase_sync_state.json")
)


# Application version (single source of truth in ``controle_interno.version``).
# Used by the update checker to compare against the published manifest.
from controle_interno.version import __version__ as APP_VERSION  # noqa: E402

# Automatic update channel (read by core.services.updates). Disabled by default;
# the installer enables it and points ``UPDATE_MANIFEST_URL`` at a JSON manifest
# describing the latest published installer. When disabled nothing changes.
UPDATE_CHECK_ENABLED = _env_bool("UPDATE_CHECK_ENABLED", default=False)
UPDATE_MANIFEST_URL = os.getenv("UPDATE_MANIFEST_URL", "").strip()
# Seconds to wait for the manifest HTTP request before giving up.
UPDATE_CHECK_TIMEOUT_SECONDS = _env_int("UPDATE_CHECK_TIMEOUT_SECONDS", 15)
# Local file caching the result of the last update check (no network to read).
UPDATE_STATE_FILE = Path(
    os.getenv("UPDATE_STATE_FILE", BASE_DIR / ".update_state.json")
)
