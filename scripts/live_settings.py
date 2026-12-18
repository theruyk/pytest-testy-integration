"""Django settings override used by ``scripts/live-testy.sh``.

A throw-away, single-process TestY for the plugin's live tests: no Redis, no nginx, no
Celery worker. Everything else (database, API, permissions) is the real thing.
"""

import os
from urllib.parse import unquote, urlsplit

from testy.root.settings.common import *  # noqa: F403

_dsn = urlsplit(os.environ["TESTY_LIVE_PG_DSN"])  # postgresql://user:pass@host:port/dbname
_live_dir = os.environ["TESTY_LIVE_DIR"]

DEBUG = False
ALLOWED_HOSTS = ["*"]
CSRF_TRUSTED_ORIGINS: list[str] = []
SECRET_KEY = "live-tests-only-not-a-secret"

DATABASES["default"].update(  # noqa: F405
    NAME=_dsn.path.lstrip("/") or "testy",
    USER=unquote(_dsn.username or "testy"),
    PASSWORD=unquote(_dsn.password or ""),
    HOST=_dsn.hostname or "127.0.0.1",
    PORT=str(_dsn.port or 5432),
)

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
CELERY_BROKER_URL = "memory://"
CELERY_RESULT_BACKEND = "cache+memory://"
CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = False

MEDIA_ROOT = os.path.join(_live_dir, "media")
STATIC_ROOT = os.path.join(_live_dir, "static")
# Attachments are served by Django itself (there is no nginx in front).
TESTY_ALLOW_FILE_RESPONSE = True
