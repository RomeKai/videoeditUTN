"""
A retry of the ingestion is shown, not silent (rehearsal 8, finding 6): the
project sat 11 min on «Eligiendo los mejores momentos · faltan ≈ 4 s» while the
selection was retried 5 times with waits of up to 600 s, and nothing said so.

- every retry is written to ``metadata['pipeline_retry']`` and the API shows
  it as ``retry`` while the project is still at the stage that failed;
- the ETA includes the wait until the next attempt;
- the retries are fewer and closer together; the refund at the end is intact.
"""

from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.payments.models import Transaction
from apps.payments.services import wallet_service
from apps.videos.models import VideoProject
from apps.videos.serializers import VideoProjectSerializer
from apps.videos.services.ai.errors import AIAuthenticationError, AIServerError, AITimeoutError
from apps.videos.services.ai.pipeline_state import PipelineStage
from apps.videos.services.project_summary import retry_state
from apps.videos.tasks import (
    INGESTION_RETRY_BASE_SECONDS,
    INGESTION_RETRY_CAP_SECONDS,
    PIPELINE_MAX_RETRIES,
    _ingestion_retry_countdown,
    _retry_countdown,
    process_initial_ingestion,
)
from apps.videos.tasks.ingestion import PIPELINE_RETRY_KEY
from apps.videos.tests.test_ingestion_pipeline import (
    IngestionHarness,
    fund_wallet,
    selection_result,
)

MODEL = 'apps.payments.services.estimate.review_eta_model'


class RetryBudgetTests(TestCase):
    def test_the_ingestion_retries_three_times_within_two_minutes_of_waiting(self):
        self.assertEqual(PIPELINE_MAX_RETRIES, 3)
        self.assertEqual(process_initial_ingestion.max_retries, 3)
        self.assertEqual((INGESTION_RETRY_BASE_SECONDS, INGESTION_RETRY_CAP_SECONDS), (15, 120))
        longest = 0
        for retries in range(PIPELINE_MAX_RETRIES):
            ceiling = min(15 * 2 ** retries, 120)
            for _ in range(20):
                countdown = _ingestion_retry_countdown(retries)
                self.assertGreaterEqual(countdown, ceiling / 2)
                self.assertLessEqual(countdown, ceiling)
            longest += ceiling
        self.assertLessEqual(longest, 120)  # 15 + 30 + 60: it was 30 + 60 + 120 + 240 + 480
        self.assertLessEqual(_ingestion_retry_countdown(50), 120)

    def test_the_tasks_nobody_watches_keep_their_long_backoff(self):
        # A clip render and a post text (render.py, social.py) still back off 30 s .. 600 s.
        for _ in range(20):
            self.assertGreaterEqual(_retry_countdown(0), 15)
            self.assertGreaterEqual(_retry_countdown(10), 300)
            self.assertLessEqual(_retry_countdown(10), 600)


