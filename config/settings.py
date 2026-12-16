import ipaddress
import json
import os
import re
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlsplit

import dj_database_url
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
if os.environ.get("DJANGO_LOAD_DOTENV", "true").lower() in {"true", "1"}:
    env_path = BASE_DIR / ".env"
    if env_path.exists():
        load_dotenv(env_path)

ENVIRONMENT = os.environ.get("DJANGO_ENV", "").strip().lower()
if ENVIRONMENT not in {"development", "test", "production"}:
    raise ValueError("DJANGO_ENV must be set to development, test, or production")
IS_PRODUCTION = ENVIRONMENT == "production"


def _environment_bool(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized in {"true", "1"}:
        return True
    if normalized in {"false", "0"}:
        return False
    raise ValueError(f"{name} must be set to true or false")


def _is_valid_allowed_host(host):
    if not host or host != host.strip() or "*" in host or len(host) > 253 or "/" in host:
        return False
    if host.startswith("."):
        return False
    if host.startswith("[") and host.endswith("]"):
        try:
            ipaddress.ip_address(host[1:-1])
        except ValueError:
            return False
        return True
    if ":" in host:
        return False
    hostname = host[:-1] if host.endswith(".") else host
    if not hostname:
        return False
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        pass
    return all(
        re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
        for label in hostname.split(".")
    )


def _configured_redis_url(name, *, default=None, required=False):
    value = os.environ.get(name)
    if value is None:
        if required:
            raise ValueError(f"{name} must be explicitly configured outside development and test")
        value = default
    if not value or not value.strip():
        raise ValueError(f"{name} must be a non-empty Redis URL")
    try:
        parsed = urlsplit(value)
        valid_port = parsed.port is None or 1 <= parsed.port <= 65535
    except ValueError as exc:
        raise ValueError(f"{name} must be a valid Redis URL") from exc
    if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname or not valid_port:
        raise ValueError(f"{name} must be a valid redis:// or rediss:// URL")
    return value


DEBUG = _environment_bool("DJANGO_DEBUG", False)
if IS_PRODUCTION and DEBUG:
    raise ValueError("DJANGO_DEBUG must be false when DJANGO_ENV=production")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    raise ValueError("DJANGO_SECRET_KEY must be set")
if SECRET_KEY != SECRET_KEY.strip() or SECRET_KEY in {
    "replace-with-a-long-random-secret",
    "unsafe-development-key-change-me",
} or any(
    marker in SECRET_KEY.lower()
    for marker in ("replace-with-", "change-me", "changeme", "placeholder", "your-secret-key")
):
    raise ValueError("Replace the example or development DJANGO_SECRET_KEY")
if IS_PRODUCTION and len(SECRET_KEY) < 50:
    raise ValueError("DJANGO_SECRET_KEY must contain at least 50 characters in production")
if IS_PRODUCTION and len(set(SECRET_KEY)) < 8:
    raise ValueError("DJANGO_SECRET_KEY must not be a low-entropy repeated value in production")

raw_allowed_hosts = os.environ.get("DJANGO_ALLOWED_HOSTS")
if IS_PRODUCTION and not raw_allowed_hosts:
    raise ValueError("DJANGO_ALLOWED_HOSTS must be explicitly configured in production")
ALLOWED_HOSTS = [
    host.strip()
    for host in (
        raw_allowed_hosts if raw_allowed_hosts is not None else "localhost,127.0.0.1"
    ).split(",")
    if host.strip()
]
if IS_PRODUCTION and (
    not ALLOWED_HOSTS
    or len(ALLOWED_HOSTS) != len(raw_allowed_hosts.split(","))
    or any(not _is_valid_allowed_host(host) for host in ALLOWED_HOSTS)
):
    raise ValueError("DJANGO_ALLOWED_HOSTS must contain only explicit valid hostnames or IPs")

database_url = os.environ.get("DATABASE_URL")
if IS_PRODUCTION and not database_url:
    raise ValueError("DATABASE_URL must be explicitly configured as a PostgreSQL URL in production")
if not database_url:
    database_url = "sqlite:///" + str(BASE_DIR / "db.sqlite3").replace("\\", "/")
try:
    default_database = dj_database_url.parse(
        database_url,
        conn_max_age=60,
        conn_health_checks=True,
    )
except (TypeError, ValueError) as exc:
    raise ValueError("DATABASE_URL must be a valid database URL") from exc
if IS_PRODUCTION and (
    default_database["ENGINE"] != "django.db.backends.postgresql"
    or not default_database.get("NAME")
    or not default_database.get("HOST")
):
    raise ValueError("DATABASE_URL must identify an explicitly configured PostgreSQL database")

REDIS_URL = _configured_redis_url(
    "REDIS_URL",
    default="redis://localhost:6379/0",
    required=IS_PRODUCTION,
)
DJANGO_CACHE_URL = _configured_redis_url(
    "DJANGO_CACHE_URL",
    default=REDIS_URL,
    required=IS_PRODUCTION,
)

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

DJANGO_CORE_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "django_filters",
    "drf_spectacular",
]

