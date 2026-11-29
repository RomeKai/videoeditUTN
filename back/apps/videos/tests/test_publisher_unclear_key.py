"""
«It may be out» survives a later failure that is not the provider's (documents/ia/05, «Clave de
idempotencia»): while `publish_key_unclear` is set, every failure of the post is `outcome_unknown
(<reason>)`, so the web app and the bell warn before «Reintentar» (a new key) sends it again.

Attempt 1 reaches the provider and gets a 502 that does not say what happened (`maybe_sent`); the
retry then fails before sending: the lock's Redis, a database error, an error before the call, or a
check of the clip.
"""
from unittest.mock import MagicMock, patch

from django.db import OperationalError
from django.test import TestCase
from redis.exceptions import ConnectionError as RedisConnectionError

from apps.integrations.social import RetryableError
from apps.integrations.tests.helpers import PUBLISH
from apps.notifications.models import Notification
from apps.videos.models import ScheduledPost, VideoClip
from apps.videos.serializers_social import ScheduledPostSerializer
from apps.videos.tests.test_publisher import PRESIGN, PublisherHarness

Status, Platform = ScheduledPost.Status, ScheduledPost.Platform


def maybe_sent():
    return RetryableError(detail="ayrshare http=502", maybe_sent=True)


def lock_down_after_the_first_attempt():
    locks = MagicMock()
    locks.add.side_effect = [True, *[RedisConnectionError("down")] * 3]
    return patch("apps.videos.tasks.social.caches", {"locks": locks})


class UnclearKeyAfterOtherFailuresTests(PublisherHarness, TestCase):
    def api(self, post):
        return ScheduledPostSerializer(ScheduledPost.objects.get(pk=post.pk)).data

    def assert_may_be_out(self, post, reason):
        self.assertEqual(post.status, Status.FAILED)
        self.assertTrue(post.publish_key_unclear)
        self.assertEqual(post.error_log, f"outcome_unknown ({reason})")
        self.assertEqual(self.api(post)["error_code"], "outcome_unknown")

    def test_the_lock_that_never_comes(self):
        post = self.make_post()
        with lock_down_after_the_first_attempt(), patch(PUBLISH, side_effect=[maybe_sent()]) as send, \
                self.captureOnCommitCallbacks(execute=True):
            self.run_task(post)

        self.assertEqual(send.call_count, 1)
        self.assert_may_be_out(post, "lock unavailable after 4 attempts: ConnectionError")
        # The bell says it too (one notification per failure, after the commit).
        (told,) = Notification.objects.filter(post=post).values_list("title", "reason")
        self.assertEqual(told, ("La remontada: no sabemos si se publicó en Instagram Reels", "outcome_unknown"))

    def test_an_error_before_the_call(self):
        post = self.make_post()
        with patch(PRESIGN, side_effect=["https://r2.test/a.mp4?sig=1", RuntimeError("r2 down")]), \
                patch(PUBLISH, side_effect=[maybe_sent()]) as send:
            self.run_task(post)

        self.assertEqual(send.call_count, 1)
        self.assert_may_be_out(post, "critical RuntimeError")

    def test_a_database_error_before_the_row_is_read(self):
        post = self.make_post()
        real = ScheduledPost.objects.select_for_update
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:  # the retry's read of the row
                raise OperationalError("server closed the connection unexpectedly")
            return real(*args, **kwargs)

        with patch.object(ScheduledPost.objects, "select_for_update", side_effect=flaky), \
                patch(PUBLISH, side_effect=[maybe_sent()]):
            self.run_task(post)

        self.assert_may_be_out(post, "critical OperationalError")

    def test_a_clip_too_long_at_the_retry(self):
        post = self.make_post(Platform.YOUTUBE_SHORTS)

        def sent_then_trimmed(*args, **kwargs):
            # Rendered again longer while the retry waits.
            VideoClip.objects.filter(pk=self.clip.pk).update(end_time=200)
            raise maybe_sent()

        with patch(PUBLISH, side_effect=sent_then_trimmed) as send:
            self.run_task(post)

        self.assertEqual(send.call_count, 1)
        self.assert_may_be_out(post, "clip_too_long: clip exceeds network duration limit")


