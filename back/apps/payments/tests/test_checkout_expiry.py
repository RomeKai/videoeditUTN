"""
A checkout nobody pays expires (services/payments.py · expire_checkouts, run
by the beat task): PAYMENTS_CHECKOUT_TTL_SECONDS after its provider call
started, the payment is rejected and its checkout closed, decided again under
the locked rows. A confirmation after that is a late payment, never a second
settlement; an abandoned plan checkout stops capping the seats; and an expired
checkout is never handed out again.
"""
import threading
import time
from datetime import timedelta
from unittest import mock

import pytest
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone

from apps.payments.models import Payment
from apps.payments.services import payments as payments_service
from apps.payments.services.payment_providers import SimulatedProvider
from apps.payments.services.payments import CHECKOUT_FAILED, _replay, payment_pending_message, settle_payment
from apps.payments.tasks import apply_due_plan_changes as beat_task
from apps.users.models import Workspace, WorkspaceMember
from apps.users.seats import check_seat_for_accept

from .billing_helpers import FRONT, SIMULATED, client_for, join, make_user, owner_with_workspace, set_plan

pytestmark = pytest.mark.django_db

CHANGE = '/api/v1/subscription/change/'
PURCHASES = '/api/v1/token-purchases/'
DAY = 24 * 60 * 60
EXPIRED = 'El checkout venció sin que se pagara.'


@pytest.fixture
def owner(seeded_plans):
    return owner_with_workspace()


def open_plan_checkout(user, plan):
    response = client_for(user).post(CHANGE, {'plan_id': str(plan.pk)}, format='json')
    assert response.status_code == 200 and response.json()['checkout_url'], response.json()
    return Payment.objects.get(status='pending', plan=plan)


def opened_ago(payment, hours, created_hours=None):
    now = timezone.now()
    Payment.objects.filter(pk=payment.pk).update(
        checkout_started_at=now - timedelta(hours=hours),
        created_at=now - timedelta(hours=created_hours if created_hours is not None else hours),
    )


