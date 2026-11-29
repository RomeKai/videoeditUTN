"""
SOCIAL_TIKTOK_PRIVACY_LEVELS: the TikTok privacy levels an environment lets a post go out with
(documents/ia/05, «Privacidad de TikTok permitida»). The cloud demo publishes for real and allows
only SELF_ONLY, so nobody publishes publicly by mistake. Empty (the default): all of them, as before.

One rule in three places: what the API offers (`tiktok.privacy_options` of GET /social-accounts/,
what the panel reads), what it accepts (create, bulk, update, retry) and what the publisher sends.
"""
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.utils import timezone

from apps.integrations.social import Account, AccountStatus, allowed_tiktok_privacy_levels
from apps.integrations.tests.helpers import PUBLISH, PUBLISHED, give_social_profile
from apps.videos.models import ScheduledPost
from apps.videos.tests.test_publisher import PublisherHarness
from apps.videos.tests.test_scheduled_posts_write import BULK, PostsWriteHarness, Platform, Status
from apps.videos.tests.test_social_accounts import LIST, PROVIDER, SocialAccountsHarness, linked

ONLY_ME = override_settings(SOCIAL_TIKTOK_PRIVACY_LEVELS=["SELF_ONLY"])
REFUSAL = (
    "En este entorno los videos de TikTok solo se pueden publicar como «Solo yo». "
    "Elegí esa opción en «Quién puede verlo»."
)
PUBLIC, PRIVATE = {"privacy_level": "PUBLIC_TO_EVERYONE"}, {"privacy_level": "SELF_ONLY"}


class SettingTests(TestCase):
    def test_empty_means_every_level(self):
        self.assertEqual(
            allowed_tiktok_privacy_levels(),
            ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"),
        )

    def test_the_levels_named_are_the_only_ones(self):
        with override_settings(SOCIAL_TIKTOK_PRIVACY_LEVELS=["SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS"]):
            self.assertEqual(allowed_tiktok_privacy_levels(), ("MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"))

    def test_a_misspelt_level_does_not_start_the_backend(self):
        """A typo must never read as «all of them»."""
        import os
        import subprocess
        import sys

        env = {**os.environ, "SOCIAL_TIKTOK_PRIVACY_LEVELS": "SELF_ONLY,PRIVATE"}
        run = subprocess.run(
            [sys.executable, "-c", "import django; django.setup()"], env=env, capture_output=True, text=True, timeout=120,
        )

        self.assertNotEqual(run.returncode, 0)
        self.assertIn("SOCIAL_TIKTOK_PRIVACY_LEVELS", run.stderr)
        self.assertIn("PRIVATE", run.stderr)


