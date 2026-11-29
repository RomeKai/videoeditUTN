"""
SocialProvider.post_link: the link of a post the provider already took, asked later (no network:
requests.request is replaced). One read-only call; it reads the answer's shape without trusting it.
"""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase, override_settings

from apps.integrations.social import LINK_TIMEOUT_SECONDS, PermanentError, PostLink, RetryableError, SocialProvider
from apps.integrations.social.ayrshare import AyrshareProvider
from apps.integrations.social.upload_post import UploadPostProvider

URL = "https://www.tiktok.com/@estudio/video/7300000000000000001"


def answer(status=200, body=None):
    response = MagicMock(status_code=status, headers={})
    if body is None:
        response.json.side_effect = ValueError("not JSON")
    else:
        response.json.return_value = body
    return response


@override_settings(AYRSHARE_API_KEY="api-key")
class AyrshareLinkTests(SimpleTestCase):
    REQUEST = "apps.integrations.social.ayrshare.requests.request"
    PROFILE = SimpleNamespace(provider="ayrshare", provider_ref="PROFILE-KEY-1")

    def ask(self, response, external_id="ayr-post-1", platform="TIKTOK"):
        with patch(self.REQUEST, return_value=response) as send:
            try:
                return AyrshareProvider().post_link(self.PROFILE, platform, external_id), send
            except Exception as exc:
                return exc, send

    def history(self, **line):
        return answer(body={"status": "success", "id": "ayr-post-1", "postIds": [{"platform": "tiktok", **line}]})

    def test_it_reads_the_post_by_its_id_with_the_profile_key(self):
        link, send = self.ask(self.history(id="7300000000000000001", postUrl=URL, status="success"))

        self.assertEqual(link, PostLink(post_url=URL))
        (method, url), kwargs = send.call_args
        self.assertEqual((method, url), ("get", "https://api.ayrshare.com/api/history/ayr-post-1"))
        self.assertEqual(kwargs["headers"]["Profile-Key"], "PROFILE-KEY-1")
        self.assertEqual(kwargs["timeout"], LINK_TIMEOUT_SECONDS)
        self.assertIsNone(kwargs["json"])
        self.assertEqual(send.call_count, 1)

    def test_a_video_tiktok_still_processes_has_no_link(self):
        link, _ = self.ask(self.history(id="pending", status="success"))

        self.assertEqual(link, PostLink())

    def test_a_video_tiktok_could_not_process_says_so(self):
        link, _ = self.ask(self.history(id="failed", status="error"))

        self.assertEqual(link, PostLink(failed=True))

    def test_a_failed_video_is_read_whatever_the_top_level_status_says(self):
        """Review of #218: `status: "error"` on top made it a rejection, and the failure was never seen."""
        for top in ("error", "success", None):
            with self.subTest(top=top):
                body = {"id": "ayr-post-1", "postIds": [{"platform": "tiktok", "id": "failed", "status": "error"}],
                        "errors": [{"platform": "tiktok", "code": 531, "message": "Texto del proveedor"}]}
                if top:
                    body["status"] = top

                link, _ = self.ask(answer(body=body))

                self.assertEqual(link, PostLink(failed=True))

    def test_a_link_is_read_whatever_the_top_level_status_says(self):
        body = {"status": "error", "postIds": [{"platform": "tiktok", "id": "73", "postUrl": URL, "status": "success"}]}

        link, _ = self.ask(answer(body=body))

        self.assertEqual(link, PostLink(post_url=URL))

    def test_an_error_without_lines_is_still_an_error(self):
        for body in ({"status": "error", "code": 221, "postIds": []}, {"status": "error", "message": "x"}):
            with self.subTest(body=body):
                error, _ = self.ask(answer(200, body))
                self.assertIsInstance(error, PermanentError)

    def test_an_error_status_with_lines_is_not_read_as_the_post(self):
        """Only a 2xx is the post: a 4xx or 5xx with `postIds` in its body is the error it says."""
        body = {"status": "error", "postIds": [{"platform": "tiktok", "id": "failed"}]}

        self.assertIsInstance(self.ask(answer(400, body))[0], PermanentError)
        self.assertIsInstance(self.ask(answer(503, body))[0], RetryableError)

    def test_only_the_line_of_the_posts_network_counts(self):
        body = {"status": "success", "postIds": [{"platform": "instagram", "postUrl": "https://www.instagram.com/reel/x/"}]}

        link, _ = self.ask(answer(body=body))

        self.assertEqual(link, PostLink())

    def test_a_link_that_is_not_https_or_too_long_is_not_one(self):
        for url in ("http://www.tiktok.com/@a/video/1", "javascript:alert(1)", "https://t.co/" + "a" * 500, 7):
            with self.subTest(url=url):
                link, _ = self.ask(self.history(id="1", postUrl=url))
                self.assertEqual(link, PostLink())

    def test_the_id_is_one_segment_of_the_path(self):
        _, send = self.ask(self.history(id="pending"), external_id="../profiles?x=1")

        self.assertEqual(send.call_args.args[1], "https://api.ayrshare.com/api/history/..%2Fprofiles%3Fx%3D1")

    def test_a_post_ayrshare_does_not_know_is_a_refusal_not_a_link(self):
        body = {"action": "history", "status": "error", "code": 221, "message": "History not found."}

        error, _ = self.ask(answer(400, body))

        self.assertIsInstance(error, PermanentError)
        self.assertEqual(error.detail, "ayrshare http=400 code=221")

    def test_ayrshare_down_is_retryable(self):
        error, _ = self.ask(answer(503))

        self.assertIsInstance(error, RetryableError)

    def test_nothing_is_asked_without_a_profile_key_or_an_id(self):
        with patch(self.REQUEST) as send:
            with self.assertRaises(PermanentError):
                AyrshareProvider().post_link(SimpleNamespace(provider_ref=""), "TIKTOK", "ayr-post-1")
            self.assertIsNone(AyrshareProvider().post_link(self.PROFILE, "TIKTOK", ""))
        send.assert_not_called()


