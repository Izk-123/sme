# config/settings.py
"""
Django settings for ChumaFlow.

Single settings file, environment-driven. Minimum .env for PRODUCTION:

    DEBUG=False
    SECRET_KEY=<strong-random-key>
    ALLOWED_HOSTS=yourdomain.com,www.yourdomain.com
    BASE_URL=https://yourdomain.com
    DB_NAME=...  DB_USER=...  DB_PASSWORD=...  DB_HOST=...  DB_PORT=...

Optional:
    USE_REDIS=True/False, REDIS_HOST, REDIS_PORT
    CSRF_TRUSTED_ORIGINS=https://yourdomain.com
    EMAIL_* , PAYCHANGU_* , WHATSAPP_* , SECURE_SSL_REDIRECT
    GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET
    STAFF_2FA_REQUIRED, WHATSAPP_OTP_TEMPLATE_*

Changes in this version (since the previous settings file):

  * DEBUG now defaults to False. A forgotten .env must fail safe.
  * BASE_URL is required in production (hard-fail if missing).
  * STATICFILES_STORAGE removed — Django 4.2–5.0 raise
    ImproperlyConfigured when both STORAGES and STATICFILES_STORAGE
    are set.
  * SECURE_BROWSER_XSS_FILTER removed — Django 4.0+ ignores it.
  * CACHES added so LandingPageView can memoise its three COUNTs.
  * Two-factor authentication added via django-otp (TOTP + static
    backup codes) for the staff console.
  * New middleware: DeviceSessionMiddleware + StaffConsoleMiddleware.
  * New settings: STAFF_2FA_REQUIRED, OTP_TOTP_ISSUER, OTP_TTL_SECONDS,
    DELETION_GRACE_DAYS, WHATSAPP_OTP_TEMPLATE_NAME,
    WHATSAPP_OTP_TEMPLATE_COPY_BUTTON.
  * Rate limiting: see the TODO at the bottom of this file. The
    project needs either django-axes (login/signup/verification)
    or an nginx limit_req zone in front of those endpoints. Not
    implemented here because it requires a pip install and a
    decision about the deployment topology.
"""

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name, default=False):
    val = os.getenv(name)
    if val is None:
        return default
    return val.strip().lower() in ("true", "1", "yes", "on")


def env_list(name, default=""):
    raw = os.getenv(name, default)
    return [item.strip() for item in raw.split(",") if item.strip()]


# =============================================================================
# 1. Security
# =============================================================================

# SAFER DEFAULT: missing .env is dev-ok-but-production-bad.
# A forgotten .env in production now fails closed with an error page
# instead of running with DEBUG=True (which leaks settings and
# stack traces to the public).
DEBUG = env_bool("DEBUG", default=False)

SECRET_KEY = os.getenv("SECRET_KEY")
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "django-insecure-dev-only-key-change-me"
    else:
        raise ValueError("SECRET_KEY must be set in .env when DEBUG=False")

ALLOWED_HOSTS = env_list("ALLOWED_HOSTS")
if not ALLOWED_HOSTS:
    if DEBUG:
        ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
    else:
        raise ValueError("ALLOWED_HOSTS must be set in .env when DEBUG=False")

CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

# BASE_URL is required in production — every verification link,
# invite link, and WhatsApp message depends on it, and the default
# localhost:8000 would silently send every user to a broken URL.
BASE_URL = os.getenv("BASE_URL", "" if not DEBUG else "http://localhost:8000")
if not DEBUG and not BASE_URL:
    raise ValueError("BASE_URL must be set in .env when DEBUG=False")


# =============================================================================
# 2. Applications
# =============================================================================

INSTALLED_APPS = [
    # Unfold admin theme (must come first)
    "unfold",
    "unfold.contrib.filters",
    "unfold.contrib.forms",

    # Django core
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",

    # Sites (allauth needs it for OAuth callback URLs)
    "django.contrib.sites",

    # Form rendering (needed by FORM_RENDERER below)
    "django.forms",

    # django-allauth — OAuth plumbing only
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",

    # django-otp — TOTP for staff 2FA + static backup codes
    "django_otp",
    "django_otp.plugins.otp_totp",
    "django_otp.plugins.otp_static",

    # Async
    "channels",

    # Custom apps
    "accounts",
    "subscriptions",
    "payments",
    "organizations",
    "customers",
    "sales",
    "expenses",
    "reports",
    "suppliers",
    "core",
]

