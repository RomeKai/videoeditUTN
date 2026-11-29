"""
Seeds the account of the product demo (documents/runbooks/demo.md).

What it creates
    - One user, ``DEMO_EMAIL``, with a known password (printed at the end),
      named ``DEMO_USER_NAME``: a person's name, not the workspace's, so an
      invitation reads "Ana Demo te invitó a Demo OneCreator".
    - Its workspace, renamed ``DEMO_WORKSPACE_NAME``, on the plan ``DEMO_PLAN_NAME`` as a
      comp: no paid period that could end, nothing scheduled.
    - A balance of ``DEMO_BALANCE`` tokens: a top-up, never a debit.
    - One brand kit, ``DEMO_BRAND_KIT_NAME``.
    - With ``--with-projects``, two projects of EXAMPLE DATA (see below) and a few
      notifications for the bell (see below).

Safety
    - It refuses to run with ``DEBUG`` off unless ``--force`` is passed. Forced
      like that, the password is random unless ``--password`` gives one: the
      known password must never reach an environment that is not a demo.
    - It only writes rows of the demo account. That account is the user with
      ``DEMO_EMAIL`` **and** the username ``DEMO_USERNAME``: an account with
      that email and another username was not made by this command, so the
      command stops and changes nothing. No other user, workspace, wallet,
      brand kit or project is read for writing.
    - Idempotent: a second run creates nothing new. It only puts back what the
      demo needs (the plan, without the period or the downgrade a rehearsal left,
      the balance up to ``DEMO_BALANCE``, the password if it changed), rejects
      the payments a rehearsal left pending (a plan or tokens nobody paid) and
      keeps whatever else was edited. A demo user still called like the workspace
      (``OLD_DEMO_USER_NAME``, what this command wrote before) is renamed.

The example projects (``--with-projects``)
    They let the presentation show the review and the clips without waiting
    for a transcription and an AI selection, and without API keys. They are
    fixture data, and say so wherever a person reads them: the title starts
    with ``[DEMO]``, each clip's reasoning says no AI chose it, and
    ``metadata['demo_fixture']`` marks them. The video is a test pattern with
    a tone that ffmpeg generates here; the transcript is a written text, not
    speech recognised from it. Nothing is reserved or charged for them.

    Each one has the times of its stages (``FIXTURE_STAGE_SECONDS``: example
    numbers, from its creation, which is set a while back: ``FIXTURE_AGE``), so the process
    timeline shows a start and a duration, and "Nuevo proyecto" has a history
    to estimate the time from: the estimate reads the ``stage_durations`` of
    the latest projects of the last 30 days that reached the review, of any
    workspace (apps/payments/services/estimate.py), and these two count. With
    real projects in that history, the two examples are two samples more of
    its median. After 30 days they no longer count: run ``--reset-projects``.
    A fixture made before these times existed gets them on the next run.

    - ``review``: waits in the review (``awaiting_approval``) with three
      suggested cuts. Approving it runs the REAL render, on the worker.
    - ``clips``: finished (``completed``) with two clips. Their files are cuts
      of the test pattern made with ffmpeg, not renders of the render engine.

    Only with ``USE_R2=False``: the files live under ``MEDIA_ROOT/demo/``.
    ``--reset-projects`` deletes those two projects and makes them again (for
    instance after approving the review one in a rehearsal).

The example notifications (``--with-projects``)
    So the bell is not empty: three notifications of the demo user in the demo
    workspace, with the texts the real events write (apps/notifications/services.py):
    the review project is ready (unread), the clips project finished its render
    (read) and the demo balance credited (read, with the amount of the seed's own
    deposit). Each one leads to something that exists. Idempotent: one that is
    already there (same kind and title) is kept as it is, read or not, and only
    linked again to its project after ``--reset-projects``. Never more than the
    bell keeps (``KEPT_PER_USER``): with the bell full of real ones, nothing is
    added.

    An older version also wrote «[DEMO] Ejemplo que falló…», about a project
    that never existed: it confused whoever presented. Every run deletes it.

A clean account (``--clear-examples``)
    For a demo that shows only real projects: deletes the two example projects
    with their files and the example notifications, and creates none.
    Everything else is the default seed: the account, the plan, the balance
    and the brand kit. Real projects and the notifications of real events are
    not touched. Idempotent. Not with ``--with-projects`` or
    ``--reset-projects``. Without the examples «Nuevo proyecto» has no history
    to estimate the time from until a real project reaches the review.
    ``--with-projects`` brings the examples back.

    Which notifications are the examples is never decided by their text: a
    real purchase or a real project can have the same one. They are the ones
    this command marked when it wrote them (``reason`` = ``EXAMPLE_REASON``,
    a field the web app never sees), the ones that lead to an example project
    it deletes and, of what older versions wrote without the mark, the credit
    of the seed's deposit when no approved purchase of that amount exists.

    An example project is deleted under the rules of the API
    (``project_delete_decision``): one that someone approved and still has
    tokens reserved, that is processing or rendering, or with a post being
    uploaded, is kept with its notifications and named in the output. Nothing
    reserved is released here: delete it from the web app once it ends.
"""