class RetryIsRecordedTests(IngestionHarness, TestCase):
    def states_seen(self, project, failures, then=None):
        """Runs the task; returns ``metadata['pipeline_retry']`` as each selection call found it."""
        seen = []
        outcomes = list(failures) + ([then] if then is not None else [])

        def select(*args, **kwargs):
            seen.append(VideoProject.objects.get(pk=project.pk).metadata.get(PIPELINE_RETRY_KEY))
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        self.mock_select.side_effect = select
        self.run_task(project)
        return seen

    def test_each_retry_says_which_attempt_comes_next_and_when(self):
        project = self.make_project()
        before = timezone.now()

        seen = self.states_seen(project, [AITimeoutError("slow"), AIServerError("down")], then=selection_result())

        self.assertIsNone(seen[0])  # the first try is not a retry
        self.assertEqual([(state['attempt'], state['max_attempts']) for state in seen[1:]], [(2, 4), (3, 4)])
        for retries, state in enumerate(seen[1:]):
            self.assertEqual(state['stage'], PipelineStage.MODERATED)  # where the project was: selecting
            wait = (datetime.fromisoformat(state['next_attempt_at']) - before).total_seconds()
            ceiling = 15 * 2 ** retries
            self.assertGreaterEqual(wait, ceiling / 2)
            self.assertLessEqual(wait, ceiling + 30)

    def test_the_api_shows_the_retry_while_the_stage_is_retried_and_not_after(self):
        project = self.make_project()
        shown = []

        def select(*args, **kwargs):
            current = VideoProject.objects.get(pk=project.pk)
            shown.append(VideoProjectSerializer(current).data['retry'])
            if len(shown) < 3:
                raise AIServerError("down")
            return selection_result()

        self.mock_select.side_effect = select
        self.run_task(project)

        self.assertIsNone(shown[0])
        self.assertEqual([(state['attempt'], state['max_attempts']) for state in shown[1:]], [(2, 4), (3, 4)])
        self.assertTrue(all(state['next_attempt_at'] for state in shown[1:]))
        project.refresh_from_db()
        # The retry worked: the project moved on and the API stops showing it.
        self.assertEqual(project.status, VideoProject.Status.AWAITING_APPROVAL)
        self.assertIsNone(VideoProjectSerializer(project).data['retry'])

    def test_an_error_that_is_not_retried_records_no_retry(self):
        project = self.make_project()

        seen = self.states_seen(project, [AIAuthenticationError("bad key")])

        project.refresh_from_db()
        self.assertEqual(seen, [None])
        self.assertEqual(project.status, VideoProject.Status.FAILED)
        self.assertNotIn(PIPELINE_RETRY_KEY, project.metadata)
        self.assertIsNone(VideoProjectSerializer(project).data['retry'])

    def test_when_the_retries_run_out_the_project_fails_and_its_reservation_is_returned(self):
        wallet = fund_wallet(self.workspace, "100.00")
        reservation = wallet_service.reserve_funds(
            wallet_id=wallet.id, amount=Decimal("10.00"), user=self.user, description="x",
        )
        project = self.make_project(metadata={'reservation_id': str(reservation.pk)})

        seen = self.states_seen(project, [AIServerError("down")] * (PIPELINE_MAX_RETRIES + 1))

        self.assertEqual(len(seen), PIPELINE_MAX_RETRIES + 1)  # 4 attempts, not 6
        self.assertEqual([state and state['attempt'] for state in seen], [None, 2, 3, 4])
        project.refresh_from_db()
        self.assertEqual(project.status, VideoProject.Status.FAILED)
        self.assertEqual(project.pipeline_error_code, 'AIServerError')
        self.assertIsNone(VideoProjectSerializer(project).data['retry'])  # failed: nothing is retrying
        reservation.refresh_from_db()
        wallet.refresh_from_db()
        self.assertEqual(reservation.status, Transaction.Status.FAILED)  # returned
        self.assertEqual((wallet.available_balance, wallet.reserved_balance), (Decimal("100.00"), Decimal("0")))

    def test_a_new_run_of_a_failed_project_does_not_show_the_old_retries(self):
        project = self.make_project()
        self.states_seen(project, [AIServerError("down")] * (PIPELINE_MAX_RETRIES + 1))
        self.assertIn(PIPELINE_RETRY_KEY, VideoProject.objects.get(pk=project.pk).metadata)

        self.mock_select.side_effect = None
        self.mock_select.return_value = selection_result()
        self.redispatch_task(project)

        project.refresh_from_db()
        self.assertEqual(project.status, VideoProject.Status.AWAITING_APPROVAL)
        self.assertNotIn(PIPELINE_RETRY_KEY, project.metadata)

    def test_a_retry_that_cannot_be_written_does_not_stop_the_retry(self):
        project = self.make_project()
        self.mock_select.side_effect = [AIServerError("down"), selection_result()]

        from apps.videos.tasks import ingestion

        real = ingestion.timedelta
        broken = []

        def failing_timedelta(*args, **kwargs):
            # Only _record_retry builds a timedelta from ``seconds=float(countdown)`` here.
            if set(kwargs) == {'seconds'} and not args:
                broken.append(kwargs)
                raise RuntimeError("boom")
            return real(*args, **kwargs)

        # The write stays broken for the whole run: the retry must go on without it.
        with patch.object(ingestion, 'timedelta', side_effect=failing_timedelta), \
                self.assertLogs('apps.videos.tasks.ingestion', level='WARNING') as logs:
            self.run_task(project)

        self.assertEqual(len(broken), 1)
        self.assertIn('pipeline.retry_not_saved', "\n".join(logs.output))
        self.assertEqual(self.mock_select.call_count, 2)
        project.refresh_from_db()
        self.assertEqual(project.status, VideoProject.Status.AWAITING_APPROVAL)
        self.assertNotIn(PIPELINE_RETRY_KEY, project.metadata)