class ClearKeyFailuresStayPlainTests(PublisherHarness, TestCase):
    """Nothing went out before: the failure says what it is, as before."""

    def test_the_lock_that_never_comes_on_a_first_attempt(self):
        post = self.make_post()
        locks = MagicMock()
        locks.add.side_effect = RedisConnectionError("down")
        with patch("apps.videos.tasks.social.caches", {"locks": locks}), patch(PUBLISH) as send:
            self.run_task(post)

        send.assert_not_called()
        self.assertEqual((post.status, post.error_log), (Status.FAILED, "Lock unavailable after 4 attempts: ConnectionError"))

    def test_an_error_before_the_first_call(self):
        """
        The attempt marks the key before the call: that mark is not an earlier attempt's, and it goes once
        the call never happened (review of #212, P4: the admin counted it as «may be out»).
        """
        from apps.integrations.admin import posts_in_flight

        post = self.make_post()
        with patch(PRESIGN, side_effect=RuntimeError("r2 down")), patch(PUBLISH) as send:
            self.run_task(post)

        send.assert_not_called()
        self.assertEqual((post.status, post.error_log), (Status.FAILED, "Critical: r2 down"))
        self.assertFalse(post.publish_key_unclear)
        self.assertFalse(posts_in_flight(self.workspace.pk))


class LateCopyOfAPostThatMovedOnTests(PublisherHarness, TestCase):
    """
    A redelivered copy of the message of a post that already went out (or that the user retried) and
    cannot read the row: the publishing lock never comes, or the database fails at the read. It never
    moves the post: a PUBLISHED post turned FAILED would be sent again by «Reintentar».
    """

    def run_late_copy(self, post, failure):
        with failure, patch(PUBLISH) as send, self.captureOnCommitCallbacks(execute=True):
            self.run_task(post)
        send.assert_not_called()
        self.assertFalse(Notification.objects.filter(post=post).exists())  # no post_failed

    @staticmethod
    def lock_down():
        locks = MagicMock()
        locks.add.side_effect = RedisConnectionError("down")
        return patch("apps.videos.tasks.social.caches", {"locks": locks})

    @staticmethod
    def database_error_at_the_read():
        return patch.object(
            ScheduledPost.objects, "select_for_update", side_effect=OperationalError("server closed the connection"),
        )

    def published_post(self):
        return self.make_post(
            status=Status.PUBLISHED, post_url="https://instagram.com/p/abc", external_id="ayr-1",
        )

    def test_a_published_post_stays_published_when_the_lock_never_comes(self):
        post = self.published_post()

        self.run_late_copy(post, self.lock_down())

        self.assertEqual((post.status, post.error_log, post.post_url), (Status.PUBLISHED, None, "https://instagram.com/p/abc"))

    def test_a_published_post_stays_published_after_a_database_error_at_the_read(self):
        post = self.published_post()

        self.run_late_copy(post, self.database_error_at_the_read())

        self.assertEqual((post.status, post.error_log, post.post_url), (Status.PUBLISHED, None, "https://instagram.com/p/abc"))

    def test_a_post_the_user_retried_is_left_to_its_new_message(self):
        post = self.make_post(status=Status.SCHEDULED)

        self.run_late_copy(post, self.lock_down())

        self.assertEqual((post.status, post.error_log), (Status.SCHEDULED, None))

    def test_a_failed_post_that_may_be_out_keeps_its_warning(self):
        """Its error is what the web app warns with before «Reintentar»: a copy that read nothing keeps it."""
        post = self.make_post(status=Status.FAILED, error_log="duplicate_content (137)")

        self.run_late_copy(post, self.database_error_at_the_read())

        self.assertEqual((post.status, post.error_log), (Status.FAILED, "duplicate_content (137)"))
