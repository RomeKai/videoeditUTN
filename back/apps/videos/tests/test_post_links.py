"""
The link of a post that went out without one (documents/ia/05, «El link que llega después»).

TikTok accepts the video and processes it afterwards: the post is PUBLISHED with `post_url` null.
fill_post_links asks the provider later (SocialProvider.post_link, replaced here: no HTTP) and
writes the link when there is one. It never publishes, never changes a status, asks once per post
per run, a bounded number of posts per run, and stops after POST_LINK_WINDOW.
"""
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone

from apps.integrations.models import SocialProfile
from apps.integrations.social import PermanentError, PostLink, RetryableError
from apps.integrations.social.errors import PROVIDER_REJECTED
from apps.integrations.tests.helpers import PUBLISH, give_social_profile, take_social_profile
from apps.users.models import Workspace
from apps.videos.models import ScheduledPost, VideoClip, VideoProject
from apps.videos.tasks import social as tasks
from apps.videos.tasks.social import fill_post_links

User = get_user_model()
Status, Platform = ScheduledPost.Status, ScheduledPost.Platform

LINK = "apps.integrations.social.ayrshare.AyrshareProvider.post_link"
URL = "https://www.tiktok.com/@estudio/video/7300000000000000001"


class PostLinkHarness(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        user = User.objects.create_user(username="links", email="links@test.com", password="pw")
        self.workspace = Workspace.objects.create(name="Links", owner=user)
        give_social_profile(self.workspace, "PROFILE-KEY")
        self.project = VideoProject.objects.create(workspace=self.workspace, uploaded_by=user, title="P")
        self.clip = VideoClip.objects.create(project=self.project, title="C", start_time=0.0, end_time=10.0)
        self.post = self.out()

    def out(self, age=timedelta(minutes=10), **fields):
        """A post the provider took `age` ago, with no link."""
        values = dict(
            video_clip=self.clip, platform=Platform.TIKTOK, publish_at=timezone.now() - age,
            status=Status.PUBLISHED, external_id="ayr-post-1", post_url=None,
            tiktok={"privacy_level": "SELF_ONLY"},
        )
        values.update(fields)
        post = ScheduledPost.objects.create(**values)
        ScheduledPost.objects.filter(pk=post.pk).update(updated_at=timezone.now() - age)
        return post

    def run_sweep(self, answer=PostLink(post_url=URL)):
        effect = {"side_effect": answer} if callable(answer) or isinstance(answer, Exception) else {"return_value": answer}
        with patch(LINK, **effect) as link, patch(PUBLISH) as publish:
            result = fill_post_links()
        publish.assert_not_called()  # it never publishes
        return link, result

    def mark_seconds(self, post=None):
        """How long until the post is asked about again (the in-memory cache of the tests keeps the expiry)."""
        import time

        key = cache.make_key(tasks._post_link_key((post or self.post).pk))
        return cache._expire_info[key] - time.time()

    def state(self, post=None):
        post = post or self.post
        post.refresh_from_db()
        return post.status, post.post_url


class FillPostLinksTests(PostLinkHarness):
    def test_the_link_the_provider_has_now_is_stored(self):
        """The real test of 2026-11-29: Ayrshare took a TikTok post, the id stayed «pending» and nobody asked again."""
        link, result = self.run_sweep()

        self.assertEqual(self.state(), (Status.PUBLISHED, URL))
        profile = SocialProfile.objects.get(workspace=self.workspace)
        link.assert_called_once_with(profile, Platform.TIKTOK, "ayr-post-1")
        self.assertEqual(result, "Asked 1, filled 1.")

    def test_only_the_link_is_written(self):
        before = ScheduledPost.objects.filter(pk=self.post.pk).values().get()

        self.run_sweep()

        after = ScheduledPost.objects.filter(pk=self.post.pk).values().get()
        self.assertEqual({name for name in after if after[name] != before[name]}, {"post_url"})

    def test_no_link_yet_leaves_the_post_as_it_is_and_asks_again_later(self):
        link, _ = self.run_sweep(PostLink())
        self.assertEqual(self.state(), (Status.PUBLISHED, None))
        self.assertEqual(link.call_count, 1)

        link, _ = self.run_sweep()  # the next run, a moment later: not asked again yet
        link.assert_not_called()
        self.assertEqual(self.state(), (Status.PUBLISHED, None))

        cache.delete(tasks._post_link_key(self.post.pk))  # its pause passed
        self.run_sweep()
        self.assertEqual(self.state(), (Status.PUBLISHED, URL))

    def test_the_pause_grows_with_the_age_of_the_post(self):
        pauses = [tasks._post_link_pause(age) for age in (timedelta(minutes=5), timedelta(hours=2), timedelta(hours=30))]

        self.assertEqual(pauses, sorted(pauses))
        self.assertLess(pauses[0], 5 * 60)  # every run of the beat at first
        self.assertGreater(pauses[-1], 3600)

    def test_it_stops_asking_after_the_window(self):
        old = self.out(age=tasks.POST_LINK_WINDOW + timedelta(minutes=1), external_id="ayr-old")
        ScheduledPost.objects.filter(pk=self.post.pk).delete()

        link, _ = self.run_sweep()

        link.assert_not_called()
        self.assertEqual(self.state(old), (Status.PUBLISHED, None))

    def test_a_post_that_just_went_out_is_not_asked_about_yet(self):
        ScheduledPost.objects.filter(pk=self.post.pk).update(updated_at=timezone.now())

        link, _ = self.run_sweep()

        link.assert_not_called()

    def test_only_published_posts_without_a_link_and_with_an_id_are_asked_about(self):
        ScheduledPost.objects.filter(pk=self.post.pk).delete()
        for index, fields in enumerate((
            {"status": Status.FAILED, "error_log": "outcome_unknown (x)"},
            {"status": Status.PROCESSING},
            {"status": Status.SCHEDULED},
            {"post_url": "https://www.tiktok.com/@a/video/1"},
            {"external_id": None},
            {"external_id": ""},
            {"publish_route": "direct"},
        )):
            with self.subTest(fields=fields):
                post = self.out(**{"external_id": f"ayr-{index}", **fields})
                before = self.state(post)

                link, _ = self.run_sweep()

                link.assert_not_called()
                self.assertEqual(self.state(post), before)
                post.delete()

    def test_a_status_is_never_changed_and_a_post_that_moved_on_gets_no_link(self):
        def moved_meanwhile(profile, platform, external_id):
            ScheduledPost.objects.filter(pk=self.post.pk).update(status=Status.FAILED)
            return PostLink(post_url=URL)

        self.run_sweep(moved_meanwhile)

        self.assertEqual(self.state(), (Status.FAILED, None))

    def test_a_video_the_network_could_not_process_stays_published(self):
        """Ayrshare: `id: "failed"` may still turn into the real id; nobody acts on it alone."""
        with self.assertLogs("apps.videos.tasks.social", level="WARNING") as logs:
            self.run_sweep(PostLink(failed=True))

        self.assertEqual(self.state(), (Status.PUBLISHED, None))
        self.assertIn("publish.link_network_failed", "\n".join(logs.output))

    def test_a_failed_video_is_logged_once_and_not_asked_about_again(self):
        """Review of #218: the warning was written on every ask, about 40 times in the window."""
        self.run_sweep(PostLink(failed=True))

        # Its mark lasts as long as the window: longer than any pause.
        self.assertGreater(self.mark_seconds(), tasks.POST_LINK_WINDOW.total_seconds() - 60)
        with self.assertNoLogs("apps.videos.tasks.social", level="WARNING"):
            link, _ = self.run_sweep(PostLink(failed=True))
        link.assert_not_called()

    def test_a_link_that_was_not_stored_is_not_reported_as_filled(self):
        def moved_meanwhile(profile, platform, external_id):
            ScheduledPost.objects.filter(pk=self.post.pk).update(status=Status.FAILED)
            return PostLink(post_url=URL)

        with self.assertLogs("apps.videos.tasks.social", level="INFO") as logs:
            _, result = self.run_sweep(moved_meanwhile)

        self.assertEqual(result, "Asked 1, filled 0.")
        self.assertNotIn("publish.link_filled", "\n".join(logs.output))
        self.assertIn("publish.link_not_stored", "\n".join(logs.output))

    def test_after_a_provider_that_did_not_answer_an_old_post_is_asked_about_on_the_next_run(self):
        """Review of #218: its mark, taken before the call, cost it up to two hours for a blip."""
        ScheduledPost.objects.filter(pk=self.post.pk).update(updated_at=timezone.now() - timedelta(hours=30))
        for failure in (RetryableError(detail="ayrshare http=503"), ValueError("boom")):
            with self.subTest(failure=type(failure).__name__):
                cache.clear()
                self.run_sweep(failure)

                self.assertLessEqual(self.mark_seconds(), tasks.POST_LINK_RETRY_SECONDS)
                self.assertLess(tasks.POST_LINK_RETRY_SECONDS, 5 * 60)  # shorter than the beat's interval

    def test_a_post_the_provider_refuses_keeps_its_long_pause(self):
        ScheduledPost.objects.filter(pk=self.post.pk).update(updated_at=timezone.now() - timedelta(hours=30))

        self.run_sweep(PermanentError(PROVIDER_REJECTED, "ayrshare http=400 code=221"))

        self.assertGreater(self.mark_seconds(), 3600)

    def test_a_run_asks_about_a_bounded_number_of_posts_newest_first(self):
        older = [self.out(age=timedelta(hours=1 + index), external_id=f"ayr-old-{index}") for index in range(4)]

        with patch.object(tasks, "POST_LINK_BATCH", 3):
            link, result = self.run_sweep(PostLink())

        self.assertEqual(link.call_count, 3)
        self.assertEqual([call.args[2] for call in link.call_args_list], ["ayr-post-1", "ayr-old-0", "ayr-old-1"])
        self.assertEqual(result, "Asked 3, filled 0.")
        # The ones left out are first in the next run: the ones just asked about wait their pause.
        with patch.object(tasks, "POST_LINK_BATCH", 3):
            link, _ = self.run_sweep(PostLink())
        self.assertEqual([call.args[2] for call in link.call_args_list], ["ayr-old-2", "ayr-old-3"])
        self.assertEqual(len(older), 4)

    def test_a_slow_run_stops_asking(self):
        for index in range(3):
            self.out(external_id=f"ayr-more-{index}")

        with patch.object(tasks, "POST_LINK_RUN_SECONDS", -1):  # its time is already up
            link, result = self.run_sweep(PostLink())

        link.assert_not_called()
        self.assertEqual(result, "Asked 0, filled 0.")

    def test_a_provider_that_does_not_answer_is_left_alone_for_the_rest_of_the_run(self):
        for index in range(3):
            self.out(external_id=f"ayr-more-{index}")

        link, result = self.run_sweep(RetryableError(detail="ayrshare http=503"))

        self.assertEqual(link.call_count, 1)
        self.assertEqual(result, "Asked 1, filled 0.")

    def test_a_post_the_provider_does_not_know_does_not_stop_the_others(self):
        other = self.out(age=timedelta(minutes=30), external_id="ayr-known")

        def answers(profile, platform, external_id):
            if external_id == "ayr-post-1":
                raise PermanentError(PROVIDER_REJECTED, "ayrshare http=400 code=221")
            return PostLink(post_url=URL)

        link, _ = self.run_sweep(answers)

        self.assertEqual(link.call_count, 2)
        self.assertEqual(self.state(), (Status.PUBLISHED, None))
        self.assertEqual(self.state(other), (Status.PUBLISHED, URL))

    def test_an_unexpected_error_of_one_post_does_not_stop_the_run(self):
        other = self.out(age=timedelta(minutes=30), external_id="ayr-known")

        def answers(profile, platform, external_id):
            if external_id == "ayr-post-1":
                raise ValueError("SECRET-PROVIDER-TEXT")
            return PostLink(post_url=URL)

        with self.assertLogs("apps.videos.tasks.social", level="INFO") as logs:
            self.run_sweep(answers)

        self.assertEqual(self.state(other), (Status.PUBLISHED, URL))
        self.assertNotIn("SECRET-PROVIDER-TEXT", "\n".join(logs.output))  # the class, never the message

    def test_a_workspace_without_its_profile_is_not_asked_about(self):
        take_social_profile(self.workspace)

        link, _ = self.run_sweep()

        link.assert_not_called()
        self.assertEqual(self.state(), (Status.PUBLISHED, None))

    def test_a_provider_that_cannot_tell_later_changes_nothing(self):
        self.run_sweep(None)

        self.assertEqual(self.state(), (Status.PUBLISHED, None))

    def test_two_runs_at_once_ask_once(self):
        calls = []

        def a_second_run_meanwhile(profile, platform, external_id):
            calls.append(external_id)
            if len(calls) == 1:
                fill_post_links()  # inside the first run's call: the same patch answers it
            return PostLink()

        self.run_sweep(a_second_run_meanwhile)

        self.assertEqual(calls, ["ayr-post-1"])

    def test_without_the_cache_nobody_asks(self):
        """`add` on the fail-open cache answers None with Redis down: no mark, no call (never a storm)."""
        with patch("django.core.cache.cache.add", return_value=None):
            link, _ = self.run_sweep()

        link.assert_not_called()


class BeatTests(TestCase):
    def test_the_sweep_is_on_the_beat(self):
        entries = [e for e in settings.CELERY_BEAT_SCHEDULE.values() if e["task"] == "apps.videos.tasks.fill_post_links"]

        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["schedule"], 5 * 60)
        self.assertEqual(fill_post_links.name, "apps.videos.tasks.fill_post_links")