@override_settings(UPLOAD_POST_API_KEY="api-key")
class UploadPostLinkTests(SimpleTestCase):
    REQUEST = "apps.integrations.social.upload_post.requests.request"
    PROFILE = SimpleNamespace(provider="upload_post", provider_ref="oc-test-ws-1")

    def ask(self, body, status=200):
        with patch(self.REQUEST, return_value=answer(status, body)) as send:
            try:
                return UploadPostProvider().post_link(self.PROFILE, "TIKTOK", "onecreator-post-7-v0"), send
            except Exception as exc:
                return exc, send

    def test_it_reads_the_status_of_the_upload(self):
        body = {"request_id": "onecreator-post-7-v0", "status": "completed", "results": [
            {"platform": "tiktok", "status": "completed", "success": True, "url": URL},
        ]}

        link, send = self.ask(body)

        self.assertEqual(link, PostLink(post_url=URL))
        (method, url), kwargs = send.call_args
        self.assertEqual((method, url), ("get", "https://api.upload-post.com/api/uploadposts/status"))
        self.assertEqual(kwargs["params"], {"request_id": "onecreator-post-7-v0"})
        self.assertEqual(kwargs["timeout"], LINK_TIMEOUT_SECONDS)
        self.assertEqual(send.call_count, 1)

    def test_an_entry_without_a_link_has_none(self):
        body = {"status": "completed", "results": [{"platform": "tiktok", "status": "completed", "success": True}]}

        self.assertEqual(self.ask(body)[0], PostLink())

    def test_an_upload_it_no_longer_knows_has_no_link(self):
        self.assertEqual(self.ask({"status": "not_found", "results": []})[0], PostLink())

    def test_an_upload_that_is_not_there_is_not_called_a_missing_profile(self):
        from apps.integrations.social.errors import PROVIDER_REJECTED

        error, _ = self.ask({"success": False, "message": "Not found"}, status=404)

        self.assertIsInstance(error, PermanentError)
        self.assertEqual((error.code, error.detail), (PROVIDER_REJECTED, "upload-post http=404 upload not found"))

    def test_upload_post_down_is_retryable(self):
        self.assertIsInstance(self.ask(None, status=502)[0], RetryableError)


class DefaultTests(SimpleTestCase):
    def test_a_provider_that_does_not_say_cannot_tell_later(self):
        self.assertIsNone(SocialProvider.post_link(object(), object(), "TIKTOK", "id"))
