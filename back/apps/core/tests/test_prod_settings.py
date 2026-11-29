"""backend.settings.prod refuses to start without the settings production needs."""
import os
import secrets
import subprocess
import sys
from pathlib import Path

import pytest

from apps.core.testing import PRODUCTION_TEST_SECRET_KEY

BACK = Path(__file__).resolve().parents[3]

# What production needs on top of the CI environment; each test drops one.
PRODUCTION = {
    "SECRET_KEY": PRODUCTION_TEST_SECRET_KEY,
    "NUM_PROXIES": "1",
    "FRONTEND_URL": "https://app.example.com",
    "DEFAULT_FROM_EMAIL": "OneCreator <no-reply@example.com>",
    "EMAIL_HOST": "smtp.example.com",
}


def _load_prod(script=None, **overrides):
    if (BACK / ".env").exists():
        pytest.skip("back/.env would fill the missing variables")
    env = {key: value for key, value in os.environ.items() if key not in PRODUCTION and key != "AYRSHARE_BASE_URL"}
    env.update(PRODUCTION)
    env.update({"DJANGO_SETTINGS_MODULE": "backend.settings.prod"})
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    code = "import django; django.setup(); from django.conf import settings; " + (script or (
        "print(settings.REST_FRAMEWORK['NUM_PROXIES'], settings.EMAIL_HOST, settings.EMAIL_TIMEOUT, settings.FRONTEND_URL, "
        "settings.AYRSHARE_BASE_URL)"
    ))
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=BACK, capture_output=True, text=True)


def test_production_starts_with_its_settings():
    result = _load_prod()

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "1", "smtp.example.com", "10", "https://app.example.com", "https://api.ayrshare.com/api",
    ]


SECRET_KEY_REFUSED = "ImproperlyConfigured: SECRET_KEY is missing or unsafe for production"


