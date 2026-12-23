from django.core.management.utils import get_random_secret_key
from pathlib import Path
import os
import sys
import dj_database_url

from config.dev.settings import *

WSGI_APPLICATION = "config.do_app_platform.app.application"

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "8b78cd4a-85a1-4d48-b419-f2b4b62e2bc3")

DEBUG = False

# Comma-separated in DJANGO_ALLOWED_HOSTS; a leading dot allows every subdomain.
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv(
        "DJANGO_ALLOWED_HOSTS", "theulmg.com,www.theulmg.com,.ondigitalocean.app"
    ).split(",")
    if host.strip()
]

DEVELOPMENT_MODE = True

DATABASE_URL = os.environ.get("DATABASE_URL", None)

DATABASES = {
    "default": dj_database_url.parse(DATABASE_URL),
}

STATIC_URL = f"https://{AWS_S3_CUSTOM_DOMAIN}/{AWS_LOCATION}/"
# collectstatic uploads to the Spaces bucket that STATIC_URL serves. Django 5.1 dropped
# STATICFILES_STORAGE, so the backend has to be named in STORAGES. It uploads every file
# on every run (see ulmg/static_storage.py).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "ulmg.static_storage.SpacesStaticStorage"},
}

INSTALLED_APPS = INSTALLED_APPS + ["storages"]

# Long-lived sessions (6 months), sliding expiration
SESSION_COOKIE_AGE = 60 * 60 * 24 * 180
SESSION_SAVE_EVERY_REQUEST = True
SESSION_EXPIRE_AT_BROWSER_CLOSE = False

# Cookie/security for DO App Platform (served behind HTTPS proxy)
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
SESSION_COOKIE_DOMAIN = os.getenv('SESSION_COOKIE_DOMAIN', None)

# Django's default console handler only runs when DEBUG is on. This one always
# runs, so warnings and request errors (with tracebacks) reach the runtime logs.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "level": "WARNING",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "WARNING",
    },
}

# The engine is its own component; there is no local default here.
ENGINE_URL = os.environ.get("ENGINE_URL", None)