UNFOLD = {
    "SITE_TITLE": "ChumaFlow",
    "SITE_HEADER": "ChumaFlow",
    "SITE_SYMBOL": "waves",
    "SHOW_HISTORY": True,
    "SHOW_VIEW_ON_SITE": True,
}

FORM_RENDERER = "django.forms.renderers.TemplatesSetting"


# =============================================================================
# 3. Authentication
# =============================================================================

AUTH_USER_MODEL = "accounts.User"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "post_login_router"
LOGOUT_REDIRECT_URL = "login"

AUTHENTICATION_BACKENDS = [
    "accounts.backends.IdentifierBackend",              # replaces ModelBackend (it extends it)
    "allauth.account.auth_backends.AuthenticationBackend",
]

PASSWORD_HASHERS = [                                     # ACCT-42: Argon2 first, old hashes upgrade at next sign-in
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2SHA1PasswordHasher",
]
PASSWORD_RESET_TIMEOUT = 60 * 60 * 24 * 3                # reset links: 3 days


# --- Sign-in rate limits (ACCT-13) -------------------------------------------
# These values are consumed by the sign-in throttle in accounts/. They cap
# how often a single identifier (email/phone) and a single IP can attempt
# authentication inside LOGIN_WINDOW_SECONDS.
LOGIN_MAX_ATTEMPTS_IDENTIFIER = 5
LOGIN_MAX_ATTEMPTS_IP = 30
LOGIN_WINDOW_SECONDS = 900


# --- Staff two-factor authentication (django-otp) ----------------------------
# Staff console login requires a TOTP challenge unless explicitly disabled.
# Defaults to True in production, False in DEBUG so local dev does not need
# an authenticator app.
STAFF_2FA_REQUIRED = env_bool("STAFF_2FA_REQUIRED", default=not DEBUG)
OTP_TOTP_ISSUER = "ChumaFlow"
OTP_TTL_SECONDS = 600                                    # 10-minute OTP challenge window


# --- Account deletion (grace window) -----------------------------------------
# Users can cancel a pending deletion within this many days before it is
# permanently executed by the cleanup task.
DELETION_GRACE_DAYS = 30


# --- WhatsApp-delivered auth codes (reset links, OTP) ------------------------
# Meta-approved WhatsApp template names used by the auth flows. Leave empty
# to disable WhatsApp delivery for that flow (email/SMS fallback applies).
WHATSAPP_RESET_TEMPLATE_NAME = os.getenv("WHATSAPP_RESET_TEMPLATE_NAME", "")
WHATSAPP_OTP_TEMPLATE_NAME = os.getenv("WHATSAPP_OTP_TEMPLATE_NAME", "")
# If the approved template includes a "copy code" button, set this True so
# the message payload adds the button component.
WHATSAPP_OTP_TEMPLATE_COPY_BUTTON = env_bool(
    "WHATSAPP_OTP_TEMPLATE_COPY_BUTTON", default=False
)


# --- django-allauth / OAuth --------------------------------------------------
SITE_ID = 1

ACCOUNT_LOGIN_METHODS = {"email"}
ACCOUNT_SIGNUP_FIELDS = ["email*", "password1*", "password2*"]
ACCOUNT_EMAIL_VERIFICATION = "none"
ACCOUNT_UNIQUE_EMAIL = True

ACCOUNT_ADAPTER = "accounts.adapters.ChumaFlowAccountAdapter"
SOCIALACCOUNT_ADAPTER = "accounts.adapters.ChumaFlowSocialAdapter"

SOCIALACCOUNT_AUTO_SIGNUP = True
SOCIALACCOUNT_EMAIL_AUTHENTICATION = False
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = False

SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "APP": {
            "client_id": os.getenv("GOOGLE_OAUTH_CLIENT_ID", ""),
            "secret": os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", ""),
            "key": "",
        },
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {
            "access_type": "online",
            "prompt": "select_account",
        },
        "OAUTH_PKCE_ENABLED": True,
    },
}


