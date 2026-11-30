"""
Zoom guiado: el interruptor AI_GUIDED_ZOOM_ENABLED en la API.

Apagado (el valor por defecto), el layout ``guided_zoom`` se rechaza en el PATCH
del proyecto, en el alias ``layout`` de la creación y en un rerender, y
``pricing.guided_zoom_enabled`` le dice a la web que no lo ofrezca. Prendido, es
un layout más: cuesta lo mismo y deja los clips con el estilo viejo como cualquier otro.
"""
from decimal import Decimal

from django.test import override_settings
from django.urls import reverse
from rest_framework import serializers
from rest_framework.test import APITestCase

from apps.payments.models import Transaction
from apps.videos.models import VideoProject
from apps.videos.serializers import GUIDED_ZOOM_DISABLED, VideoProjectSerializer
from apps.videos.services.ai.contracts import ProjectConfig
from apps.videos.tests.fakes import CapturedTaskFailures
from apps.videos.tests.test_clip_actions import RESERVED, ClipActionsHarness, project_url

ON = override_settings(AI_GUIDED_ZOOM_ENABLED=True)


class GuidedZoomSwitchTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    def patch_project(self, project, body):
        return self.client.patch(reverse("project-detail", args=[project.pk]), body, format="json")

    def test_the_layout_fits_in_its_column(self):
        field = VideoProject._meta.get_field("render_layout")
        self.assertIn("guided_zoom", VideoProject.Layout.values)
        self.assertEqual(VideoProject.Layout.GUIDED_ZOOM.label, "Zoom guiado (IA)")
        self.assertTrue(all(len(value) <= field.max_length for value in VideoProject.Layout.values))
        self.assertEqual(field.default, VideoProject.Layout.FILL)  # never the default

    def test_off_the_patch_refuses_it(self):
        project, _clip = self.whole_video()

        response = self.patch_project(project, {"render_layout": "guided_zoom"})

        self.assertEqual(response.status_code, 400, response.content[:300])
        self.assertEqual(response.data["render_layout"], [GUIDED_ZOOM_DISABLED])
        project.refresh_from_db()
        self.assertEqual(project.render_layout, "fill")

    @ON
    def test_on_the_patch_saves_it_and_the_clips_are_outdated_like_with_any_layout(self):
        project, clip = self.whole_video()

        response = self.patch_project(project, {"render_layout": "guided_zoom"})

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual(response.data["render_layout"], "guided_zoom")
        self.assertTrue(response.data["render_outdated"])
        self.assertTrue(next(c for c in response.data["clips"] if c["id"] == str(clip.pk))["style_outdated"])

    def test_off_a_rerender_refuses_it_before_reserving_anything(self):
        project, _clip = self.whole_video()
        before = self.balances()

        response, delay = self.post(project_url(project, "rerender"), {"render_layout": "guided_zoom"})

        self.assertEqual(response.status_code, 400, response.content[:300])
        delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())
        self.assertEqual(self.balances(), before)

    @ON
    def test_on_a_rerender_costs_the_same_as_with_any_other_layout(self):
        costs = {}
        for layout in ("blurred", "guided_zoom"):
            project, _clip = self.whole_video()
            before = self.balances()[0]
            response, _delay = self.post(project_url(project, "rerender"), {"render_layout": layout}, execute=False)
            self.assertLess(response.status_code, 300, response.content[:300])
            costs[layout] = before - self.balances()[0]
            project.refresh_from_db()
            self.assertEqual(project.render_layout, layout)

        self.assertGreater(costs["blurred"], Decimal("0"))
        self.assertEqual(costs["guided_zoom"], costs["blurred"])

    def create(self, **fields):
        import tempfile
        from unittest.mock import patch

        from django.core.files.uploadedfile import SimpleUploadedFile

        from apps.videos.services.media_validation import MediaInfo

        probed = MediaInfo(duration_s=10.0, width=1920, height=1080, mime="video/mp4")
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media), \
                patch("apps.videos.services.media_validation.validate_upload", return_value=probed), \
                patch("apps.videos.views.process_initial_ingestion.delay") as ingestion:
            response = self.client.post(reverse("project-list"), {
                "title": "Charla", **fields,
                "source_file": SimpleUploadedFile("v.mp4", b"0" * 10, content_type="video/mp4"),
            }, format="multipart")
        return response, ingestion

    def test_off_the_creation_refuses_it_and_nothing_is_created_or_reserved(self):
        for field in ("render_layout", "layout"):
            with self.subTest(field=field):
                before, projects = self.balances(), VideoProject.objects.count()

                response, ingestion = self.create(**{field: "guided_zoom"})

                self.assertEqual(response.status_code, 400, response.content[:300])
                self.assertEqual(response.data[field], [GUIDED_ZOOM_DISABLED])
                ingestion.assert_not_called()
                self.assertEqual(VideoProject.objects.count(), projects)
                self.assertEqual(self.balances(), before)

    @ON
    def test_on_the_creation_saves_it(self):
        response, _ingestion = self.create(render_layout="guided_zoom")

        self.assertEqual(response.status_code, 201, response.content[:300])
        self.assertEqual(VideoProject.objects.get(pk=response.data["id"]).render_layout, "guided_zoom")

    def test_the_alias_validator_follows_the_switch(self):
        with self.assertRaises(serializers.ValidationError) as refused:
            VideoProjectSerializer._validate_layout_alias({"layout": "guided_zoom"})
        self.assertEqual(refused.exception.detail, {"layout": GUIDED_ZOOM_DISABLED})
        self.assertEqual(VideoProjectSerializer._validate_layout_alias({"layout": "blurred"}), "blurred")
        with ON:
            self.assertEqual(VideoProjectSerializer._validate_layout_alias({"layout": "guided_zoom"}), "guided_zoom")

    def test_the_field_validator_follows_the_switch(self):
        serializer = VideoProjectSerializer()
        with self.assertRaises(serializers.ValidationError):
            serializer.validate_render_layout("guided_zoom")
        self.assertEqual(serializer.validate_render_layout("fit"), "fit")
        with ON:
            self.assertEqual(serializer.validate_render_layout("guided_zoom"), "guided_zoom")

    def test_pricing_tells_the_web_app_whether_to_offer_it(self):
        self.assertIs(self.client.get(reverse("pricing")).data["guided_zoom_enabled"], False)
        with ON:
            self.assertIs(self.client.get(reverse("pricing")).data["guided_zoom_enabled"], True)

    def test_a_prompt_cannot_choose_it(self):
        """Prompt-to-Edit picks among its own layouts: this one is only chosen by hand."""
        with self.assertRaises(ValueError):
            ProjectConfig(render_layout="guided_zoom")
