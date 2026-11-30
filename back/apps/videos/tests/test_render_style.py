"""
El estilo guardado y el de los clips (revisión de #213).

- Los colores se guardan en mayúsculas y se comparan sin mirar las mayúsculas:
  #ff2d55 por #FF2D55 no es un cambio de estilo, ni '1:Post' por '1:1'.
- Cada render guarda con su archivo el estilo que leyó (VideoClip.rendered_style).
  Un PATCH del proyecto que cambia lo que lee el render no renderiza: el proyecto
  lo dice (render_outdated) y cada clip entregado también (style_outdated),
  hasta que se rendericen de nuevo.
"""
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.payments.models import Transaction
from apps.videos.models import BrandKit, VideoClip, VideoProject, normalize_color
from apps.videos.tasks import render_clip_task
from apps.videos.tests.fakes import CapturedTaskFailures
from apps.videos.tests.test_clip_actions import DONE, FAILED, RESERVED, ClipActionsHarness, project_url
from apps.videos.tests.test_render_clip_claims import ClaimHarness


class ColorsTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    def patch_project(self, project, body):
        return self.client.patch(reverse("project-detail", args=[project.pk]), body, format="json")

    def test_only_a_hexadecimal_color_changes(self):
        self.assertEqual(normalize_color("#ff2d55"), "#FF2D55")
        self.assertEqual(normalize_color(" #abc "), "#ABC")
        for other in ("white", "", None, 7, "#zzzzzz"):
            self.assertEqual(normalize_color(other), other)

    def test_the_same_color_in_other_case_is_not_a_change_of_style(self):
        """Review of #213: #ff2d55 for #FF2D55, with a kit, reserved and charged a render of the same video."""
        project, _clip = self.whole_video()
        VideoProject.objects.filter(pk=project.pk).update(
            trending_color="#FF2D55", subtitle_color="#ffff00", aspect_ratio="1:1",
        )
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")

        for style in (
            {"trending_color": "#ff2d55"},
            {"subtitle_color": "#FFFF00"},  # the row has it in lower case (saved before)
            {"aspect_ratio": "1:Post"},  # the name the square ratio had
        ):
            with self.subTest(style=style):
                response, delay = self.post(project_url(project, "rerender"), {"brand_kit": str(kit.pk), **style})

                self.assertEqual(response.status_code, 400, response.content[:300])
                self.assertEqual(response.data["code"], "brand_kit_not_rendered")
                delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

    def test_every_field_of_a_rerender_is_in_the_style_that_is_compared(self):
        from apps.videos.views_clips import RERENDER_FIELDS

        self.assertLessEqual(set(RERENDER_FIELDS), set(VideoProject.RENDER_STYLE_FIELDS))

    def test_another_color_is_a_change(self):
        project, _clip = self.whole_video()
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")

        response, _delay = self.post(
            project_url(project, "rerender"), {"brand_kit": str(kit.pk), "trending_color": "#ff2d56"},
        )

        self.assertEqual(response.status_code, 202, response.content[:300])
        project.refresh_from_db()
        self.assertEqual(project.trending_color, "#FF2D56")

    def test_colors_are_stored_in_capitals(self):
        project, _clips = self.finished(statuses=(FAILED,))

        response = self.patch_project(project, {"trending_color": "#00ff80", "subtitle_color": "#abcdef"})

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual((response.data["trending_color"], response.data["subtitle_color"]), ("#00FF80", "#ABCDEF"))
        project.refresh_from_db()
        self.assertEqual((project.trending_color, project.subtitle_color), ("#00FF80", "#ABCDEF"))

    def test_the_colors_of_a_brand_kit_too(self):
        response = self.client.post(reverse("brandkit-list"), {
            "name": "Marca", "primary_color": "#aabbcc", "secondary_color": "#0a0b0c", "accent_color": "#ffee00",
        }, format="json")

        self.assertEqual(response.status_code, 201, response.content[:300])
        kit = BrandKit.objects.get(pk=response.data["id"])
        self.assertEqual((kit.primary_color, kit.secondary_color, kit.accent_color), ("#AABBCC", "#0A0B0C", "#FFEE00"))