def _example_secret_key():
    """The SECRET_KEY line of back/.env.example: whoever copies the file without changing it gets this one."""
    for line in (BACK / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.startswith("SECRET_KEY="):
            return line.removeprefix("SECRET_KEY=")
    raise AssertionError("back/.env.example has no SECRET_KEY line")


def test_production_needs_a_secret_key():
    """Without one, base.py's default would sign the sessions: it is in the repository."""
    result = _load_prod(SECRET_KEY=None)

    assert result.returncode != 0
    assert SECRET_KEY_REFUSED in result.stderr
    assert "secrets.token_urlsafe(50)" in result.stderr


@pytest.mark.parametrize("key", [
    "",
    # base.py's default.
    "django-insecure-temp-key-dev",
    # startproject's: long, but Django marks it as insecure (security.W009).
    "django-insecure-" + "k3v9q2x7m1p8z4w6r5t0y2u8i3o7a1s9d4f6g0h2j5",
    # CI's, and any other under 50 characters.
    "ci-only-not-a-secret",
    "x7Kp2" * 9 + "x7Kp",
    # 50 characters or more, but fewer than 5 different ones.
    "abcd" * 15,
])
def test_production_refuses_an_unsafe_secret_key(key):
    result = _load_prod(SECRET_KEY=key)

    assert result.returncode != 0
    assert SECRET_KEY_REFUSED in result.stderr


def test_production_refuses_the_secret_key_of_the_example_file():
    """back/.env.example is copied to start a deployment (docker-compose.prod.yml)."""
    key = _example_secret_key()

    result = _load_prod(SECRET_KEY=key)

    assert result.returncode != 0
    assert SECRET_KEY_REFUSED in result.stderr


def test_the_refusal_does_not_print_the_key():
    result = _load_prod(SECRET_KEY="una-clave-corta-que-nadie-debe-ver")

    assert SECRET_KEY_REFUSED in result.stderr
    assert "una-clave-corta-que-nadie-debe-ver" not in result.stderr


def test_production_names_a_key_that_starts_with_a_dollar_sign():
    """
    Review of #209: django-environ reads `$name` as another variable. Without one by that
    name the key became base.py's default, and the refusal said nothing about why.
    """
    key = "$" + secrets.token_urlsafe(50)

    result = _load_prod(SECRET_KEY=key)

    assert result.returncode != 0
    assert 'ImproperlyConfigured: SECRET_KEY starts with "$"' in result.stderr
    assert key[1:] not in result.stderr


def test_a_dollar_sign_inside_the_key_reaches_django_as_written():
    """Only a leading `$` is a reference for django-environ (compose's interpolation happens before)."""
    key = secrets.token_urlsafe(25) + "$abc" + secrets.token_urlsafe(25)

    result = _load_prod("import os; print(settings.SECRET_KEY == os.environ['SECRET_KEY'])", SECRET_KEY=key)

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "True"


def test_production_takes_the_key_its_message_tells_how_to_generate():
    result = _load_prod(SECRET_KEY=secrets.token_urlsafe(50))

    assert result.returncode == 0, result.stderr


def test_fifty_characters_are_enough():
    result = _load_prod(SECRET_KEY="x7Kp2" * 10)

    assert result.returncode == 0, result.stderr


def test_production_needs_num_proxies():
    result = _load_prod(NUM_PROXIES=None)

    assert result.returncode != 0
    assert "ImproperlyConfigured: NUM_PROXIES is required in production" in result.stderr


def test_production_trusts_x_forwarded_proto_only_when_asked():
    """TRUST_X_FORWARDED_PROTO (base.py) is opt-in in production too: without it nothing changes."""
    script = "print(settings.SECURE_PROXY_SSL_HEADER)"

    off = _load_prod(script, TRUST_X_FORWARDED_PROTO=None)
    on = _load_prod(script, TRUST_X_FORWARDED_PROTO="True")

    assert off.returncode == 0, off.stderr
    assert off.stdout.strip() == "None"
    assert on.returncode == 0, on.stderr
    assert on.stdout.strip() == "('HTTP_X_FORWARDED_PROTO', 'https')"


@pytest.mark.parametrize("missing", ["FRONTEND_URL", "DEFAULT_FROM_EMAIL", "EMAIL_HOST"])
def test_production_needs_the_email_settings(missing):
    result = _load_prod(**{missing: None})

    assert result.returncode != 0
    assert f"ImproperlyConfigured: Email is not configured for production: set {missing}" in result.stderr


def test_another_email_backend_does_not_need_an_smtp_host():
    result = _load_prod(EMAIL_HOST=None, EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend")

    assert result.returncode == 0, result.stderr


HARDENING = (
    "print(settings.SECURE_SSL_REDIRECT, settings.SESSION_COOKIE_SECURE, settings.CSRF_COOKIE_SECURE, "
    "settings.SECURE_HSTS_SECONDS, settings.SECURE_PROXY_SSL_HEADER[0])"
)


def test_production_forces_https_behind_the_proxy():
    result = _load_prod(HARDENING, TRUST_X_FORWARDED_PROTO="True")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["True", "True", "True", "0", "HTTP_X_FORWARDED_PROTO"]


def test_production_https_settings_come_from_the_environment():
    result = _load_prod(
        HARDENING,
        SECURE_SSL_REDIRECT="False",
        SESSION_COOKIE_SECURE="False",
        CSRF_COOKIE_SECURE="False",
        SECURE_HSTS_SECONDS="31536000",
        TRUST_X_FORWARDED_PROTO="True",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == ["False", "False", "False", "31536000", "HTTP_X_FORWARDED_PROTO"]


def test_production_serves_static_files_with_whitenoise():
    result = _load_prod(
        "m = settings.MIDDLEWARE; "
        "print(m[m.index('django.middleware.security.SecurityMiddleware') + 1]); "
        "print(settings.STORAGES['staticfiles']['BACKEND']); "
        "print(settings.STORAGES['default']['BACKEND'])"
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.split() == [
        "whitenoise.middleware.WhiteNoiseMiddleware",
        "whitenoise.storage.CompressedManifestStaticFilesStorage",
        "django.core.files.storage.FileSystemStorage",
    ]


def test_another_ayrshare_base_url_comes_from_the_environment():
    """Ensayo 5: a stand-in of Ayrshare for a rehearsal, over https in production."""
    result = _load_prod(AYRSHARE_BASE_URL="https://ayrshare-falso.example.com/api/")

    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[-1] == "https://ayrshare-falso.example.com/api"


@pytest.mark.parametrize("url", ["http://127.0.0.1:8765/api", "ftp://ayrshare.example.com/api", "https:///api", "api.ayrshare.com/api"])
def test_production_refuses_an_ayrshare_base_url_without_https(url):
    result = _load_prod(AYRSHARE_BASE_URL=url)

    assert result.returncode != 0
    assert "ImproperlyConfigured: AYRSHARE_BASE_URL must be an https URL in production" in result.stderr


def test_production_takes_an_https_media_origin():
    """Review of #192: the origin of the local files goes to browsers and to the publishing provider."""
    assert _load_prod(MEDIA_PUBLIC_BASE_URL="https://media.example.com/").returncode == 0

    result = _load_prod(MEDIA_PUBLIC_BASE_URL="http://media.example.com")

    assert result.returncode != 0
    assert "ImproperlyConfigured: MEDIA_PUBLIC_BASE_URL must be an https origin in production" in result.stderr


@pytest.mark.parametrize("value", ["localhost:8000", "ftp://media.example.com", "http://", "http://localhost:8000/media"])
def test_every_environment_refuses_a_media_origin_that_is_not_one(value):
    """Review of #192: `localhost:8000` gave http://<web>/localhost:8000/media/… instead of failing."""
    env = {key: val for key, val in os.environ.items() if key != "MEDIA_PUBLIC_BASE_URL"}
    env.update({"DJANGO_SETTINGS_MODULE": "backend.settings.ci", "MEDIA_PUBLIC_BASE_URL": value})
    code = "import django; django.setup(); from django.conf import settings; print(settings.MEDIA_PUBLIC_BASE_URL)"
    result = subprocess.run([sys.executable, "-c", code], env=env, cwd=BACK, capture_output=True, text=True)

    assert result.returncode != 0
    assert "ImproperlyConfigured: MEDIA_PUBLIC_BASE_URL=" in result.stderr
