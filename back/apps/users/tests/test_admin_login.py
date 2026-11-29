"""
Attempt limits of the admin's login (/admin/login/, apps.users.admin.AdminLoginForm).

They are the API login's (/api/token/, LoginView), with the same counters: the
password behind both doors is the same, so the guesses at one count at the other.
"""
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from .clocks import NOW, frozen_clocks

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


def _admin(ip):
    return Client(REMOTE_ADDR=ip)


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


def _api_login(ip, email="staff@test.com", password="otra"):
    return APIClient(REMOTE_ADDR=ip).post(API_LOGIN, {"email": email, "password": password}, format="json").status_code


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