def reload(workspace):
    return Workspace.objects.get(pk=workspace.pk)


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
@pytest.mark.parametrize('hours, created_hours, expires', [
    (25, None, True),
    (1, None, False),
    # Measured from when its provider call started, not from when the row was created.
    (1, 30, False),
])
def test_the_beat_task_rejects_a_plan_checkout_only_past_its_lifetime(owner, seeded_plans, caplog, hours, created_hours, expires):
    caplog.set_level('INFO')
    user, workspace = owner
    payment = open_plan_checkout(user, seeded_plans['Pro'])
    opened_ago(payment, hours, created_hours)

    with mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        beat_task()

    payment.refresh_from_db()
    assert reload(workspace).subscription_plan == seeded_plans['Gratis']
    if expires:
        assert (payment.status, payment.failure_reason, payment.checkout_url) == ('rejected', EXPIRED, '')
        # Closed at the provider with what the locked row says.
        assert cancel.call_count == 1
        assert cancel.call_args.args[0].provider_reference == payment.provider_reference != ''
        assert f'payments.checkout_expired payment={payment.pk}' in caplog.text
        assert 'expired_checkouts=1' in caplog.text
    else:
        assert payment.status == 'pending' and payment.checkout_url
        assert cancel.call_count == 0
        assert 'payments.checkout_expired' not in caplog.text


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_an_abandoned_token_checkout_expires_too_and_keeps_its_key(owner):
    user, workspace = owner
    first = client_for(user).post(
        PURCHASES, {'package_id': 'pack-1000', 'return_url': f'{FRONT}/uso/comprar/resultado'}, format='json',
        HTTP_IDEMPOTENCY_KEY='envio-1',
    ).json()
    payment = Payment.objects.get(pk=first['id'])
    opened_ago(payment, 25)

    with mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        beat_task()

    payment.refresh_from_db()
    assert (payment.status, payment.idempotency_key) == ('rejected', 'envio-1')
    assert cancel.call_count == 1
    assert workspace.wallet.available_balance == 0


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_a_confirmation_after_the_expiry_is_a_late_payment(owner, seeded_plans, caplog):
    user, workspace = owner
    payment = open_plan_checkout(user, seeded_plans['Pro'])
    opened_ago(payment, 25)
    with mock.patch.object(SimulatedProvider, 'cancel_checkout'):
        beat_task()

    _, changed = settle_payment(payment.pk, approved=True)

    assert changed is False
    payment.refresh_from_db()
    assert payment.status == 'rejected'
    assert reload(workspace).subscription_plan == seeded_plans['Gratis']
    assert f'payment.late_paid payment={payment.pk} workspace={workspace.pk}' in caplog.text


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_after_the_expiry_invitations_use_the_current_plans_seats_again(owner, seeded_plans):
    user, workspace = owner
    set_plan(workspace, seeded_plans['Pro'], renews_at=timezone.now() + timedelta(days=10))
    for name in ('m0', 'm1', 'm2'):
        join(reload(workspace), make_user(name))  # 4 seats; Creador has 5, Pro 10
    payment = open_plan_checkout(user, seeded_plans['Creador'])
    join(reload(workspace), make_user('n0'), status=WorkspaceMember.Status.PENDING)
    newcomer = make_user('n1')
    # The refusal says what the person can do: pay it, or cancel it by keeping the current plan in Planes.
    with pytest.raises(ValidationError, match=r"Estás pasando al plan 'Creador', que permite 5 miembros\. Hay un pago en curso: terminalo, o elegí «Seguir con Pro» en Planes para cancelarlo\."):
        join(reload(workspace), newcomer, status=WorkspaceMember.Status.PENDING)

    opened_ago(payment, 25)
    with mock.patch.object(SimulatedProvider, 'cancel_checkout'):
        beat_task()

    join(reload(workspace), newcomer, status=WorkspaceMember.Status.PENDING)
    assert WorkspaceMember.objects.filter(workspace=workspace).count() == 6
    assert reload(workspace).subscription_plan == seeded_plans['Pro']


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
@pytest.mark.parametrize('state, waits', [
    ('open', True),
    ('opening', True),
    # The beat task has not run yet in these two.
    ('expired', False),
    ('lost', False),
])
def test_a_plan_payment_caps_the_seats_exactly_while_planes_shows_it(
    owner, seeded_plans, state, waits, django_capture_on_commit_callbacks,
):
    """
    One rule (subscriptions.waiting_plan_payment). Before, a checkout that
    expired kept the 5 seats of Creador until the beat ran: Miembros said
    «pending_payment Creador» and inviting pointed to a «Seguir con Pro»
    that Planes no longer offered.
    """
    user, workspace = owner
    set_plan(workspace, seeded_plans['Pro'], renews_at=timezone.now() + timedelta(days=10))
    for name in ('m0', 'm1', 'm2', 'm3'):
        join(reload(workspace), make_user(name))  # 5 seats; Creador has 5, Pro 10
    payment = open_plan_checkout(user, seeded_plans['Creador'])
    now = timezone.now()
    started = {
        'open': now - timedelta(hours=1),
        'opening': now - timedelta(seconds=10),
        'expired': now - timedelta(hours=25),
        # Its provider call started over twice PAYMENTS_PROVIDER_TIMEOUT_SECONDS ago and never stored a checkout.
        'lost': now - timedelta(minutes=5),
    }[state]
    url = payment.checkout_url if state in ('open', 'expired') else ''
    Payment.objects.filter(pk=payment.pk).update(checkout_url=url, checkout_started_at=started)
    api = client_for(user)

    shown = api.get('/api/v1/subscription/').json()['pending_payment']
    members = api.get(f'/api/v1/workspaces/{workspace.pk}/members/').json()

    assert members['seats_used'] == 5
    if waits:
        assert shown['id'] == str(payment.pk)
        assert (members['max_members'], members['limited_by']['reason'], members['limited_by']['plan_name']) == (
            5, 'pending_payment', 'Creador',
        )
        with pytest.raises(ValidationError, match='«Seguir con Pro» en Planes'):
            join(reload(workspace), make_user('n0'), status=WorkspaceMember.Status.PENDING)
        return
    assert shown is None
    assert (members['max_members'], members['limited_by']) == (10, None)
    # Planes and Miembros only read: the payment still waits for the beat task.
    payment.refresh_from_db()
    assert payment.status == 'pending'

    # Giving a seat rejects it first, as the beat task would, and closes its checkout once that commits.
    with mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        with django_capture_on_commit_callbacks(execute=True):
            join(reload(workspace), make_user('n0'), status=WorkspaceMember.Status.PENDING)
            assert cancel.call_count == 0
        assert cancel.call_count == 1
    payment.refresh_from_db()
    assert (payment.status, payment.failure_reason) == ('rejected', {'expired': EXPIRED, 'lost': CHECKOUT_FAILED}[state])
    assert reload(workspace).subscription_plan == seeded_plans['Pro']
    assert WorkspaceMember.objects.filter(workspace=workspace).count() == 6


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_paying_an_expired_checkout_after_its_seats_were_given_is_a_late_payment(
    owner, seeded_plans, caplog, django_capture_on_commit_callbacks,
):
    """
    Before the beat task runs: Pro (10 seats) with 5 taken pays Creador (5),
    its checkout expires, 5 more are invited and join, and then someone pays
    the old checkout. Before, Creador applied with 10 active members out of
    5, past the SeatsExceeded that change_plan answers. Now the invitation
    rejects the payment first: paying it is late and the plan stays Pro.
    """
    caplog.set_level('INFO')
    user, workspace = owner
    set_plan(workspace, seeded_plans['Pro'], renews_at=timezone.now() + timedelta(days=10))
    for name in ('m0', 'm1', 'm2', 'm3'):
        join(reload(workspace), make_user(name))
    payment = open_plan_checkout(user, seeded_plans['Creador'])
    opened_ago(payment, 25)
    api = client_for(user)

    with mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        with django_capture_on_commit_callbacks(execute=True):
            invited = api.post(
                f'/api/v1/workspaces/{workspace.pk}/invitations/',
                {'emails': [f'n{i}@example.com' for i in range(5)], 'role': 'editor'}, format='json',
            )
    assert invited.status_code == 201, invited.json()
    assert cancel.call_count == 1
    payment.refresh_from_db()
    assert (payment.status, payment.failure_reason) == ('rejected', EXPIRED)
    assert f'subscription.lapsed_payment_rejected workspace={workspace.pk} payment={payment.pk}' in caplog.text
    # They accept: seats.check_seat_for_accept with the workspace locked, as the accept endpoint does.
    for i, member in enumerate(WorkspaceMember.objects.filter(workspace=workspace, status=WorkspaceMember.Status.PENDING)):
        member.user = make_user(f'n{i}')
        check_seat_for_accept(reload(workspace), member)
        member.status = WorkspaceMember.Status.ACTIVE
        member.save(update_fields=['user', 'status'])

    paid = api.post(f'{PURCHASES}{payment.pk}/simulate/', {'approved': True}, format='json')

    assert paid.json()['status'] == 'rejected'
    assert f'payment.late_paid payment={payment.pk}' in caplog.text
    workspace = reload(workspace)
    assert workspace.subscription_plan == seeded_plans['Pro']
    assert WorkspaceMember.objects.filter(workspace=workspace, status=WorkspaceMember.Status.ACTIVE).count() == 10
    assert 'subscription.over_member_limit' not in caplog.text


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_accepting_an_invitation_rejects_an_expired_plan_payment_too(owner, seeded_plans):
    """The invitation was made while the checkout was open; it is accepted after it expired."""
    user, workspace = owner
    set_plan(workspace, seeded_plans['Pro'], renews_at=timezone.now() + timedelta(days=10))
    for name in ('m0', 'm1', 'm2'):
        join(reload(workspace), make_user(name))
    payment = open_plan_checkout(user, seeded_plans['Creador'])
    invited = join(reload(workspace), make_user('n0'), status=WorkspaceMember.Status.PENDING)  # 5 seats: fits Creador
    opened_ago(payment, 25)

    with mock.patch.object(SimulatedProvider, 'cancel_checkout'):
        check_seat_for_accept(reload(workspace), invited)

    payment.refresh_from_db()
    assert (payment.status, payment.failure_reason) == ('rejected', EXPIRED)
    _, changed = settle_payment(payment.pk, approved=True)
    assert changed is False
    assert reload(workspace).subscription_plan == seeded_plans['Pro']


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_a_seat_refused_in_a_transaction_that_rolls_back_leaves_the_payment_to_the_beat(
    owner, seeded_plans, django_capture_on_commit_callbacks,
):
    """The pre_save signal inside the caller's transaction: refused, it rolls back the rejection too, and closes nothing."""
    user, workspace = owner
    set_plan(workspace, seeded_plans['Pro'], renews_at=timezone.now() + timedelta(days=10))
    for i in range(9):
        join(reload(workspace), make_user(f'm{i}'))  # Pro's 10 seats, all taken
    payment = open_plan_checkout(user, seeded_plans['Estudio'])
    opened_ago(payment, 25)

    with mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        with django_capture_on_commit_callbacks(execute=True):
            with pytest.raises(ValidationError, match="Tu plan 'Pro' solo permite 10 miembros"):
                with transaction.atomic():
                    join(reload(workspace), make_user('n0'), status=WorkspaceMember.Status.PENDING)

    assert cancel.call_count == 0
    payment.refresh_from_db()
    assert payment.status == 'pending'
    with mock.patch.object(SimulatedProvider, 'cancel_checkout'):
        beat_task()
    payment.refresh_from_db()
    assert (payment.status, payment.failure_reason) == ('rejected', EXPIRED)


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_the_same_plan_past_its_checkout_lifetime_gets_a_new_checkout(owner, seeded_plans):
    """Before the beat runs: an expired checkout is never handed out again (paying it would be a late payment)."""
    user, workspace = owner
    old = open_plan_checkout(user, seeded_plans['Pro'])
    opened_ago(old, 25)

    with mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        response = client_for(user).post(CHANGE, {'plan_id': str(seeded_plans['Pro'].pk)}, format='json')

    old.refresh_from_db()
    assert (old.status, old.failure_reason) == ('rejected', EXPIRED)
    assert cancel.call_count == 1 and cancel.call_args.args[0].pk == old.pk
    new = Payment.objects.get(workspace=workspace, status='pending')
    assert new.pk != old.pk
    assert response.json()['checkout_url'] == new.checkout_url


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_a_replay_past_the_checkout_lifetime_answers_the_purchase_rejected(owner):
    user, _ = owner

    def buy():
        return client_for(user).post(
            PURCHASES, {'package_id': 'pack-1000', 'return_url': f'{FRONT}/uso/comprar/resultado'}, format='json',
            HTTP_IDEMPOTENCY_KEY='envio-1',
        )

    first = buy().json()
    opened_ago(Payment.objects.get(pk=first['id']), 25)

    with mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        replay = buy()

    assert replay.status_code == 201
    assert (replay.json()['id'], replay.json()['status'], replay.json()['checkout_url']) == (first['id'], 'rejected', None)
    assert cancel.call_count == 1
    assert Payment.objects.count() == 1