FOUNDATION_APPS = [
    "apps.common",
    "apps.tenants",
    "apps.subscriptions",
]

# Pluggable Demo SaaS Applications (Safe to delete or disable)
ENABLE_DEMO_APPS = _environment_bool("DJANGO_ENABLE_DEMO_APPS", True)
DEMO_SAAS_APPS = [
    "apps.projects",  # TaskFlow demo product
    "apps.contacts",  # CRM contacts demo
    "apps.crm",  # SaaSForge general-purpose CRM
    "apps.crm_ai",  # AI intelligence layer for SaaSForge CRM
] if ENABLE_DEMO_APPS else []

INSTALLED_APPS = DJANGO_CORE_APPS + THIRD_PARTY_APPS + FOUNDATION_APPS + DEMO_SAAS_APPS

MIDDLEWARE = [
    "apps.common.middleware.RequestCorrelationMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "apps.common.middleware.SecurityHeadersMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "apps.tenants.middleware.TenantMiddleware",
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
            ],
        },
    },
]
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

DATABASES = {"default": default_database}
try:
    tenant_databases = json.loads(os.environ.get("DJANGO_TENANT_DATABASES", "{}"))
except json.JSONDecodeError as exc:
    raise ValueError("DJANGO_TENANT_DATABASES must be valid JSON") from exc
if not isinstance(tenant_databases, dict):
    raise ValueError("DJANGO_TENANT_DATABASES must be a JSON object of alias-to-URL entries")
for alias, database_url in tenant_databases.items():
    if alias == "default" or not isinstance(database_url, str):
        raise ValueError("Tenant database aliases must be non-default names with URL values")
    try:
        tenant_database = dj_database_url.parse(
            database_url,
            conn_max_age=60,
            conn_health_checks=True,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Tenant database URL for alias {alias!r} is invalid") from exc
    if IS_PRODUCTION and tenant_database["ENGINE"] != "django.db.backends.postgresql":
        raise ValueError(f"Tenant database URL for alias {alias!r} must use PostgreSQL")
    DATABASES[alias] = tenant_database

DATABASE_ROUTERS = ["apps.tenants.db_router.TenantDatabaseRouter"]
# App labels dynamically routed to isolated tenant databases.
# When replacing TaskFlow with your custom SaaS, configure your custom tenant app labels.
TENANT_DATABASE_APPS = {
    app.split(".")[-1]
    for app in DEMO_SAAS_APPS
}
DEFAULT_TENANT_ALIAS = os.environ.get("DJANGO_DEFAULT_TENANT_ALIAS", "default")
ALLOW_DEFAULT_TENANT = _environment_bool("DJANGO_ALLOW_DEFAULT_TENANT", False)
if IS_PRODUCTION and ALLOW_DEFAULT_TENANT:
    raise ValueError("DJANGO_ALLOW_DEFAULT_TENANT must be disabled outside debug mode")
TENANT_DATABASE_ADMIN_URL = os.environ.get("TENANT_DATABASE_ADMIN_URL")
TENANT_DOMAIN_SUFFIX = os.environ.get("TENANT_DOMAIN_SUFFIX", "localhost")

if DEBUG:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "django-boilerplate-development",
        }
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": DJANGO_CACHE_URL,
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
STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"] if (BASE_DIR / "static").exists() else []
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "apps.tenants.authentication.TenantJWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_THROTTLE_RATES": {
        "token_obtain": "5/min",
        "token_refresh": "30/min",
        "organization_create": "5/hour",
        "subscription_read": "60/min",
    },
}
PROJECT_NAME = os.environ.get("DJANGO_PROJECT_NAME", "Django Boilerplate").strip()
PROJECT_NAME = PROJECT_NAME or "Django Boilerplate"
SPECTACULAR_SETTINGS = {
    "TITLE": f"{PROJECT_NAME} API",
    "DESCRIPTION": os.environ.get(
        "DJANGO_API_DESCRIPTION",
        "Tenant-aware REST API starter.",
    ),
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=1),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
}