# =============================================================================
# 4. Middleware
# =============================================================================

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",

    # OTPMiddleware must come *after* AuthenticationMiddleware so
    # request.user is populated, and *before* any custom middleware that
    # inspects the OTP state (e.g. StaffConsoleMiddleware).
    "django_otp.middleware.OTPMiddleware",

    "allauth.account.middleware.AccountMiddleware",

    # Custom — order matters
    "core.middleware.CurrentMembershipMiddleware",
    "core.middleware.AuditContextMiddleware",
    "accounts.middleware.DeviceSessionMiddleware",
    "accounts.middleware.StaffConsoleMiddleware",
    "subscriptions.middleware.SubscriptionMiddleware",
    "core.middleware.ForcePasswordChangeMiddleware",
    "core.middleware.EmailVerificationMiddleware",

    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]


# =============================================================================
# 5. Channels
# =============================================================================

ASGI_APPLICATION = "config.asgi.application"

if env_bool("USE_REDIS", default=not DEBUG):
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {
                "hosts": [
                    (os.getenv("REDIS_HOST", "127.0.0.1"),
                     int(os.getenv("REDIS_PORT", 6379))),
                ],
                "capacity": 1500,
                "expiry": 10,
            },
        },
    }
else:
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        },
    }


# =============================================================================
# 6. Cache (used by LandingPageView and anything else that needs it)
# =============================================================================

if env_bool("USE_REDIS", default=not DEBUG):
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": (
                f"redis://{os.getenv('REDIS_HOST', '127.0.0.1')}:"
                f"{os.getenv('REDIS_PORT', 6379)}/1"
            ),
        },
    }
else:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "chumaflow-dev-cache",
        },
    }


# =============================================================================
# 7. URLs, templates, WSGI
# =============================================================================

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
                "core.context_processors.low_stock_processor",
                "core.context_processors.permissions_processor",
            ],
            "builtins": [
                "core.templatetags.money",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# =============================================================================
# 8. Database
# =============================================================================

_db_engine = os.getenv("DB_ENGINE", "").strip().lower()
if not _db_engine:
    _db_engine = "sqlite" if DEBUG else "postgresql"

if _db_engine == "postgresql":
    _db_name = os.getenv("DB_NAME")
    _db_user = os.getenv("DB_USER")
    _db_pass = os.getenv("DB_PASSWORD")

    _missing = [
        name for name, val in (
            ("DB_NAME", _db_name),
            ("DB_USER", _db_user),
            ("DB_PASSWORD", _db_pass),
        ) if not val
    ]
    if _missing and not DEBUG:
        raise ValueError(
            "PostgreSQL is the production database but these .env values "
            f"are missing: {', '.join(_missing)}"
        )

    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": _db_name,
            "USER": _db_user,
            "PASSWORD": _db_pass,
            "HOST": os.getenv("DB_HOST", "localhost"),
            "PORT": os.getenv("DB_PORT", "5432"),
            "CONN_MAX_AGE": 60,
            "OPTIONS": {"connect_timeout": 10},
        }
    }
else:
    # SQLite in production is refused unless explicitly allowed.
    # This catches a deploy where someone sets DB_ENGINE=sqlite by
    # accident and then loses data when the disk fills.
    if not DEBUG and not env_bool("ALLOW_SQLITE_IN_PROD", default=False):
        raise ValueError(
            "SQLite is not allowed in production. "
            "Set DB_ENGINE=postgresql, or set ALLOW_SQLITE_IN_PROD=True "
            "if you really mean it (pilot / single-server installs only)."
        )
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }


# =============================================================================
# 9. Password validation
# =============================================================================

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# =============================================================================
# 10. Internationalisation
# =============================================================================

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Blantyre"
USE_I18N = True
USE_TZ = True


# =============================================================================
# 11. Static and media
# =============================================================================

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

# Whitenoise storage in production. CompressedStaticFilesStorage (not
# the manifest variant) — a missing file 404s instead of raising
# ValueError → 500 when a template references a file that wasn't
# collected.
if not DEBUG:
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedStaticFilesStorage",
        },
    }
    # NO STATICFILES_STORAGE here. Setting it alongside STORAGES on
    # Django 4.2–5.0 raises ImproperlyConfigured and crashes start-up.


# =============================================================================
# 12. Email
# =============================================================================