@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
def test_a_replay_whose_payment_is_gone_is_a_404_never_the_copy_it_read(owner):
    """Expired and then deleted with its workspace between the replay's read and its lock."""
    user, _ = owner
    body = {'package_id': 'pack-1000', 'return_url': f'{FRONT}/uso/comprar/resultado'}
    first = client_for(user).post(PURCHASES, body, format='json', HTTP_IDEMPOTENCY_KEY='envio-1').json()
    opened_ago(Payment.objects.get(pk=first['id']), 25)
    stale = Payment.objects.get(pk=first['id'])
    Payment.objects.filter(pk=first['id']).delete()

    with pytest.raises(Payment.DoesNotExist):
        _replay(stale, 1000, 'pack-1000')

    # Through the endpoint: the row goes right after the replay read it.
    second = client_for(user).post(PURCHASES, body, format='json', HTTP_IDEMPOTENCY_KEY='envio-2').json()
    opened_ago(Payment.objects.get(pk=second['id']), 25)
    expire = payments_service.expire_checkout

    def gone_first(payment, now=None):
        Payment.objects.filter(pk=getattr(payment, 'pk', payment)).delete()
        return expire(payment, now)

    with mock.patch.object(payments_service, 'expire_checkout', gone_first):
        replay = client_for(user).post(PURCHASES, body, format='json', HTTP_IDEMPOTENCY_KEY='envio-2')

    assert replay.status_code == 404
    assert not Payment.objects.exists()


