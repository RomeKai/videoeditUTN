"""
Attempt limits of the admin's login (/admin/login/, apps.users.admin.AdminLoginForm).

They are the API login's (/api/token/, LoginView), with the same counters: the
password behind both doors is the same, so the guesses at one count at the other.
"""
from contextlib import contextmanager
from unittest import mock

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from .clocks import NOW, frozen_clocks
from .test_login_throttle import REDIS_DOWN, _refused

pytestmark = pytest.mark.django_db

ADMIN_LOGIN = "/admin/login/?next=/admin/"
API_LOGIN = "/api/token/"
LOCKED = "too_many_attempts"
WRONG = "invalid_login"


@pytest.fixture(autouse=True)
def frozen():
    """Time does not pass during a test of this file (clocks.frozen_clocks)."""
    with frozen_clocks():
        yield


@pytest.fixture
def staff(db):
    return get_user_model().objects.create_user(
        username="staff", email="staff@test.com", password="password", is_staff=True, is_superuser=True,
    )


@pytest.fixture
def no_ip_limit():
    """The per-IP limit (10/min) out of the way, to look at the per-account one."""
    with mock.patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"login": "1000/min"}):
        yield


@contextmanager
def later(seconds):
    """The clocks of frozen_clocks, `seconds` later: LoginFailureGuard's and DRF's throttle timer."""
    with mock.patch("time.time", return_value=NOW + seconds), \
            mock.patch.object(ScopedRateThrottle, "timer", return_value=NOW + seconds):
        yield


def _admin(ip, **extra):
    return Client(REMOTE_ADDR=ip, **extra)


def _admin_login(client, email="staff@test.com", password="otra"):
    """`signed_in`, or the code of the error the login form shows."""
    response = client.post(ADMIN_LOGIN, {"username": email, "password": password})
    if response.status_code == 302:
        assert response["Location"] == "/admin/"
        assert "_auth_user_id" in client.session
        return "signed_in"
    assert response.status_code == 200
    assert "_auth_user_id" not in client.session
    (error,) = response.context["form"].non_field_errors().as_data()
    return error.code


def _admin_error(client, password="password"):
    response = client.post(ADMIN_LOGIN, {"username": "staff@test.com", "password": password})
    return str(response.context["form"].non_field_errors()[0])


def _api_login(ip, email="staff@test.com", password="otra", **extra):
    api = APIClient(REMOTE_ADDR=ip, **extra)
    return api.post(API_LOGIN, {"email": email, "password": password}, format="json").status_code


def _attempt(door, ip, password="otra"):
    """A login of the staff account at `door`: `wrong`, `locked` or `signed_in`."""
    if door == "api":
        return {401: "wrong", 429: "locked", 200: "signed_in"}[_api_login(ip, password=password)]
    return {WRONG: "wrong", LOCKED: "locked", "signed_in": "signed_in"}[_admin_login(_admin(ip), password=password)]


def test_wrong_passwords_lock_the_admin_login_and_then_the_right_one_is_refused(staff, no_ip_limit):
    attacker = _admin("10.1.0.1")

    failures = [_admin_login(attacker) for _ in range(10)]
    right_password = _admin_login(attacker, password="password")

    assert failures == [WRONG] * 10
    assert right_password == LOCKED
    # The same sentence as the API's 429, with the wait of the window (15 minutes).
    message = _admin_error(attacker)
    assert message.startswith("Demasiados intentos. Probá de nuevo en ")
    assert message.endswith(" minutos.")
    # The owner, somewhere else, still signs in (the window is per account and IP).
    assert _admin_login(_admin("10.1.0.2"), password="password") == "signed_in"


def test_the_lock_ends_with_its_window(staff, no_ip_limit):
    attacker = _admin("10.1.1.1")
    locked = [_admin_login(attacker) for _ in range(10)] + [_admin_login(attacker, password="password")]

    # The next 15-minute window.
    with mock.patch("time.time", return_value=NOW + 15 * 60):
        later = _admin_login(attacker, password="password")

    assert locked == [WRONG] * 10 + [LOCKED]
    assert later == "signed_in"


@override_settings(LOGIN_FAILURE_RATES={"account_ip": "10/15m", "account": "5/h"})
def test_failures_spread_over_many_ips_lock_the_admin_login_everywhere(staff):
    failures = [_admin_login(_admin(f"10.1.2.{n}")) for n in range(5)]

    assert failures == [WRONG] * 5
    assert _admin_login(_admin("10.1.3.1"), password="password") == LOCKED


