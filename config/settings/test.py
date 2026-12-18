import os

os.environ.setdefault("DJANGO_SECRET_KEY", "test-secret-key-not-for-production-use-000000")
os.environ.setdefault("DATABASE_URL", "postgres://uwr:uwr@localhost:5432/uwr")

from .base import *  # noqa: E402, F403

PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
CELERY_TASK_ALWAYS_EAGER = True
REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] = []  # noqa: F405
