"""Helpers for tests (no test runs from here)."""

from django.core.cache import caches
from django.core.cache.backends.locmem import LocMemCache

# A SECRET_KEY that backend.settings.prod accepts (50 characters or more, not a
# known one), for the tests that load the production settings in a subprocess.
# CI's own key (ci-only-not-a-secret) is too short for it. Public: tests only.
PRODUCTION_TEST_SECRET_KEY = "tests-only-production-settings-key-0123456789-abcdefghij"


def clear_local_caches(*aliases):
    """
    ``cache.clear()`` for tests, only on a LocMem cache. On django-redis it is
    a FLUSHDB of the whole Redis database, whatever the key prefix. pytest
    takes DJANGO_SETTINGS_MODULE from the environment over pytest.ini, and the
    docker-compose containers set it to dev: a test run there would wipe the
    shared cache (and the broker, if they share the database).
    """
    for alias in aliases or ("default",):
        cache = caches[alias]
        if not isinstance(cache, LocMemCache):
            raise AssertionError(
                f"Refusing to clear the {alias!r} cache: it is {type(cache).__name__}, not LocMemCache. "
                "Run the tests with DJANGO_SETTINGS_MODULE=backend.settings.ci."
            )
        cache.clear()