class RenderOutdatedTests(CapturedTaskFailures, ClipActionsHarness, APITestCase):
    """Review of #213: a PATCH of what the render reads left the saved style unlike the clips, and nothing said so."""

    def patch_project(self, project, body):
        return self.client.patch(reverse("project-detail", args=[project.pk]), body, format="json")

    def detail(self, project):
        return self.client.get(reverse("project-detail", args=[project.pk])).data

    def flags(self, data):
        # The clips by where they start: the response does not promise an order.
        return data["render_outdated"], [
            clip["style_outdated"] for clip in sorted(data["clips"], key=lambda clip: clip["start_time"])
        ]

    def test_a_patch_of_the_style_says_the_clips_do_not_have_it_yet(self):
        project, (done, failed) = self.finished()  # rendered before the column: no style of their own
        self.assertEqual(self.flags(self.detail(project)), (False, [False, False]))

        response = self.patch_project(project, {"render_layout": "blurred", "subtitle_position": "top"})

        self.assertEqual(response.status_code, 200, response.content[:300])
        # The delivered clip is still the old style; the failed one has no file.
        self.assertEqual(self.flags(response.data), (True, [True, False]))
        self.assertEqual(self.flags(self.detail(project)), (True, [True, False]))
        row = next(row for row in self.client.get(reverse("project-list")).data["results"] if row["id"] == str(project.pk))
        self.assertTrue(row["render_outdated"])
        done.refresh_from_db()
        failed.refresh_from_db()
        # The style its file was rendered with, kept by that PATCH.
        self.assertEqual((done.rendered_style["render_layout"], done.rendered_style["subtitle_position"]), ("fill", "bottom"))
        self.assertIsNone(failed.rendered_style)
        self.assertFalse(any("rendered_style" in clip for clip in response.data["clips"]))

        # Back to the style of the clips: nothing is outdated.
        back = self.patch_project(project, {"render_layout": "fill", "subtitle_position": "bottom"})
        self.assertEqual(self.flags(back.data), (False, [False, False]))

    def test_what_no_render_reads_is_never_outdated(self):
        project, (done, _failed) = self.finished()
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")

        response = self.patch_project(project, {
            "title": "Otro", "brand_kit": str(kit.pk),
            # The same style, written another way.
            "trending_color": project.trending_color.lower(), "render_layout": project.render_layout,
        })

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual(self.flags(response.data), (False, [False, False]))
        done.refresh_from_db()
        self.assertIsNone(done.rendered_style)

    def test_the_framing_is_read_by_the_render_too(self):
        project, _clips = self.finished(statuses=(DONE,))

        response = self.patch_project(project, {"manual_camera_zoom": 1.5})

        self.assertEqual(self.flags(response.data), (True, [True]))

    def test_a_clip_rendered_with_the_saved_style_is_not_outdated(self):
        project, (first, second) = self.finished(statuses=(DONE, DONE))
        self.patch_project(project, {"render_layout": "blurred"})
        project.refresh_from_db()
        # What its render saves (RenderEngine.render_clip): the style it read.
        VideoClip.objects.filter(pk=first.pk).update(rendered_style=project.render_style())

        self.assertEqual(self.flags(self.detail(project)), (True, [False, True]))

        VideoClip.objects.filter(pk=second.pk).update(rendered_style=project.render_style())
        self.assertEqual(self.flags(self.detail(project)), (False, [False, False]))

    def test_a_clip_that_is_rendering_is_not_outdated(self):
        project, (clip,) = self.finished(statuses=(DONE,))
        self.patch_project(project, {"render_layout": "blurred"})
        VideoClip.objects.filter(pk=clip.pk).update(status=VideoClip.Status.RENDERING)

        self.assertEqual(self.flags(self.detail(project)), (False, [False]))

    def test_a_kit_alone_is_never_a_render_also_over_an_outdated_style(self):
        """
        Review of #219: it reserved 15 tokens for a kit that changed no video. A kit without a
        logo over a video without subtitles still changes none (test_brand_kit_render.py has
        the kits that do). A rerender without a body applies the style.
        """
        project, clip = self.whole_video()
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")
        self.patch_project(project, {"render_layout": "blurred"})

        response, delay = self.post(project_url(project, "rerender"), {"brand_kit": str(kit.pk)})

        self.assertEqual((response.status_code, response.data.get("code")), (400, "brand_kit_not_rendered"))
        delay.assert_not_called()
        self.assertFalse(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).exists())
        self.assertEqual(self.balances(), (Decimal("100.00"), Decimal("0")))

        applied, delay = self.post(project_url(project, "rerender"))
        self.assertEqual(applied.status_code, 202, applied.content[:300])
        delay.assert_called_once_with(str(clip.pk))

    def test_what_this_style_does_not_read_is_not_outdated(self):
        """Review of #219: options of another layout and the look of subtitles that are off change no video."""
        project, _clip = self.whole_video()  # fill, without subtitles
        self.assertEqual((project.render_layout, project.add_subtitles), ("fill", False))

        response = self.patch_project(project, {
            "pip_corner": "top-left", "trending_text": "Hola", "trending_color": "#00ff80",
            "subtitle_color": "#abcdef", "subtitle_size": "large", "subtitle_position": "top",
            "subtitle_words_per_segment": 5,
        })

        self.assertEqual(response.status_code, 200, response.content[:300])
        self.assertEqual(self.flags(response.data), (False, [False]))
        # Once the style reads them, they count.
        self.assertEqual(self.flags(self.patch_project(project, {"add_subtitles": True}).data), (True, [True]))
        self.assertEqual(self.flags(self.patch_project(project, {"add_subtitles": False}).data), (False, [False]))
        self.assertEqual(self.flags(self.patch_project(project, {"render_layout": "pip"}).data), (True, [True]))

    def test_a_rerender_that_fails_leaves_its_clips_outdated(self):
        """Review of #219: the style of a rerender was saved without keeping the one of the files."""
        project, (clip,) = self.finished(statuses=(DONE,))
        self.assertIsNone(clip.rendered_style)

        response, _delay = self.post(project_url(project, "rerender"), {"render_layout": "blurred"})

        self.assertEqual(response.status_code, 202, response.content[:300])
        clip.refresh_from_db()
        self.assertEqual(clip.rendered_style["render_layout"], "fill")
        # Its render failed for good: the clip is delivered again with its old file.
        VideoClip.objects.filter(pk=clip.pk).update(status=DONE)
        VideoProject.objects.filter(pk=project.pk).update(status=VideoProject.Status.COMPLETED)
        self.assertEqual(self.flags(self.detail(project)), (True, [True]))

    def test_a_second_click_on_a_rerender_with_a_kit_is_the_409_of_any_render(self):
        """Review of #219: it said «no necesita un render ni cuesta tokens» seconds after reserving them."""
        project, _clip = self.whole_video()
        kit = BrandKit.objects.create(workspace=self.workspace, user=self.user, name="Marca")
        body = {"brand_kit": str(kit.pk), "render_layout": "blurred"}
        first, _delay = self.post(project_url(project, "rerender"), body)
        self.assertEqual(first.status_code, 202, first.content[:300])

        # The style is saved now, so the same body changes nothing the render reads.
        second, delay = self.post(project_url(project, "rerender"), body)

        # What _start_paid_render answers to any second click: its clip waits for the first render.
        self.assertEqual((second.status_code, second.data.get("code")), (409, "clip_rendering"))
        delay.assert_not_called()
        self.assertEqual(Transaction.objects.filter(wallet=self.wallet, status=RESERVED).count(), 1)

    def test_the_flags_cost_no_query(self):
        project, _clips = self.finished(statuses=(DONE, DONE, DONE))
        self.patch_project(project, {"render_layout": "blurred"})
        url = reverse("project-detail", args=[project.pk])
        self.client.get(url)
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as queries:
            self.assertTrue(self.client.get(url).data["render_outdated"])
        # The clips are read once, for the response; each clip already has its project.
        for table in ("videos_videoproject", "videos_videoclip"):
            reads = [query["sql"] for query in queries if query["sql"].startswith("SELECT") and f'FROM "{table}"' in query["sql"]]
            self.assertEqual(len(reads), 1, reads)


class RenderRecordsItsStyleTests(ClaimHarness, TestCase):
    def test_the_render_saves_the_style_it_read_with_its_file(self):
        clip = self.make_clip()
        VideoProject.objects.filter(pk=clip.project_id).update(render_layout="blurred", subtitle_color="#abcdef")
        VideoClip.objects.filter(pk=clip.pk).update(rendered_style={"render_layout": "fill"})

        with self.engine():
            result = render_clip_task.apply(args=[str(clip.id)])

        self.assertTrue(result.successful())
        clip.refresh_from_db()
        project = VideoProject.objects.get(pk=clip.project_id)
        self.assertEqual(clip.status, VideoClip.Status.COMPLETED)
        self.assertEqual(clip.rendered_style, project.render_style())
        self.assertEqual((clip.rendered_style["render_layout"], clip.rendered_style["subtitle_color"]), ("blurred", "#ABCDEF"))
        self.assertEqual(
            set(clip.rendered_style), {*VideoProject.RENDER_STYLE_FIELDS, *VideoProject.KIT_STYLE_FIELDS},
        )
        self.assertFalse(clip.style_outdated(project.render_style()))