import os
import secrets
import shutil
import subprocess
from datetime import datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.notifications import services as notifications
from apps.notifications.models import Notification
from apps.payments.models import Payment, SubscriptionPlan, Transaction, Wallet
from apps.payments.services.payments import close_checkout, lock_workspace, settle_payment
from apps.payments.services.plan_periods import PLAN_FIELDS, switch_plan
from apps.payments.services.subscriptions import KEPT
from apps.payments.services.wallet_service import track_low_balance
from apps.users.models import Workspace, WorkspaceMember
from apps.videos.models import BrandKit, VideoClip, VideoProject

DEMO_EMAIL = 'demo@onecreator.local'
# The mark of an account this command made (with the email).
DEMO_USERNAME = 'onecreator-demo'
DEMO_PASSWORD = 'OneCreator-Demo-2026'
# (first_name, last_name). The old one was the workspace's name.
DEMO_USER_NAME = ('Ana', 'Demo')
OLD_DEMO_USER_NAME = ('Demo', 'OneCreator')
DEMO_WORKSPACE_NAME = 'Demo OneCreator'
DEMO_PLAN_NAME = 'Pro'
# What the web app's default mock scenario shows (front/src/api/mocks/scenarios.ts),
# so the balance on screen, which is mocked in hybrid mode, matches the real one.
DEMO_BALANCE = Decimal('4860')
DEMO_BRAND_KIT_NAME = 'Kit de la demo'
DEPOSIT_DESCRIPTION = 'Saldo de la demo (seed_demo)'
# Why a token purchase a rehearsal left pending is rejected. A plan payment says KEPT: the demo keeps its plan.
PURCHASE_DROPPED = 'Se volvió a preparar la demo antes de que se pagara esta compra.'

FIXTURE_KEY = 'demo_fixture'
FIXTURE_NOTE = (
    'Dato de ejemplo cargado por seed_demo. La IA no analizó este video: '
    'es un patrón de prueba generado con ffmpeg y un texto escrito a mano.'
)
SOURCE_SECONDS = 90
SOURCE_WIDTH, SOURCE_HEIGHT = 1280, 720
FFMPEG_TIMEOUT_SECONDS = 300

# The "transcript": a written text spread over the video, one word every
# WORD_SECONDS. It says what it is, because the subtitles show it.
TRANSCRIPT_TEXT = (
    'Este es un video de ejemplo de OneCreator. El texto que estás leyendo es un dato de prueba, '
    'no una transcripción real. Sirve para mostrar la revisión, los cortes sugeridos y los '
    'subtítulos sin esperar a la inteligencia artificial. En un proyecto de verdad, acá aparece '
    'lo que se dijo en el video, palabra por palabra, con sus tiempos. Los cortes sugeridos de '
    'este proyecto también son de ejemplo. Podés aprobarlos, cambiarlos o agregar otros. Al '
    'aprobar, el render sí es el de verdad y tarda lo que tarda en tu máquina. Cuando termine, '
    'los clips aparecen en el proyecto, listos para descargar. Gracias por mirar la demo de OneCreator.'
)
WORD_SECONDS = 0.9

# (title, start, end, virality_score)
REVIEW_CUTS = [
    ('[DEMO] Corte de ejemplo 1', 2.0, 22.0, 82),
    ('[DEMO] Corte de ejemplo 2', 30.0, 50.0, 74),
    ('[DEMO] Corte de ejemplo 3', 60.0, 80.0, 61),
]
FINISHED_CUTS = [
    ('[DEMO] Clip de ejemplo 1', 2.0, 22.0, 82),
    ('[DEMO] Clip de ejemplo 2', 30.0, 50.0, 74),
]
# Seconds of each stage, in order: example numbers for a 90 s video (about
# 0.7 s of processing per second of video, up to the review). The last one,
# the render of its two clips from the dispatch to the last one delivered
# (what finalize_project_render records), only for the project that finished.
FIXTURE_STAGE_SECONDS = (
    ('audio_extracted', 4.2),
    ('transcribed', 38.6),
    ('moderated', 2.9),
    ('clips_selected', 19.4),
    ('render_dispatched', 23.4),
)
# What an older version of this command gave the render: how long its dispatch
# took, which is what the stage measured then. ``_backfill`` replaces it.
OLD_FIXTURE_RENDER_SECONDS = 0.8
RENDER_STAGE = 'render_dispatched'
# From the creation of the project to its first stage, and between stages.
FIXTURE_STAGE_GAP_SECONDS = 1.5
# How long ago each fixture was created: before its example notification
# (``_notifications``), so the bell and the project tell the same story.
FIXTURE_AGE = {'review': timedelta(minutes=15), 'clips': timedelta(hours=27)}
FIXTURES = {
    'review': '[DEMO] Ejemplo para revisar (datos de prueba)',
    'clips': '[DEMO] Ejemplo con clips listos (datos de prueba)',
}
# The project of the "failed" notification an older version wrote: only a title, there never was
# such a project. Kept to find that notification and delete it.
FAILED_EXAMPLE_TITLE = '[DEMO] Ejemplo que falló (datos de prueba)'
# ``Notification.reason`` of the example notifications: how ``--clear-examples`` knows them
# from real ones with the same text. The web app never gets this field and they send no email.
EXAMPLE_REASON = 'demo_example'