class RetryStateTests(TestCase):
    def project(self, retry, status=VideoProject.Status.INGESTING, stage=PipelineStage.MODERATED, **metadata):
        return VideoProject(
            status=status, pipeline_stage=stage,
            metadata={PIPELINE_RETRY_KEY: retry, **metadata} if retry is not None else metadata,
        )

    def state(self, **overrides):
        soon = (timezone.now() + timedelta(seconds=40)).isoformat()
        return {'attempt': 2, 'max_attempts': 4, 'next_attempt_at': soon, 'stage': 'moderated', **overrides}

    def test_only_a_processing_project_at_the_stage_that_failed_is_retrying(self):
        self.assertEqual(
            {key: retry_state(self.project(self.state()))[key] for key in ('attempt', 'max_attempts')},
            {'attempt': 2, 'max_attempts': 4},
        )
        self.assertIsNotNone(retry_state(self.project(self.state(stage='uploaded'), VideoProject.Status.UPLOADED, 'uploaded')))
        not_retrying = {
            'never retried': self.project(None),
            'moved on': self.project(self.state(), stage=PipelineStage.CLIPS_SELECTED),
            'failed': self.project(self.state(), status=VideoProject.Status.FAILED),
            'in review': self.project(self.state(), status=VideoProject.Status.AWAITING_APPROVAL),
            'not a dict': self.project('retrying'),
            'attempt past the last': self.project(self.state(attempt=5)),
            'attempt zero': self.project(self.state(attempt=0)),
            'a boolean': self.project(self.state(attempt=True)),
            'a huge count': self.project(self.state(max_attempts=10 ** 9)),
            'no counts': self.project({'stage': 'moderated'}),
        }
        for name, project in not_retrying.items():
            with self.subTest(name):
                self.assertIsNone(retry_state(project))

    def test_a_time_that_is_not_one_is_shown_as_unknown(self):
        for value in (None, 'pronto', 12, '2026-13-45T00:00:00'):
            with self.subTest(value=value):
                state = retry_state(self.project(self.state(next_attempt_at=value)))
                self.assertEqual(state, {'attempt': 2, 'max_attempts': 4, 'next_attempt_at': None})

    def test_metadata_that_is_not_an_object_never_raises(self):
        project = VideoProject(status=VideoProject.Status.INGESTING, pipeline_stage='moderated', metadata=None)
        self.assertIsNone(retry_state(project))
        project.metadata = ['x']
        self.assertIsNone(retry_state(project))

    def eta(self, project):
        with patch(MODEL, return_value=(9, 0.07)):
            return VideoProjectSerializer(project).data['eta_seconds']

    def test_the_eta_includes_the_wait_until_the_next_attempt(self):
        # 9 + 0.07 × 129 = 18 s in all, 14 already spent: 4 s of work left («faltan ≈ 4 s»).
        spent = {'stage_durations': {'audio_extracted': 2, 'transcribed': 9, 'moderated': 3}, 'priced_duration_s': 129}
        self.assertEqual(self.eta(self.project(None, **spent)), 4)

        waiting = self.eta(self.project(self.state(), **spent))  # the next attempt starts in 40 s
        self.assertGreaterEqual(waiting, 4 + 38)
        self.assertLessEqual(waiting, 4 + 40)

        # The attempt is running (its time has passed): only the work is left.
        due = (datetime.now(dt_timezone.utc) - timedelta(seconds=5)).isoformat()
        self.assertEqual(self.eta(self.project(self.state(next_attempt_at=due), **spent)), 4)
        # A date that cannot be a wait adds nothing.
        self.assertEqual(self.eta(self.project(self.state(next_attempt_at='9999-12-31T23:59:59+00:00'), **spent)), 4)