CELERY_BROKER_URL = REDIS_URL
CELERY_RESULT_BACKEND = REDIS_URL
CELERY_TIMEZONE = TIME_ZONE
CELERY_ENABLE_UTC = True
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60
CELERY_BEAT_SCHEDULE = {
    "expire-subscriptions-hourly": {
        "task": "apps.subscriptions.tasks.expire_subscriptions",
        "schedule": 60 * 60,
    },
    "process-crm-task-reminders": {
        "task": "apps.crm.tasks.process_due_crm_reminders",
        "schedule": 5 * 60,
    },
    "recompute-crm-ai-health-scores": {
        "task": "apps.crm_ai.tasks.recompute_tenant_health_scores",
        "schedule": 6 * 60 * 60,
    },
    "scan-stale-leads-workflows": {
        "task": "apps.crm_ai.tasks.scan_stale_leads_for_workflows",
        "schedule": 60 * 60,
    },
}

# Gemini / AI Infrastructure Configuration
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
AI_PROVIDER_MODE = os.environ.get("AI_PROVIDER_MODE", "auto").strip().lower()
if AI_PROVIDER_MODE not in {"auto", "live", "mock"}:
    raise ValueError("AI_PROVIDER_MODE must be set to auto, live, or mock")
GEMINI_MODEL_FAST = os.environ.get("GEMINI_MODEL_FAST", "gemini-3.5-flash-lite").strip()
GEMINI_MODEL_REASONING = os.environ.get("GEMINI_MODEL_REASONING", "gemini-3.5-flash").strip()
GEMINI_EMBEDDING_MODEL = os.environ.get("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001").strip()
try:
    GEMINI_EMBEDDING_DIM = int(os.environ.get("GEMINI_EMBEDDING_DIM", "768"))
    GEMINI_TIMEOUT_SECONDS = int(os.environ.get("GEMINI_TIMEOUT_SECONDS", "20"))
    GEMINI_MAX_RETRIES = int(os.environ.get("GEMINI_MAX_RETRIES", "2"))
except ValueError as exc:
    raise ValueError(
        "GEMINI_EMBEDDING_DIM, GEMINI_TIMEOUT_SECONDS, and GEMINI_MAX_RETRIES must be integers"
    ) from exc
if GEMINI_EMBEDDING_DIM < 64 or GEMINI_EMBEDDING_DIM > 3072:
    raise ValueError("GEMINI_EMBEDDING_DIM must be between 64 and 3072")

if IS_PRODUCTION:
    for required_security_setting in (
        "DJANGO_SECURE_SSL_REDIRECT",
        "DJANGO_SECURE_HSTS_SECONDS",
        "DJANGO_TRUST_X_FORWARDED_PROTO",
    ):
        if required_security_setting not in os.environ:
            raise ValueError(
                f"{required_security_setting} must be explicitly configured in production"
            )

SECURE_SSL_REDIRECT = not DEBUG and _environment_bool("DJANGO_SECURE_SSL_REDIRECT", False)
if IS_PRODUCTION and not SECURE_SSL_REDIRECT:
    raise ValueError("DJANGO_SECURE_SSL_REDIRECT must be true in production")
try:
    SECURE_HSTS_SECONDS = 0 if DEBUG else int(os.environ.get("DJANGO_SECURE_HSTS_SECONDS", "0"))
except ValueError as exc:
    raise ValueError("DJANGO_SECURE_HSTS_SECONDS must be a non-negative integer") from exc
if SECURE_HSTS_SECONDS < 0 or (IS_PRODUCTION and SECURE_HSTS_SECONDS == 0):
    raise ValueError("DJANGO_SECURE_HSTS_SECONDS must be positive in production")
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG and _environment_bool(
    "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
    False,
)
SECURE_HSTS_PRELOAD = not DEBUG and _environment_bool("DJANGO_SECURE_HSTS_PRELOAD", False)
TRUST_X_FORWARDED_PROTO = not DEBUG and _environment_bool(
    "DJANGO_TRUST_X_FORWARDED_PROTO",
    False,
)
if IS_PRODUCTION and TRUST_X_FORWARDED_PROTO:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "json": {
            "format": (
                '{"time":"%(asctime)s","level":"%(levelname)s",'
                '"logger":"%(name)s","message":"%(message)s"}'
            ),
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "json",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": os.environ.get("DJANGO_LOG_LEVEL", "INFO"),
    },
}
