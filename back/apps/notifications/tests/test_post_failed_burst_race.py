"""
The post_failed burst limit holds when failures land at the same moment in several workers
(documents/ia/05, «Muchas fallas juntas»): the count and the write are one transaction under the
workspace's burst lock (services._lock_post_burst), so the summary is written once.
"""
import threading
import time
from unittest.mock import patch

from django.db import connection
from django.test import TransactionTestCase

from apps.notifications import services
from apps.notifications.models import Notification
from apps.videos.models import ScheduledPost, VideoClip, VideoProject

from .helpers import join, make_user, team


def _someone_waits_for_the_burst_lock():
    """A session of this database waits for a burst lock (pg_locks is the whole server's)."""
    namespace = getattr(services, 'POST_BURST_LOCK_NAMESPACE', None)
    if namespace is None:
        return False  # a release without the lock: nobody can wait for it
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND objsubid = 2"
            " AND classid = %s AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
            [namespace % 2 ** 32],
        )
        return cursor.fetchone()[0] > 0


class PostFailedBurstRaceTests(TransactionTestCase):
    def setUp(self):
        self.ana, edu = make_user('ana'), make_user('edu')
        self.workspace = team(self.ana)
        join(self.workspace, edu)
        video = VideoProject.objects.create(workspace=self.workspace, uploaded_by=edu, title='Entrevista')
        self.posts = []
        for n in range(5):
            clip = VideoClip.objects.create(
                project=video, title=f'Clip {n}', start_time=0, end_time=5, status=VideoClip.Status.COMPLETED,
                s3_object_key='k',
            )
            post = ScheduledPost(
                video_clip=clip, platform=ScheduledPost.Platform.TIKTOK, status=ScheduledPost.Status.FAILED,
                publish_at='2030-01-01T00:00:00Z', error_log='provider_rejected',
            )
            post.seo_decided = True
            post.save()
            self.posts.append(post)

    @staticmethod
    def failed(post):
        return ScheduledPost.objects.select_related('video_clip__project__workspace').get(pk=post.pk)

    def test_two_failures_at_once_after_the_third_write_one_summary(self):
        for post in self.posts[:3]:
            services._write_post_failed(self.failed(post))
        self.assertEqual(Notification.objects.filter(user=self.ana).count(), 3)

        first_in, second_in = threading.Event(), threading.Event()
        real_write = services._write

        def write_when_both_decided(*args, **kwargs):
            if not first_in.is_set():
                first_in.set()
                # The first worker already counted «3 told, no summary»: it writes only once the second one
                # decided too (it reaches _write) or waits for the burst lock (it cannot decide yet).
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if second_in.is_set() or _someone_waits_for_the_burst_lock():
                        break
                    time.sleep(0.02)
            else:
                second_in.set()
            return real_write(*args, **kwargs)

        errors = []

        def worker(post):
            try:
                services._write_post_failed(self.failed(post))
            except Exception as exc:  # noqa: BLE001 — the test reports it
                errors.append(exc)
            finally:
                connection.close()

        with patch.object(services, '_write', write_when_both_decided):
            first = threading.Thread(target=worker, args=(self.posts[3],))
            first.start()
            self.assertTrue(first_in.wait(10))
            second = threading.Thread(target=worker, args=(self.posts[4],))
            second.start()
            first.join(20)
            second.join(20)

        self.assertEqual(errors, [])
        summaries = Notification.objects.filter(user=self.ana, reason=services.SEVERAL_POSTS_FAILED)
        self.assertEqual(summaries.count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.ana).count(), 4)
