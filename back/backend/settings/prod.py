import logging
import os
from urllib.parse import urlsplit

from django.conf import global_settings
from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F403
from .base import (
    AYRSHARE_BASE_URL, MEDIA_PUBLIC_BASE_URL, PAYMENTS_ALLOW_SIMULATED, PAYMENTS_PROVIDER, REST_FRAMEWORK,
    SECRET_KEY, UPLOAD_POST_BASE_URL, env,
)

# --- MODO PRODUCCIÓN ---
# ¡CRÍTICO! Nunca True en producción, o te pueden robar las claves.
DEBUG = False

# --- SECRET_KEY ---
# It signs the session tokens (SimpleJWT's SIGNING_KEY), the email verification
# links and the password reset tokens: whoever knows it can sign in as any user.
# Production refuses a missing key and any key that Django's `check --deploy`
# calls insecure (security.W009): one with the `django-insecure` prefix of
# startproject, shorter than 50 characters or with fewer than 5 different ones.
# That covers the public ones: base.py's default and the placeholder of
# back/.env.example (test_prod_settings reads it from the file).
_key_in_environment = os.environ.get('SECRET_KEY', '')
if _key_in_environment.startswith('$'):
    # django-environ reads `$name` as another variable: without one by that name,
    # SECRET_KEY quietly becomes base.py's default.
    raise ImproperlyConfigured(
        'SECRET_KEY starts with "$": django-environ reads that as the name of another variable, so the key '
        'you set is not the one Django gets. Use one without "$": '
        '`python3 -c "import secrets; print(secrets.token_urlsafe(50))"`.'
    )
if (
    not _key_in_environment
    or SECRET_KEY.startswith('django-insecure')
    or len(SECRET_KEY) < 50
    or len(set(SECRET_KEY)) < 5
):
    raise ImproperlyConfigured(
        'SECRET_KEY is missing or unsafe for production: it signs the sessions, so it must be a secret of '
        '50 characters or more, not the default nor the one of back/.env.example. Generate one with '
        '`python3 -c "import secrets; print(secrets.token_urlsafe(50))"`. Avoid "$" in it: '
        'docker compose reads `$name` in back/.env.prod as a variable unless the value is in single quotes.'
    )

# Leer hosts permitidos del .env (Ej: onecreator.app, api.onecreator.app)
ALLOWED_HOSTS = env.list('ALLOWED_HOSTS', default=[])

# --- CORS (Restrictivo) ---
# Solo permitir peticiones desde tu dominio frontend real
CORS_ALLOWED_ORIGINS = env.list('CORS_ALLOWED_ORIGINS', default=[])

# --- PROXIES ---
# Required: the per-IP attempt limits (login, refresh) read the client's
# address from X-Forwarded-For, NUM_PROXIES hops from the end. A wrong value
# lets a client forge its address (too high) or puts every user behind the
# same proxy in one bucket (0 behind a proxy). See back/.env.example.
if 'NUM_PROXIES' not in os.environ:
    raise ImproperlyConfigured(
        'NUM_PROXIES is required in production: the number of proxies in front of Django '
        'that add the client address to X-Forwarded-For (0 if Django gets the requests directly).'
    )
REST_FRAMEWORK = {**REST_FRAMEWORK, 'NUM_PROXIES': env.int('NUM_PROXIES')}

# --- EMAIL ---
# The account emails (sign-up, change of email, password reset:
# apps.users.email_verification) and the alerts to ADMINS send through this.
# Without it Django tries localhost:25: the sign-up and the change answer an
# error and nothing is sent. The links open FRONTEND_URL.
EMAIL_BACKEND = env('EMAIL_BACKEND', default='django.core.mail.backends.smtp.EmailBackend')
EMAIL_HOST = env('EMAIL_HOST', default='')
EMAIL_PORT = env.int('EMAIL_PORT', default=587)
EMAIL_HOST_USER = env('EMAIL_HOST_USER', default='')
EMAIL_HOST_PASSWORD = env('EMAIL_HOST_PASSWORD', default='')
EMAIL_USE_TLS = env.bool('EMAIL_USE_TLS', default=True)
EMAIL_USE_SSL = env.bool('EMAIL_USE_SSL', default=False)
# Seconds an SMTP call may take before the request gives up.
EMAIL_TIMEOUT = env.int('EMAIL_TIMEOUT', default=10)
_missing_email = [name for name in ('FRONTEND_URL', 'DEFAULT_FROM_EMAIL') if not os.environ.get(name)]
if EMAIL_BACKEND == 'django.core.mail.backends.smtp.EmailBackend' and not EMAIL_HOST:
    _missing_email.append('EMAIL_HOST')
if _missing_email:
    raise ImproperlyConfigured(
        f"Email is not configured for production: set {', '.join(_missing_email)} (see back/.env.example)."
    )