class OfferedTests(SocialAccountsHarness, TestCase):
    def options(self, accounts=None):
        give_social_profile(self.workspace, "PROFILE-KEY")
        with patch(f"{PROVIDER}.accounts", return_value=accounts or linked(TIKTOK="connected")):
            response = self.call("get", LIST)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()[0]["tiktok"]["privacy_options"]

    def test_without_the_setting_every_option_of_the_account_is_offered(self):
        self.assertEqual(self.options(), ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"])

    @ONLY_ME
    def test_only_the_allowed_levels_are_offered(self):
        self.assertEqual(self.options(), ["SELF_ONLY"])

    @ONLY_ME
    def test_the_accounts_own_options_are_limited_too(self):
        """Upload-Post reads them from TikTok (Account.tiktok)."""
        creator = {
            "privacy_options": ["PUBLIC_TO_EVERYONE", "FOLLOWER_OF_CREATOR", "SELF_ONLY"],
            "comment_disabled": False, "duet_disabled": False, "stitch_disabled": False,
        }
        accounts = [
            Account("TIKTOK", AccountStatus.CONNECTED, "@a", None, creator),
            Account("INSTAGRAM_REELS", AccountStatus.DISCONNECTED), Account("YOUTUBE_SHORTS", AccountStatus.DISCONNECTED),
        ]

        self.assertEqual(self.options(accounts), ["SELF_ONLY"])

    @override_settings(SOCIAL_TIKTOK_PRIVACY_LEVELS=["FOLLOWER_OF_CREATOR"])
    def test_an_account_with_none_of_the_allowed_levels_is_offered_nothing(self):
        self.assertEqual(self.options(), [])


class AcceptedTests(PostsWriteHarness):
    def tiktok(self, **body):
        return self.create(platform=Platform.TIKTOK, **body)

    def test_without_the_setting_every_level_is_accepted(self):
        self.assertEqual(self.tiktok(tiktok=PUBLIC).status_code, 201)

    @ONLY_ME
    def test_creating_with_another_level_is_a_400_that_says_which_one_to_choose(self):
        response = self.tiktok(tiktok=PUBLIC)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json(), {"tiktok": [REFUSAL]})
        self.assertEqual(ScheduledPost.objects.count(), 0)

    @ONLY_ME
    def test_creating_with_the_allowed_level_works(self):
        response = self.tiktok(tiktok=PRIVATE)

        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(response.json()["tiktok"]["privacy_level"], "SELF_ONLY")

    @ONLY_ME
    def test_a_draft_is_refused_too(self):
        self.assertEqual(self.tiktok(tiktok=PUBLIC, draft=True).json(), {"tiktok": [REFUSAL]})

    @ONLY_ME
    def test_bulk_refuses_the_whole_batch_and_says_which_post(self):
        _, other = self.make_clip(self.home, "Otro")
        posts = [
            {"video_clip": str(self.clip.pk), "platform": Platform.TIKTOK, "tiktok": PRIVATE},
            {"video_clip": str(other.pk), "platform": Platform.TIKTOK, "tiktok": PUBLIC},
        ]

        response = self.client.post(BULK, {"posts": posts}, format="json", **self.ws)

        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(response.json()["tiktok"], [REFUSAL])
        self.assertEqual(response.json().get("index"), 1)
        self.assertEqual(ScheduledPost.objects.count(), 0)

    @ONLY_ME
    def test_changing_the_level_of_a_post_is_refused(self):
        post = self.make_post(platform=Platform.TIKTOK, tiktok=PRIVATE)

        response = self.patch_post(post, tiktok=PUBLIC)

        self.assertEqual((response.status_code, response.json()), (400, {"tiktok": [REFUSAL]}))
        post.refresh_from_db()
        self.assertEqual(post.tiktok, PRIVATE)

    @ONLY_ME
    def test_a_draft_stored_before_the_limit_cannot_be_sent(self):
        post = self.make_post(platform=Platform.TIKTOK, status=Status.DRAFT, tiktok=PUBLIC)

        response = self.patch_post(post, publish_at=None)

        self.assertEqual((response.status_code, response.json()), (400, {"tiktok": [REFUSAL]}))
        post.refresh_from_db()
        self.assertEqual(post.status, Status.DRAFT)
        # With the allowed level in the same request, it goes out.
        self.assertEqual(self.patch_post(post, publish_at=None, tiktok=PRIVATE).status_code, 200)

    @ONLY_ME
    def test_a_failed_post_stored_before_the_limit_cannot_be_retried(self):
        post = self.make_post(
            platform=Platform.TIKTOK, status=Status.FAILED, tiktok=PUBLIC, error_log="provider_unavailable (x)",
            publish_at=timezone.now(),
        )

        response = self.post_action(post, "retry")

        self.assertEqual((response.status_code, response.json()), (400, {"tiktok": [REFUSAL]}))
        post.refresh_from_db()
        self.assertEqual(post.status, Status.FAILED)

    @ONLY_ME
    def test_the_other_networks_are_not_touched(self):
        self.assertEqual(self.create(platform=Platform.INSTAGRAM_REELS).status_code, 201)


class SentTests(PublisherHarness, TestCase):
    @ONLY_ME
    def test_a_post_scheduled_before_the_limit_is_never_sent_wider_than_it(self):
        post = self.make_post(Platform.TIKTOK, tiktok=PUBLIC)

        with patch(PUBLISH, return_value=PUBLISHED) as publish:
            result = self.run_task(post)

        publish.assert_not_called()
        self.assertTrue(result.failed())
        self.assertEqual(
            (post.status, post.error_log), (Status.FAILED, "tiktok_options_missing (privacy level not allowed here)"),
        )

    @ONLY_ME
    def test_a_post_with_the_allowed_level_goes_out(self):
        post = self.make_post(Platform.TIKTOK, tiktok=PRIVATE)

        with patch(PUBLISH, return_value=PUBLISHED) as publish:
            self.run_task(post)

        self.assertEqual(post.status, Status.PUBLISHED)
        self.assertEqual(publish.call_args.args[1].tiktok.privacy_level, "SELF_ONLY")

    def test_without_the_setting_a_public_post_goes_out(self):
        post = self.make_post(Platform.TIKTOK, tiktok=PUBLIC)

        with patch(PUBLISH, return_value=PUBLISHED):
            self.run_task(post)

        self.assertEqual(post.status, Status.PUBLISHED)