def test_the_admin_and_the_api_share_the_failures_of_an_account(staff, no_ip_limit):
    """Five guesses at each door are ten at the account: both doors lock."""
    api = [_api_login("10.1.4.1") for _ in range(5)]
    admin = [_admin_login(_admin("10.1.4.1")) for _ in range(5)]

    assert api == [401] * 5
    assert admin == [WRONG] * 5
    assert _api_login("10.1.4.1", password="password") == 429
    assert _admin_login(_admin("10.1.4.1"), password="password") == LOCKED


def test_failures_at_the_api_lock_the_admin_login(staff, no_ip_limit):
    """The reviewer's probe: the API locked after ten failures and the admin still let the right password in."""
    api = [_api_login("10.1.5.1") for _ in range(15)]

    assert api == [401] * 10 + [429] * 5
    assert _admin_login(_admin("10.1.5.1"), password="password") == LOCKED


def test_a_successful_admin_login_clears_the_failures_at_the_api(staff, no_ip_limit):
    first = [_api_login("10.1.6.1") for _ in range(9)]
    signed_in = _admin_login(_admin("10.1.6.1"), password="password")
    second = [_api_login("10.1.6.1") for _ in range(9)]

    assert first == second == [401] * 9
    assert signed_in == "signed_in"
    assert _api_login("10.1.6.1", password="password") == 200


def test_the_right_password_of_an_account_that_is_not_staff_clears_its_failures(user, no_ip_limit):
    """The admin refuses it all the same, but the password was right: as at the API, a good login clears."""
    client = _admin("10.1.7.1")
    first = [_admin_login(client, email="tester@test.com") for _ in range(9)]
    not_staff = _admin_login(client, email="tester@test.com", password="password")
    second = [_admin_login(client, email="tester@test.com") for _ in range(9)]

    assert first == second == [WRONG] * 9
    assert not_staff == WRONG
    # 18 failures and no lock: the right password cleared the first nine.
    assert _api_login("10.1.7.1", email="tester@test.com", password="password") == 200


def test_an_inactive_staff_account_counts_as_a_failure(staff, no_ip_limit):
    staff.is_active = False
    staff.save(update_fields=["is_active"])
    client = _admin("10.1.8.1")

    answers = [_admin_login(client, password="password") for _ in range(11)]

    assert answers == [WRONG] * 10 + [LOCKED]


def test_a_login_without_a_password_does_not_count(staff, no_ip_limit):
    client = _admin("10.1.9.1")

    for _ in range(12):
        response = client.post(ADMIN_LOGIN, {"username": "staff@test.com", "password": ""})
        assert response.status_code == 200
        assert response.context["form"].errors["password"]

    assert _admin_login(client, password="password") == "signed_in"


def test_another_spelling_of_the_email_shares_the_counters(staff, no_ip_limit):
    client = _admin("10.1.10.1")
    failures = [_admin_login(client, email="STAFF@test.com") for _ in range(10)]

    assert failures == [WRONG] * 10
    assert _admin_login(client, email="staff@TEST.com", password="password") == LOCKED


def test_the_admin_login_is_limited_per_ip(staff):
    attacker = _admin("10.1.11.1")

    answers = [_admin_login(attacker, email=f"nadie{n}@test.com") for n in range(10)]

    assert answers == [WRONG] * 10
    assert _admin_login(attacker, password="password") == LOCKED
    assert _admin_error(attacker).startswith("Demasiados intentos. Probá de nuevo en ")
    # Another address still signs in.
    assert _admin_login(_admin("10.1.11.2"), password="password") == "signed_in"


def test_the_admin_and_the_api_share_the_per_ip_limit(staff):
    api = [_api_login("10.1.12.1", email=f"nadie{n}@test.com") for n in range(5)]
    admin = [_admin_login(_admin("10.1.12.1"), email=f"otro{n}@test.com") for n in range(5)]

    assert api == [401] * 5
    assert admin == [WRONG] * 5
    assert _api_login("10.1.12.1", password="password") == 429
    assert _admin_login(_admin("10.1.12.1"), password="password") == LOCKED


def test_the_lock_is_logged_without_the_email(staff, no_ip_limit, caplog):
    client = _admin("10.1.13.1")
    for _ in range(10):
        _admin_login(client)

    with caplog.at_level("WARNING", logger="apps.users.admin"):
        assert _admin_login(client, password="password") == LOCKED

    (record,) = [r for r in caplog.records if r.name == "apps.users.admin"]
    assert record.getMessage().startswith("admin_login.throttled limit=account wait_seconds=")
    assert "staff" not in record.getMessage()


def test_the_admin_still_signs_in_and_shows_its_pages(staff):
    client = _admin("10.1.14.1")

    assert client.get("/admin/login/").status_code == 200
    assert _admin_login(client, password="password") == "signed_in"
    assert client.get("/admin/").status_code == 200
    assert client.get("/admin/users/user/").status_code == 200