# --- PAGOS ---
# The simulated provider approves payments nobody made and credits their tokens.
# Production never runs it by accident: only a demo that asks for it with
# PAYMENTS_ALLOW_SIMULATED=True, and then it is logged at every start.
if PAYMENTS_PROVIDER == 'simulated':
    if not PAYMENTS_ALLOW_SIMULATED:
        raise ImproperlyConfigured(
            'PAYMENTS_PROVIDER=simulated approves payments without charging them. In production it needs '
            'PAYMENTS_ALLOW_SIMULATED=True (a demo only); leave PAYMENTS_PROVIDER empty otherwise.'
        )
    logging.getLogger('backend.settings').warning(
        'payments.simulated_provider_on PAYMENTS_ALLOW_SIMULATED is set: payments are approved without charging'
    )

# --- REDES (publicación) ---
# Every call to Ayrshare carries AYRSHARE_API_KEY and a workspace's Profile-Key: never over plain
# http. Another host (a stand-in for a rehearsal) has to be https too; http needs DEBUG, which
# production never has (backend.settings.dev).
_ayrshare = urlsplit(AYRSHARE_BASE_URL)
if _ayrshare.scheme != 'https' or not _ayrshare.hostname:
    raise ImproperlyConfigured(
        'AYRSHARE_BASE_URL must be an https URL in production (by default https://api.ayrshare.com/api); '
        'http is only for a local stand-in with DEBUG.'
    )
# The same for Upload-Post: every call carries UPLOAD_POST_API_KEY.
_upload_post = urlsplit(UPLOAD_POST_BASE_URL)
if _upload_post.scheme != 'https' or not _upload_post.hostname:
    raise ImproperlyConfigured(
        'UPLOAD_POST_BASE_URL must be an https URL in production (by default https://api.upload-post.com); '
        'http is only for a local stand-in with DEBUG.'
    )

# The local files' origin (without R2) goes to browsers and to the publishing provider: never plain http.
if MEDIA_PUBLIC_BASE_URL and urlsplit(MEDIA_PUBLIC_BASE_URL).scheme != 'https':
    raise ImproperlyConfigured(
        'MEDIA_PUBLIC_BASE_URL must be an https origin in production, or empty; http is only for a local setup.'
    )

# --- SEGURIDAD (Hardening) ---
# Django corre detrás de un reverse proxy del host que termina el TLS (ADR-006,
# documents/runbooks/deploy-vps.md). El proxy tiene que pisar X-Forwarded-Proto
# con el esquema real, y back/.env.prod lleva TRUST_X_FORWARDED_PROTO=True (base.py):
# solo así Django confía en ese header para saber si el pedido es HTTPS. Sin esa
# variable, con SECURE_SSL_REDIRECT prendido todo pedido se redirige a HTTPS sin fin.
# False solo para probar sin certificado (p. ej. un staging por IP).
SECURE_SSL_REDIRECT = env.bool('SECURE_SSL_REDIRECT', default=True)
SESSION_COOKIE_SECURE = env.bool('SESSION_COOKIE_SECURE', default=True)
CSRF_COOKIE_SECURE = env.bool('CSRF_COOKIE_SECURE', default=True)
SECURE_CONTENT_TYPE_NOSNIFF = True
# HSTS arranca en 0: una vez activado, los navegadores no vuelven a HTTP hasta
# que vence. Subirlo (p. ej. 31536000) cuando el dominio y el certificado estén firmes.
SECURE_HSTS_SECONDS = env.int('SECURE_HSTS_SECONDS', default=0)
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=False)
SECURE_HSTS_PRELOAD = env.bool('SECURE_HSTS_PRELOAD', default=False)

# --- ARCHIVOS ESTÁTICOS (WhiteNoise) ---
# gunicorn sirve los estáticos del admin y de la documentación de la API desde
# STATIC_ROOT (lo llena collectstatic al arrancar web). Los videos van a R2 por
# storage_service, no por el storage default, que queda como en base.py.
MIDDLEWARE = [*MIDDLEWARE]  # noqa: F405
MIDDLEWARE.insert(
    MIDDLEWARE.index('django.middleware.security.SecurityMiddleware') + 1,
    'whitenoise.middleware.WhiteNoiseMiddleware',
)
STORAGES = {
    **global_settings.STORAGES,
    'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
}

# --- CACHE ---
# Without CACHE_REDIS_URL, base.py leaves a LocMem cache per process: each
# gunicorn worker and container keeps its own plans list, throttles and locks.
# Logged now, while the settings load (before LOGGING applies: it goes to stderr).
if 'CACHE_REDIS_URL' not in os.environ:
    logging.getLogger('backend.settings').warning(
        "cache.not_shared CACHE_REDIS_URL is not set: CACHES falls back to a LocMemCache per process"
    )