def _instant(value):
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def transcript_words():
    """``transcript_data`` as the ingestion writes it: one item per word, with its times."""
    words = TRANSCRIPT_TEXT.split()
    return [
        {'start': round(index * WORD_SECONDS, 2), 'end': round((index + 1) * WORD_SECONDS - 0.1, 2), 'text': word}
        for index, word in enumerate(words)
        if (index + 1) * WORD_SECONDS <= SOURCE_SECONDS
    ]


def stage_times(slug, created_at):
    """
    The metadata keys the ingestion writes about its stages (tasks/ingestion.py:
    ``stage_started_at``, ``stage_finished_at``, ``stage_durations``), for the
    stages the fixture ``slug`` went through, one after the other from
    ``created_at``.
    """
    started, finished, durations = {}, {}, {}
    at = created_at
    for stage, seconds in FIXTURE_STAGE_SECONDS:
        if stage == 'render_dispatched' and slug != 'clips':
            continue
        at += timedelta(seconds=FIXTURE_STAGE_GAP_SECONDS)
        started[stage] = at.isoformat()
        at += timedelta(seconds=seconds)
        finished[stage] = at.isoformat()
        durations[stage] = seconds
    return {'stage_started_at': started, 'stage_finished_at': finished, 'stage_durations': durations}


def run_ffmpeg(args):
    """Runs ffmpeg. Raises CommandError with a short reason, never ffmpeg's whole output."""
    try:
        subprocess.run(
            ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', *args],
            check=True, capture_output=True, timeout=FFMPEG_TIMEOUT_SECONDS,
        )
    except FileNotFoundError:
        raise CommandError('No encontré ffmpeg: hace falta para --with-projects (la imagen de Docker lo trae).')
    except subprocess.TimeoutExpired:
        raise CommandError('ffmpeg tardó demasiado en armar el video de ejemplo.')
    except subprocess.CalledProcessError as exc:
        last_line = (exc.stderr or b'').decode('utf-8', 'replace').strip().splitlines()[-1:]
        raise CommandError(f"ffmpeg falló al armar el video de ejemplo: {' '.join(last_line) or exc.returncode}")


def make_source(path):
    """A test pattern with a tone: obviously not a real recording."""
    run_ffmpeg([
        '-f', 'lavfi', '-i', f'testsrc2=size={SOURCE_WIDTH}x{SOURCE_HEIGHT}:rate=30:duration={SOURCE_SECONDS}',
        '-f', 'lavfi', '-i', f'sine=frequency=330:sample_rate=44100:duration={SOURCE_SECONDS}',
        '-filter:a', 'volume=0.1',
        '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p', '-g', '30',
        '-c:a', 'aac', '-shortest', '-movflags', '+faststart', path,
    ])


def make_cut(source, path, start, end):
    """A vertical cut of the source, made with ffmpeg (not the render engine)."""
    run_ffmpeg([
        '-ss', str(start), '-t', str(end - start), '-i', source,
        '-vf', 'crop=ih*9/16:ih,scale=720:1280',
        '-c:v', 'libx264', '-preset', 'veryfast', '-pix_fmt', 'yuv420p',
        '-c:a', 'aac', '-movflags', '+faststart', path,
    ])


def make_thumbnail(clip_path, path, duration):
    """The thumbnail of a cut, as a render leaves it (services/clip_media.py)."""
    from apps.videos.services.clip_media import thumbnail_ffmpeg_args

    run_ffmpeg(thumbnail_ffmpeg_args(clip_path, path, duration))