if DEBUG:
    # Console backend in dev — signup works with no SMTP configured.
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = os.getenv("EMAIL_HOST", "mail.pritechmw.com")
    EMAIL_PORT = int(os.getenv("EMAIL_PORT", 465))
    EMAIL_USE_SSL = env_bool("EMAIL_USE_SSL", default=True)
    EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", default=False)
    EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER")
    EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD")
    DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", EMAIL_HOST_USER)

EMAIL_TIMEOUT = 10


# =============================================================================
# 13. PayChangu
# =============================================================================

PAYCHANGU_SECRET_KEY = os.getenv("PAYCHANGU_SECRET_KEY")
PAYCHANGU_WEBHOOK_SECRET = os.getenv("PAYCHANGU_WEBHOOK_SECRET")


# =============================================================================
# 14. WhatsApp Business API
# =============================================================================

WHATSAPP_PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID")
WHATSAPP_ACCESS_TOKEN = os.getenv("WHATSAPP_ACCESS_TOKEN")
WHATSAPP_VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN")
WHATSAPP_APP_SECRET = os.getenv("WHATSAPP_APP_SECRET")

WHATSAPP_API_VERSION = os.getenv("WHATSAPP_API_VERSION", "v23.0")
WHATSAPP_VERIFICATION_TEMPLATE_NAME = os.getenv(
    "WHATSAPP_VERIFICATION_TEMPLATE_NAME", ""
)
WHATSAPP_VERIFICATION_TEMPLATE_LANG = os.getenv(
    "WHATSAPP_VERIFICATION_TEMPLATE_LANG", "en_US"
)


# =============================================================================
# 15. Misc
# =============================================================================

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# =============================================================================
# 16. Security headers (production only)
# =============================================================================

if not DEBUG:
    CSRF_COOKIE_SECURE = True
    SESSION_COOKIE_SECURE = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_SSL_REDIRECT = env_bool("SECURE_SSL_REDIRECT", default=True)
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    # SECURE_BROWSER_XSS_FILTER was removed in Django 4.0. Deleting it
    # here; keeping it would be dead code.

# --- Subscription rules (SRS SUB-04, SUB-05, SUB-08) ---
TASTE_DAYS = int(os.getenv("TASTE_DAYS", 7))
GRACE_DAYS = int(os.getenv("GRACE_DAYS", 3))
TASTE_TRIGGER = os.getenv("TASTE_TRIGGER", "first_sale")   # or "signup"
TASTE_PLAN_SLUG = os.getenv("TASTE_PLAN_SLUG", "business")
FIRST_MONTH_DISCOUNT_PERCENT = int(os.getenv("FIRST_MONTH_DISCOUNT_PERCENT", 50))

# Audit log
TRUST_PROXY_HEADERS = env_bool("TRUST_PROXY_HEADERS", default=not DEBUG)   # behind our own nginx
AUDIT_RETENTION_DAYS = int(os.getenv("AUDIT_RETENTION_DAYS", 730))


# =============================================================================
# 17. Logging
# =============================================================================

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
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        "django.security": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
        "django.db.backends": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}


# =============================================================================
# 18. Rate limiting — TODO (deployment)
# =============================================================================
#
# The project has NO IP-based rate limiting on login, signup, verification,
# or webhooks. The identifier-level throttle (LOGIN_MAX_ATTEMPTS_IDENTIFIER,
# LOGIN_WINDOW_SECONDS) is handled in application code, but per-IP abuse
# and unauthenticated endpoint flooding are not covered. Two options:
#
#   Option A — django-axes
#     pip install django-axes
#     Add 'axes' to INSTALLED_APPS, 'axes.middleware.AxesMiddleware'
#     to the END of MIDDLEWARE (after AuthenticationMiddleware),
#     and 'axes.backends.AxesStandaloneBackend' as the first backend.
#     Configure AXES_LOCKOUT_CALLABLE and AXES_FAILURE_LIMIT.
#     Requires a migration to create the access-attempt table.
#
#   Option B — nginx limit_req
#     limit_req_zone $binary_remote_addr zone=login:10m rate=5r/m;
#     location = /accounts/login/ { limit_req zone=login burst=3 nodelay; }
#     Repeat for /accounts/signup/, /verify-email/*, /payments/webhooks/*.
#     Cheaper, but limited to per-IP.
#
# Pick one before the pilot.