@pytest.mark.parametrize('ttl, lifetime', [(DAY, '24 h'), (3600, '1 h'), (5400, '90 min')])
def test_the_pending_payment_sentence_follows_the_checkout_lifetime(ttl, lifetime):
    with override_settings(PAYMENTS_CHECKOUT_TTL_SECONDS=ttl):
        assert payment_pending_message() == f'Hay un pago en curso: terminalo, o esperá a que venza ({lifetime} después de abrirlo).'


# --- a confirmation racing the expiry ------------------------------------------------

def someone_waits_for_a_lock(timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'")
            if cursor.fetchone()[0]:
                return True
        time.sleep(0.05)
    return False


def in_thread(target, results, name):
    def run():
        try:
            results[name] = target()
        except Exception as exc:  # recorded for the assertions
            results[name] = exc
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


@pytest.mark.django_db(transaction=True)
@override_settings(**SIMULATED, PAYMENTS_CHECKOUT_TTL_SECONDS=DAY)
@pytest.mark.parametrize('first', ['expiry', 'confirmation'])
def test_a_confirmation_racing_the_expiry_settles_the_payment_once(seeded_plans, caplog, first):
    if connection.vendor != 'postgresql':
        pytest.skip('needs PostgreSQL row locks')
    caplog.set_level('INFO')
    user, workspace = owner_with_workspace()
    payment = open_plan_checkout(user, seeded_plans['Pro'])
    opened_ago(payment, 25)
    holding = threading.Event()
    release = threading.Event()

    def hold(original):
        # Whoever goes first stops here with the workspace and payment rows locked.
        def wrapper(*args, **kwargs):
            result = original(*args, **kwargs)
            holding.set()
            release.wait(timeout=10)
            return result
        return wrapper

    if first == 'expiry':
        # The re-check of expire_checkout, under the locks.
        patch = mock.patch.object(payments_service, 'checkout_is_expired', hold(payments_service.checkout_is_expired))
    else:
        # The new plan's period, written by settle_payment under the locks.
        patch = mock.patch.object(payments_service, 'start_paid_period', hold(payments_service.start_paid_period))
    results = {}
    with patch, mock.patch.object(SimulatedProvider, 'cancel_checkout') as cancel:
        expiry_first = first == 'expiry'
        leader = in_thread(beat_task if expiry_first else lambda: settle_payment(payment.pk, approved=True), results, first)
        assert holding.wait(timeout=10)
        follower = in_thread(
            (lambda: settle_payment(payment.pk, approved=True)) if expiry_first else beat_task,
            results, 'confirmation' if expiry_first else 'expiry',
        )
        # The other one waits for the workspace's row.
        assert someone_waits_for_a_lock()
        release.set()
        leader.join(timeout=30)
        follower.join(timeout=30)

    assert not any(isinstance(result, Exception) for result in results.values()), results
    payment.refresh_from_db()
    settled_lines = caplog.text.count(f'payments.settled payment={payment.pk}')
    late = f'payment.late_paid payment={payment.pk}' in caplog.text
    plan = reload(workspace).subscription_plan
    assert settled_lines == 1
    if expiry_first:
        # Rejected first: the confirmation changes nothing and is logged for a refund.
        assert (payment.status, payment.failure_reason) == ('rejected', EXPIRED)
        assert late and plan == seeded_plans['Gratis']
        assert cancel.call_count == 1
        assert results['confirmation'][1] is False
    else:
        # Paid first: the expiry finds it settled under the lock and leaves it.
        assert payment.status == 'approved'
        assert not late and plan == seeded_plans['Pro']
        assert cancel.call_count == 0
        assert 'payments.checkout_expired' not in caplog.text
        assert results['confirmation'][1] is True