class Command(BaseCommand):
    help = (
        'Crea (o repone) la cuenta de la demo: usuario, workspace en el plan Pro con saldo, '
        'un brand kit y, con --with-projects, dos proyectos de ejemplo. Solo con DEBUG=True, salvo --force.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--force', action='store_true',
            help='Corre aunque DEBUG esté apagado. La contraseña es aleatoria salvo que pases --password.',
        )
        parser.add_argument('--password', help='Contraseña del usuario de la demo (por defecto, la conocida).')
        parser.add_argument(
            '--with-projects', action='store_true',
            help='Suma dos proyectos de ejemplo (datos de prueba, marcados [DEMO]). Necesita ffmpeg y USE_R2=False.',
        )
        parser.add_argument(
            '--reset-projects', action='store_true',
            help='Borra los proyectos de ejemplo y los vuelve a crear. Implica --with-projects.',
        )
        parser.add_argument(
            '--clear-examples', action='store_true',
            help=(
                'Cuenta limpia: borra los proyectos de ejemplo [DEMO] y las notificaciones de ejemplo, y no crea '
                'ninguno. No toca los proyectos reales. No va junto con --with-projects ni --reset-projects.'
            ),
        )

    def handle(self, *args, **options):
        if not settings.DEBUG and not options['force']:
            raise CommandError(
                'seed_demo crea una cuenta con una contraseña conocida: solo corre con DEBUG=True. '
                'Si de verdad es un entorno de demo, pasá --force.'
            )
        with_projects = options['with_projects'] or options['reset_projects']
        clear_examples = options['clear_examples']
        if clear_examples and with_projects:
            raise CommandError(
                '--clear-examples deja la cuenta sin ejemplos: no va junto con --with-projects ni --reset-projects.'
            )
        if with_projects and getattr(settings, 'USE_R2', False):
            raise CommandError(
                'Los proyectos de ejemplo guardan sus archivos en el disco (MEDIA_ROOT): '
                'con USE_R2=True no se pueden crear. Corré sin --with-projects.'
            )

        password = options['password'] or (DEMO_PASSWORD if settings.DEBUG else secrets.token_urlsafe(18))

        with transaction.atomic():
            user, user_state, password_set = self._user(password, explicit=bool(options['password']))
            workspace, rejected = self._workspace(user)
            deposited = self._balance(workspace, user)
            kit, kit_created = self._brand_kit(workspace, user)
        # After the commit, like the services: paying one of them now is a late payment (payment.late_paid).
        for payment in rejected:
            close_checkout(payment)

        project_lines = []
        if with_projects:
            if options['reset_projects']:
                self._delete_fixtures(workspace)
            for slug in FIXTURES:
                project, created = self._fixture(slug, workspace, user, kit)
                project_lines.append(f"  proyecto de ejemplo «{slug}»: {project.pk} ({'creado' if created else 'ya estaba'})")
            added = self._notifications(workspace, user)
            project_lines.append(f"  notificaciones de ejemplo: {added} nuevas")
        elif clear_examples:
            projects, notices, kept = self._clear_examples(workspace, user)
            self._forget_estimate()
            project_lines.append(f"  ejemplos borrados: {projects} proyectos y {notices} notificaciones")
            for title, code in kept:
                project_lines.append(self.style.WARNING(
                    f"  no se borró «{title}» ({code}): tiene tokens reservados, se está procesando o tiene una "
                    'publicación saliendo. Borralo desde la web cuando termine.'
                ))
        # What an older version wrote about a project that never existed.
        self._old_failed_example(workspace, user).delete()

        wallet = Wallet.objects.get(workspace=workspace)
        write = self.stdout.write
        write(self.style.SUCCESS('Cuenta de la demo lista.'))
        write(f"  usuario: {user.email} ({user_state})")
        write(f"  workspace: {workspace.name} · plan {workspace.subscription_plan.name} · id {workspace.pk}")
        write(f"  saldo: {wallet.available_balance.normalize():f} tokens" + (f" (se acreditaron {deposited.normalize():f})" if deposited else ''))
        write(f"  brand kit: {kit.name} ({'creado' if kit_created else 'ya estaba'})")
        if rejected:
            write(f"  pagos pendientes de un ensayo: {len(rejected)} rechazados")
        for line in project_lines:
            write(line)
        if password_set:
            write(f"  contraseña: {password}")
        else:
            write('  contraseña: sin cambios (la que ya tenía el usuario de la demo)')

    # --- the account ---------------------------------------------------------

    def _user(self, password, explicit):
        User = get_user_model()
        user = User.objects.filter(email__iexact=DEMO_EMAIL).first()
        if user is not None and user.username != DEMO_USERNAME:
            raise CommandError(
                f'Ya existe una cuenta con el email {DEMO_EMAIL} que no creó seed_demo. No se tocó nada.'
            )
        if user is None and User.objects.filter(username=DEMO_USERNAME).exists():
            raise CommandError(
                f'Ya existe una cuenta con el usuario «{DEMO_USERNAME}» y otro email. No se tocó nada.'
            )
        if user is None:
            # The post_save signals create its workspace (default plan) and the wallet.
            user = User.objects.create_user(
                username=DEMO_USERNAME, email=DEMO_EMAIL, password=password,
                first_name=DEMO_USER_NAME[0], last_name=DEMO_USER_NAME[1],
                is_email_verified=True, tour_completed=True,
                onboarding_use_case=User.OnboardingUseCase.PODCAST,
                terms_accepted_at=timezone.now(),
            )
            return user, 'creado', True
        state = 'ya estaba'
        # Verified, as it was created: connecting a network asks for it (social.accounts.check_can_connect).
        if not user.is_active or not user.is_email_verified:
            user.is_active = user.is_email_verified = True
            user.save(update_fields=['is_active', 'is_email_verified'])
        if (user.first_name, user.last_name) == OLD_DEMO_USER_NAME:
            # The name an earlier version of this command gave it: a name someone edited is kept.
            user.first_name, user.last_name = DEMO_USER_NAME
            user.save(update_fields=['first_name', 'last_name'])
            # Said as what it is: "ya estaba" alone would hide that the run changed the account.
            state = f"ya estaba: se renombró de «{' '.join(OLD_DEMO_USER_NAME)}» a «{' '.join(DEMO_USER_NAME)}»"
        # Saving a new password revokes the account's sessions: only when it has to change.
        # Outside DEBUG the default is random on each run, so there it changes only when asked.
        known = explicit or settings.DEBUG
        if known and not user.check_password(password):
            user.set_password(password)
            user.save()
        return user, state, known

    def _workspace(self, user):
        plan = SubscriptionPlan.objects.filter(name=DEMO_PLAN_NAME, is_active=True).first()
        if plan is None:
            raise CommandError(
                f'No hay un plan activo llamado «{DEMO_PLAN_NAME}»: corré las migraciones (python manage.py migrate).'
            )
        workspace = Workspace.objects.filter(owner=user).order_by('created_at', 'id').first()
        rejected = []
        if workspace is None:
            workspace = Workspace.objects.create(owner=user, name=DEMO_WORKSPACE_NAME, subscription_plan=plan)
        else:
            # Its row first, as every change of its plan or its payments (payments.lock_workspace), then
            # each payment's (settle_payment) and last the wallet's (_balance). Read again locked: a
            # payment approved meanwhile already changed the plan, and it is put back below.
            workspace = lock_workspace(workspace.pk)
            rejected = self._reject_pending_payments(workspace)
            if (
                workspace.name != DEMO_WORKSPACE_NAME
                or workspace.subscription_plan_id != plan.pk
                or workspace.plan_renews_at is not None
                or workspace.pending_plan_id is not None
            ):
                # Pro as a comp, like a plan set in the admin: no paid period that could end and
                # drop it to the default plan, and nothing a rehearsal scheduled.
                workspace.name = DEMO_WORKSPACE_NAME
                switch_plan(workspace, plan)
                workspace.save(update_fields=['name', *PLAN_FIELDS])
        member, created = WorkspaceMember.objects.get_or_create(
            workspace=workspace, user=user,
            defaults={'role': WorkspaceMember.Role.ADMIN, 'status': WorkspaceMember.Status.ACTIVE},
        )
        if not created and member.status != WorkspaceMember.Status.ACTIVE:
            member.status = WorkspaceMember.Status.ACTIVE
            member.save(update_fields=['status'])
        if user.last_workspace_id != workspace.pk:
            user.last_workspace = workspace
            user.save(update_fields=['last_workspace'])
        return workspace, rejected

    def _reject_pending_payments(self, workspace):
        """
        Rejects every payment a rehearsal left pending, with its workspace row
        locked already. A plan payment would show «Estás pasando al plan …» in
        Planes and cap the seats, and approving its old checkout would change
        the plan in the middle of the demo; a token purchase would add its
        tokens. Like «Seguir con …» (subscriptions.cancel_pending_change): no
        notification, and the checkout is closed after the commit. Returns the
        payments it rejected.
        """
        rejected = []
        pending = Payment.objects.filter(workspace=workspace, status=Payment.Status.PENDING).order_by('created_at', 'pk')
        for payment_id, plan_id in pending.values_list('pk', 'plan_id'):
            reason = KEPT if plan_id is not None else PURCHASE_DROPPED
            payment, changed = settle_payment(payment_id, approved=False, failure_reason=reason, notify=False)
            if changed:
                rejected.append(payment)
        return rejected

    def _balance(self, workspace, user):
        """Tops the balance up to DEMO_BALANCE. Returns what it deposited (0 when it was enough)."""
        Wallet.objects.get_or_create(workspace=workspace)
        wallet = Wallet.objects.select_for_update().get(workspace=workspace)
        missing = DEMO_BALANCE - wallet.available_balance
        if missing <= 0:
            return Decimal('0')
        wallet.available_balance += missing
        track_low_balance(wallet)
        wallet.save(update_fields=['available_balance', 'updated_at'])
        Transaction.objects.create(
            wallet=wallet, created_by=user, amount=missing,
            transaction_type=Transaction.Type.DEPOSIT, status=Transaction.Status.COMPLETED,
            description=DEPOSIT_DESCRIPTION, settled_at=timezone.now(),
        )
        return missing

    def _brand_kit(self, workspace, user):
        return BrandKit.objects.get_or_create(
            workspace=workspace, name=DEMO_BRAND_KIT_NAME,
            defaults={
                'user': user,
                'description': 'Colores de ejemplo para la demo.',
                'primary_color': '#FFFFFF',
                'secondary_color': '#101014',
                'accent_color': '#7C5CFF',
                'is_default': not BrandKit.objects.filter(workspace=workspace, is_default=True).exists(),
            },
        )

    # --- the example notifications -------------------------------------------

    def _notifications(self, workspace, user):
        """Writes the example notifications that are missing. Returns how many it wrote."""
        Kind = Notification.Kind
        fixtures = {project.metadata.get(FIXTURE_KEY): project for project in self._fixtures(workspace)}
        review, clips = fixtures.get('review'), fixtures.get('clips')
        deposit = (
            Transaction.objects.filter(wallet__workspace=workspace, description=DEPOSIT_DESCRIPTION)
            .order_by('created_at', 'pk').first()
        )
        hour = timedelta(hours=1)
        # (kind, (title, body), project, how long ago, read after)
        wanted = []
        if deposit is not None and deposit.amount == deposit.amount.to_integral_value():
            wanted.append((
                Kind.PAYMENT_APPROVED, notifications.payment_message(True, tokens=int(deposit.amount)), None, 72 * hour, hour,
            ))
        if clips is not None and clips.status == VideoProject.Status.COMPLETED:
            wanted.append((Kind.RENDER_FINISHED, notifications.render_finished_message(clips), clips, 26 * hour, 2 * hour))
        if review is not None and review.status == VideoProject.Status.AWAITING_APPROVAL:
            wanted.append((Kind.PROJECT_READY, notifications.project_ready_message(review), review, hour / 5, None))

        mine = Notification.objects.filter(user=user, workspace=workspace)
        now = timezone.now()
        written = 0
        for kind, (title, body), project, ago, read_after in wanted:
            existing = mine.filter(kind=kind, title=title).first()
            if existing is not None:
                if project is not None and existing.project_id != project.pk:
                    # Its project was made again (--reset-projects): it leads to the new one.
                    mine.filter(pk=existing.pk).update(project=project)
                continue
            before = set(mine.filter(kind=kind, title=title).values_list('pk', flat=True))
            if mine.count() >= notifications.KEPT_PER_USER:
                # The bell is full of real ones: an example never pushes one out.
                break
            with transaction.atomic():
                if not notifications.write(workspace, {user.pk}, kind, title, body, project=project):
                    continue
                created_at = now - ago
                mine.filter(kind=kind, title=title).exclude(pk__in=before).update(
                    created_at=created_at, read_at=created_at + read_after if read_after else None,
                    reason=EXAMPLE_REASON,
                )
            written += 1
        return written

    @staticmethod
    def _old_failed_example(workspace, user):
        """The «[DEMO] Ejemplo que falló…» notification of an older version: it led to no project."""
        title, _ = notifications.project_failed_message(FAILED_EXAMPLE_TITLE, 0)
        return Notification.objects.filter(
            user=user, workspace=workspace, kind=Notification.Kind.PROJECT_FAILED, title=title, project__isnull=True,
        )

    def _clear_examples(self, workspace, user):
        """
        ``--clear-examples``. Deletes each example project the API would let
        delete, with its files and every notification that leads to it, and
        the example notifications that lead to no project. Returns how many
        projects and notifications it deleted, and ``(title, code)`` of each
        project it kept.
        """
        from apps.videos.views_clips import project_delete_decision

        mine = Notification.objects.filter(user=user, workspace=workspace)
        projects = notices = 0
        kept = []
        for fixture in self._fixtures(workspace).order_by('created_at', 'pk'):
            with transaction.atomic():
                project = VideoProject.objects.select_for_update().get(pk=fixture.pk)
                refusal, refunds = project_delete_decision(project)
                if refusal is not None or refunds:
                    # Also one the API would delete by returning its reservations (stuck for
                    # good): that is a decision about tokens, and it is taken in the web app.
                    kept.append((project.title, refusal.data.get('code') if refusal is not None else 'reservation_open'))
                    continue
                slug = project.metadata.get(FIXTURE_KEY)
                # Of every member, not only the demo user's: they would lead nowhere.
                notices += Notification.objects.filter(workspace=workspace, project=project).delete()[0]
                project.delete()
            projects += 1
            if slug in FIXTURES:
                shutil.rmtree(self._fixture_dir(slug), ignore_errors=True)
        # What is left of the examples leads to no project: the credit, and the ones of an
        # example someone deleted from the web app. The ones of a kept project stay with it.
        doomed = set(mine.filter(reason=EXAMPLE_REASON, project__isnull=True).values_list('pk', flat=True))
        doomed.update(self._unmarked_deposit_example(workspace, mine))
        doomed.update(self._old_failed_example(workspace, user).values_list('pk', flat=True))
        mine.filter(pk__in=doomed).delete()
        return projects, notices + len(doomed), kept

    @staticmethod
    def _unmarked_deposit_example(workspace, mine):
        """
        The credit notification an older version wrote without EXAMPLE_REASON,
        as pks. A real purchase of the same amount writes the same text: with
        an approved one in the workspace, nothing is taken for the example.
        """
        deposit = (
            Transaction.objects.filter(wallet__workspace=workspace, description=DEPOSIT_DESCRIPTION)
            .order_by('created_at', 'pk').first()
        )
        if deposit is None or deposit.amount != deposit.amount.to_integral_value():
            return []
        tokens = int(deposit.amount)
        if Payment.objects.filter(workspace=workspace, tokens=tokens, status=Payment.Status.APPROVED).exists():
            return []
        title, body = notifications.payment_message(True, tokens=tokens)
        return list(
            mine.filter(
                kind=Notification.Kind.PAYMENT_APPROVED, title=title, body=body, reason='',
                project__isnull=True, post__isnull=True,
            ).values_list('pk', flat=True)
        )

    # --- the example projects ------------------------------------------------

    def _fixtures(self, workspace):
        return VideoProject.objects.filter(workspace=workspace, metadata__has_key=FIXTURE_KEY)

    def _delete_fixtures(self, workspace):
        for project in self._fixtures(workspace):
            slug = project.metadata.get(FIXTURE_KEY)
            project.delete()
            if slug in FIXTURES:
                shutil.rmtree(self._fixture_dir(slug), ignore_errors=True)

    @staticmethod
    def _fixture_dir(slug):
        return os.path.join(str(settings.MEDIA_ROOT), 'demo', slug)

    def _fixture(self, slug, workspace, user, kit):
        existing = self._fixtures(workspace).filter(**{f'metadata__{FIXTURE_KEY}': slug}).first()
        if existing is not None:
            self._complete_fixture(existing, slug)
            return existing, False

        # The files first: a failed ffmpeg leaves no project behind.
        directory = self._fixture_dir(slug)
        os.makedirs(directory, exist_ok=True)
        source = os.path.join(directory, 'source.mp4')
        make_source(source)
        cuts = REVIEW_CUTS if slug == 'review' else FINISHED_CUTS
        from apps.videos.services.clip_media import thumbnail_key_for

        clip_files, clip_thumbnails = {}, {}
        if slug == 'clips':
            for index, (_, start, end, _) in enumerate(cuts, start=1):
                clip_files[index] = os.path.join(directory, f'clip-{index}.mp4')
                make_cut(source, clip_files[index], start, end)
                clip_thumbnails[index] = thumbnail_key_for(clip_files[index])
                make_thumbnail(clip_files[index], clip_thumbnails[index], end - start)

        words = transcript_words()
        done = 'completed'
        stages = {'audio_extracted': done, 'transcribed': done, 'moderated': done, 'clips_selected': done}
        finished = slug == 'clips'
        if finished:
            stages['render_dispatched'] = done
        with transaction.atomic():
            project = VideoProject.objects.create(
                workspace=workspace, uploaded_by=user, brand_kit=kit,
                title=FIXTURES[slug],
                # With USE_R2=False a storage key is the absolute path of the file.
                original_r2_key=source, proxy_r2_key=source,
                source_file=os.path.relpath(source, str(settings.MEDIA_ROOT)).replace(os.sep, '/'),
                transcript_data=words,
                # ``suggestions_count``: what the selection writes, and what the
                # activity says the review started with ("3 clips sugeridos").
                ai_rationale_log={FIXTURE_KEY: FIXTURE_NOTE, 'suggestions_count': len(cuts)},
                metadata={
                    FIXTURE_KEY: slug,
                    'demo_fixture_note': FIXTURE_NOTE,
                    'duration': float(SOURCE_SECONDS),
                    'priced_duration_s': float(SOURCE_SECONDS),
                    'source_media': {
                        'duration_s': float(SOURCE_SECONDS), 'width': SOURCE_WIDTH,
                        'height': SOURCE_HEIGHT, 'mime': 'video/mp4',
                    },
                    'full_text': ' '.join(word['text'] for word in words),
                    'max_clips': len(cuts),
                    'render_resolution': '720p',
                    'use_seo': False,
                },
                approved_segments=[{'start': start, 'end': end} for _, start, end, _ in cuts] if finished else None,
                status=VideoProject.Status.COMPLETED if finished else VideoProject.Status.AWAITING_APPROVAL,
                pipeline_stage=(
                    VideoProject.PipelineStage.COMPLETED if finished else VideoProject.PipelineStage.CLIPS_SELECTED
                ),
                pipeline_stage_status=stages,
            )
            for index, (title, start, end, score) in enumerate(cuts, start=1):
                VideoClip.objects.create(
                    project=project, title=title, start_time=start, end_time=end,
                    virality_score=score, ai_reasoning=FIXTURE_NOTE,
                    status=VideoClip.Status.COMPLETED if finished else VideoClip.Status.DRAFT,
                    s3_object_key=clip_files.get(index),
                    thumbnail_object_key=clip_thumbnails.get(index),
                )
            # Created a while ago, like its notification says, so its stages are in the past.
            created_at = timezone.now() - FIXTURE_AGE[slug]
            times = stage_times(slug, created_at)
            VideoProject.objects.filter(pk=project.pk).update(
                created_at=created_at, metadata={**project.metadata, **times},
            )
            # The clips appeared when the selection ended.
            VideoClip.objects.filter(project=project).update(
                created_at=datetime.fromisoformat(times['stage_finished_at']['clips_selected']),
            )
            project.refresh_from_db()
        self._forget_estimate()
        return project, True

    @staticmethod
    def _forget_estimate():
        """The estimate keeps its history in the cache for a while: it reads the new one now."""
        from apps.payments.services.estimate import ETA_CACHE_KEY

        try:
            cache.delete(ETA_CACHE_KEY)
        except Exception:  # a cache that does not answer: the estimate reads it again by itself
            pass

    def _complete_fixture(self, project, slug):
        """
        Puts into a fixture made by an older version what it lacks: the times
        of its stages and how many clips it suggested. Only the missing keys:
        a project a rehearsal approved keeps the times its real render wrote.
        The render time an older version wrote (OLD_FIXTURE_RENDER_SECONDS,
        its dispatch) is replaced by the one of the fixture, from its start.
        """
        if slug not in FIXTURES:
            return
        with transaction.atomic():
            project = VideoProject.objects.select_for_update().get(pk=project.pk)
            metadata = project.metadata if isinstance(project.metadata, dict) else {}
            log = project.ai_rationale_log if isinstance(project.ai_rationale_log, dict) else {}
            changed = []
            if not isinstance(metadata.get('stage_durations'), dict) or 'clips_selected' not in metadata['stage_durations']:
                times = stage_times(slug, project.created_at)
                metadata = {
                    **metadata,
                    **{
                        key: {**value, **(metadata[key] if isinstance(metadata.get(key), dict) else {})}
                        for key, value in times.items()
                    },
                }
                changed.append('metadata')
            durations = metadata.get('stage_durations')
            started = metadata.get('stage_started_at')
            render_started = _instant(started.get(RENDER_STAGE)) if isinstance(started, dict) else None
            if (
                isinstance(durations, dict) and durations.get(RENDER_STAGE) == OLD_FIXTURE_RENDER_SECONDS
                and render_started is not None
            ):
                seconds = dict(FIXTURE_STAGE_SECONDS)[RENDER_STAGE]
                finished = metadata.get('stage_finished_at')
                metadata = {
                    **metadata,
                    'stage_durations': {**durations, RENDER_STAGE: seconds},
                    'stage_finished_at': {
                        **(finished if isinstance(finished, dict) else {}),
                        RENDER_STAGE: (render_started + timedelta(seconds=seconds)).isoformat(),
                    },
                }
                if 'metadata' not in changed:
                    changed.append('metadata')
            if not isinstance(log.get('suggestions_count'), int):
                cuts = REVIEW_CUTS if slug == 'review' else FINISHED_CUTS
                log = {**log, 'suggestions_count': len(cuts)}
                changed.append('ai_rationale_log')
            if not changed:
                return
            project.metadata, project.ai_rationale_log = metadata, log
            project.save(update_fields=changed)
        if 'metadata' in changed:
            self._forget_estimate()