@pytest.mark.parametrize("owner_door", ["api", "admin"])
@pytest.mark.parametrize("attacker_door", ["api", "admin"])
def test_one_ip_that_keeps_guessing_does_not_lock_the_owner_out_everywhere(staff, attacker_door, owner_door):
    """
    Review of #209: ten a minute from one IP for ten minutes, under its per-IP limit. Its
    window (10 every 15 minutes) refuses all but the first ten. Those refused attempts check
    no password, so they are given back: before, they filled the account's window (100 an
    hour) and the owner was refused from any IP, at both doors, until the hour ended.
    """
    answers = []
    for minute in range(10):
        with later(60 * minute):
            answers += [_attempt(attacker_door, "10.1.20.1") for _ in range(10)]

    with later(60 * 10):
        owner = _attempt(owner_door, "10.1.21.1", password="password")
        attacker = _attempt(attacker_door, "10.1.20.1", password="password")

    assert answers == ["wrong"] * 10 + ["locked"] * 90
    assert owner == "signed_in"
    # The attacker's own window still refuses, also the right password.
    assert attacker == "locked"


def test_ten_ips_with_ten_failures_each_still_lock_the_account(staff):
    """Giving back the refused attempts keeps the per-account window: 100 failures an hour lock it."""
    failures = []
    for n in range(10):
        with later(60 * n):
            failures += [_attempt("admin" if n % 2 else "api", f"10.1.22.{n}") for _ in range(10)]

    with later(60 * 10):
        owner = _attempt("admin", "10.1.23.1", password="password")

    assert failures == ["wrong"] * 100
    assert owner == "locked"


def test_a_post_without_the_csrf_token_is_refused_and_not_counted(staff):
    client = _admin("10.1.24.1", enforce_csrf_checks=True)
    assert client.get(ADMIN_LOGIN).status_code == 200

    refused = [
        client.post(ADMIN_LOGIN, {"username": "staff@test.com", "password": "otra"}).status_code for _ in range(12)
    ]
    # With the token, the right password: neither the per-IP limit (10 a minute) nor the account's counted those.
    signed_in = client.post(ADMIN_LOGIN, {
        "username": "staff@test.com", "password": "password", "csrfmiddlewaretoken": client.cookies["csrftoken"].value,
    })

    assert refused == [403] * 12
    assert signed_in.status_code == 302
    assert "_auth_user_id" in client.session


def test_behind_a_proxy_the_admin_and_the_api_share_the_clients_ip_bucket(staff):
    """With NUM_PROXIES=1 both doors count the client of X-Forwarded-For, not the proxy."""
    proxy = "10.1.25.254"
    client = {"HTTP_X_FORWARDED_FOR": "203.0.113.5"}
    neighbour = {"HTTP_X_FORWARDED_FOR": "198.51.100.7"}
    with override_settings(REST_FRAMEWORK={**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}):
        api = [_api_login(proxy, email=f"nadie{n}@test.com", **client) for n in range(5)]
        admin = [_admin_login(_admin(proxy, **client), email=f"otro{n}@test.com") for n in range(5)]
        blocked = (_api_login(proxy, password="password", **client),
                   _admin_login(_admin(proxy, **client), password="password"))
        # Another client behind the same proxy has its own bucket.
        elsewhere = (_admin_login(_admin(proxy, **neighbour), password="password"),
                     _api_login(proxy, password="password", **neighbour))

    assert api == [401] * 5
    assert admin == [WRONG] * 5
    assert blocked == (429, LOCKED)
    assert elsewhere == ("signed_in", 200)


def test_with_redis_down_the_admin_login_still_locks_the_account_in_this_process(staff, no_ip_limit):
    attacker = _admin("10.1.26.1")
    with override_settings(CACHES=REDIS_DOWN), _refused():
        failures = [_admin_login(attacker) for _ in range(10)]
        blocked = _admin_login(attacker, password="password")
        elsewhere = _admin_login(_admin("10.1.26.2"), password="password")

    assert failures == [WRONG] * 10
    assert blocked == LOCKED
    assert elsewhere == "signed_in"


def test_with_redis_down_the_admin_login_is_still_limited_per_ip(staff):
    attacker = _admin("10.1.26.3")
    with override_settings(CACHES=REDIS_DOWN), _refused():
        answers = [_admin_login(attacker, email=f"nadie{n}@test.com") for n in range(10)]
        blocked = _admin_login(attacker, password="password")

    assert answers == [WRONG] * 10
    assert blocked == LOCKED
