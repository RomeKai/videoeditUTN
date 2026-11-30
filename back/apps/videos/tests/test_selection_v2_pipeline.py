"""
Selection v2 in the product (``AI_SELECTION_V2_ENABLED``, off by default):

- the selection stage: clips with their rubric, the project's clip length,
  one usage row per call, the capacity reserved and settled for every call;
- off, the stage is the one of before;
- ``clip_length`` in the creation, in Prompt-to-Edit and in ``pricing``;
- money: the render is priced by the real seconds of the clips, wherever it
  is priced, and never more than the video the creation paid for;
- ``manage.py compare_selection``: both selections side by side, writing
  nothing to the project and charging nothing.
- the rubric's hook (``AI_SELECTION_HOOK_ENABLED``): the clip stored with the
  start it moved to and a rubric that says so, and ``compare_selection --hook``.

The model is always a fake: no test calls a provider.
"""

import tempfile
from decimal import Decimal
from io import StringIO
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from apps.payments.models import SubscriptionPlan, Transaction, Wallet
from apps.users.models import Workspace
from apps.videos.models import AIUsageRecord, VideoClip, VideoProject
from apps.videos.services.ai.contracts import AIExecutionResult, ProjectConfig, ProviderUsage
from apps.videos.services.ai.pipeline_state import PipelineStage
from apps.videos.services.ai.prompt_validator import apply_prompt_to_project
from apps.videos.services.media_validation import MediaInfo
from apps.videos.services.render_pricing import render_cost
from apps.videos.tasks.ingestion import _reserve_auto_render, _stage_select_clips
from apps.videos.tasks.shared import _llm_demand, _selection_v2_demand
from apps.videos.tests.services.selection_v2_fixture import (
    FALLBACK,
    PRIMARY,
    VIDEO,
    WORDS,
    FakeLiteLLM,
    llm_response,
    selection_settings,
    sentence_end,
    sentence_start,
)
from apps.videos.tests.services.test_selection_v2 import candidate, candidates_answer, rubric, rubric_item
from apps.videos.tests.test_ingestion_pipeline import fund_wallet

User = get_user_model()

ON = override_settings(AI_SELECTION_V2_ENABLED=True)
PARSER = "apps.videos.services.ai.prompt_parser.PromptParser"
MODERATE = "apps.core.security.AI_Security_Shield.check_content_safety"
GATE = "apps.videos.tasks.ingestion._capacity_gate"


def two_pass_answers():
    """Pass 1 with four candidates of 22 s and the rubric that prefers the 2nd and the 4th."""
    return (
        candidates_answer(candidate(0), candidate(10), candidate(20), candidate(30)),
        rubric(
            rubric_item(1, (1, 1, 1, 1, 1)), rubric_item(2, (3, 3, 3, 2, 2), topic="precios"),
            rubric_item(3, (0, 1, 1, 0, 1)), rubric_item(4, (3, 2, 2, 2, 2), topic="humor"),
        ),
    )


class SelectionProject:
    """A project where the moderation left it: transcribed, about to select its clips."""

    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username="selv2", email="selv2@test.com", password="pw")
        self.workspace = Workspace.objects.create(name="Selección", owner=self.user)
        self.workspace.members.add(self.user)

    def make_project(self, **metadata):
        return VideoProject.objects.create(
            workspace=self.workspace, uploaded_by=self.user, title="Entrevista",
            status=VideoProject.Status.INGESTING, pipeline_stage=PipelineStage.MODERATED,
            transcript_data=WORDS, metadata={"duration": VIDEO, "full_text": "t", **metadata},
        )

    def select(self, project, *answers, **settings):
        fake = FakeLiteLLM(*answers)
        with patch.dict("sys.modules", {"litellm": fake}), selection_settings(
            AI_CORE_V2_ENABLED=True, AI_CORE_V2_ALLOWLIST=[], **settings,
        ):
            _stage_select_clips(project.pk)
        project.refresh_from_db()
        return fake

    def clips(self, project):
        return list(VideoClip.objects.filter(project=project).order_by("start_time"))


class StageOnTests(SelectionProject, TestCase):
    @ON
    def test_the_clips_are_the_best_by_rubric_and_keep_their_reasons(self):
        project = self.make_project(max_clips=2)

        fake = self.select(project, *two_pass_answers())

        self.assertEqual(len(fake.calls), 2)
        clips = self.clips(project)
        self.assertEqual([c.title for c in clips], ["C10", "C30"])
        # The score of pass 1 stays (one scale for every clip); the rubric is next to it.
        self.assertEqual([c.virality_score for c in clips], [50, 50])
        self.assertEqual([c.selection_rubric["total"] for c in clips], [13, 11])
        rubric_of_first = clips[0].selection_rubric
        self.assertEqual(rubric_of_first["total"], 13)
        self.assertEqual(rubric_of_first["max"], 15)
        self.assertEqual(rubric_of_first["topic"], "precios")
        self.assertEqual(rubric_of_first["criteria"]["hook"], {"score": 3, "reason": "Motivo de hook"})
        self.assertEqual(project.pipeline_stage, PipelineStage.CLIPS_SELECTED)
        self.assertEqual(
            [s["rubric"]["total"] for s in project.ai_rationale_log["raw_ai_output"]], [13, 11],
        )

    @ON
    def test_on_a_rubric_in_the_models_own_metadata_is_not_the_stored_one(self):
        project = self.make_project(max_clips=2)
        forged = {"version": 1, "total": 15, "max": 15, "html": "<script>x</script>"}
        candidates = llm_response({
            "clips": [candidate(0), candidate(10), candidate(20), candidate(30)],
            "metadata": {"rubrics": [forged] * 4},
        })

        self.select(project, candidates, two_pass_answers()[1])

        clips = self.clips(project)
        self.assertEqual([c.selection_rubric["total"] for c in clips], [13, 11])
        self.assertNotIn("<script>", str([c.selection_rubric for c in clips]) + str(project.ai_rationale_log))

    @ON
    def test_each_call_is_a_usage_row_and_the_project_shows_the_total(self):
        project = self.make_project(max_clips=2)

        self.select(project, *two_pass_answers())

        rows = list(AIUsageRecord.objects.filter(project=project).order_by("id"))
        self.assertEqual(
            [(r.stage, r.pipeline_version, r.role, r.success, r.total_tokens) for r in rows],
            [("selection", "v2", "primary", True, 1200), ("selection", "v2", "primary", True, 700)],
        )
        self.assertTrue(all(r.estimated_cost_usd is not None and r.estimated_cost_usd > 0 for r in rows))
        usage = project.metadata["selection_usage"]
        self.assertEqual(usage["total_tokens"], 1900)
        self.assertAlmostEqual(usage["estimated_cost_usd"], float(sum(r.estimated_cost_usd for r in rows)), places=9)

    @ON
    def test_the_clip_length_of_the_project_is_what_the_selection_uses(self):
        project = self.make_project(max_clips=2, clip_length="long")

        fake = self.select(project, *two_pass_answers())

        self.assertIn("Each clip should be 60-90 seconds long", fake.calls[0]["messages"][0]["content"])
        clips = self.clips(project)
        self.assertEqual(len(clips), 2)
        for item in clips:
            self.assertGreaterEqual(item.end_time - item.start_time, 60.0)
            self.assertLessEqual(item.end_time - item.start_time, 90.0)

    @ON
    def test_capacity_is_reserved_for_the_extra_calls_and_settled_with_all_of_them(self):
        project = self.make_project(max_clips=2)
        gate = MagicMock()

        with patch(GATE, return_value=gate):
            self.select(project, *two_pass_answers())

        with selection_settings():
            models = [PRIMARY, FALLBACK]
            self.assertEqual(gate.reserve.call_args.args[0], _selection_v2_demand(models, VIDEO))
            single, double = _llm_demand(models, VIDEO)[PRIMARY], _selection_v2_demand(models, VIDEO)[PRIMARY]
        self.assertEqual(double["requests"], 3)
        self.assertGreater(double["tokens"], 2 * single["tokens"])
        self.assertLess(double["tokens"], 3 * single["tokens"])
        # Both calls were the primary's: their tokens are drawn, the fallback's are given back.
        self.assertEqual(gate.settle.call_args.args[1], {
            PRIMARY: {"tokens": 1900, "requests": 2}, FALLBACK: {"tokens": 0, "requests": 0},
        })

    @ON
    def test_a_failed_selection_records_and_settles_every_call_made(self):
        from apps.videos.services.ai.errors import AIServerError
        from apps.videos.tests.services.selection_v2_fixture import status_error

        project = self.make_project(max_clips=2)
        gate = MagicMock()

        with patch(GATE, return_value=gate), self.assertRaises(AIServerError):
            self.select(project, status_error(503), status_error(503))

        self.assertFalse(VideoClip.objects.filter(project=project).exists())
        self.assertEqual(project.pipeline_stage, PipelineStage.MODERATED)
        self.assertEqual(
            list(AIUsageRecord.objects.filter(project=project).order_by("id").values_list("role", "error_code")),
            [("primary", "AIServerError"), ("fallback", "AIServerError")],
        )
        self.assertEqual(gate.settle.call_count, 1)

    @ON
    @override_settings(AI_CORE_V2_ENABLED=False)
    def test_the_legacy_selector_is_not_touched_by_the_setting(self):
        project = self.make_project(max_clips=2, clip_length="long")
        legacy = [{"start": 0.0, "end": 20.0, "title": "Legacy", "virality_score": 50, "reasoning": "r"}]

        with patch("apps.videos.services.selection_engine.SelectionEngine._select_legacy", return_value=legacy) as select:
            _stage_select_clips(project.pk)

        self.assertNotIn("clip_length", select.call_args.kwargs)
        self.assertIsNone(self.clips(project)[0].selection_rubric)


class StageOffTests(SelectionProject, TestCase):
    """The default: one call, the range of the settings, no rubric, the reservation of before."""

    def test_one_call_and_clips_without_a_rubric(self):
        project = self.make_project(max_clips=2, clip_length="long")

        fake = self.select(project, candidates_answer(candidate(0, score=90), candidate(10, score=80)))

        self.assertEqual(len(fake.calls), 1)
        system = fake.calls[0]["messages"][0]["content"]
        self.assertIn("Select exactly 2 clips", system)
        self.assertIn("Each clip should be 15-60 seconds long", system)
        self.assertNotIn("HOOK", system)
        clips = self.clips(project)
        # 22 s each: the stored "long" (60-90 s) was not read.
        self.assertEqual([round(c.end_time - c.start_time, 1) for c in clips], [22.0, 22.0])
        self.assertEqual([(c.virality_score, c.selection_rubric) for c in clips], [(90, None), (80, None)])
        self.assertEqual(
            project.ai_rationale_log["raw_ai_output"][0],
            {"start": clips[0].start_time, "end": clips[0].end_time, "title": "C0", "virality_score": 90.0,
             "reasoning": "r"},
        )
        self.assertEqual(AIUsageRecord.objects.filter(project=project, stage="selection").count(), 1)
        self.assertEqual(project.metadata["selection_usage"]["total_tokens"], 1200)

    FORGED = {"version": 1, "total": 15, "max": 15, "html": "<script>x</script>", "criteria": {}}

    def test_a_rubric_in_the_models_own_metadata_is_never_stored_nor_served(self):
        # ``metadata`` is a free object of the model's response schema.
        project = self.make_project(max_clips=2)
        answer = llm_response({
            "clips": [candidate(0, score=90), candidate(10, score=80)],
            "metadata": {"rubrics": [self.FORGED, self.FORGED]},
        })

        self.select(project, answer)

        clips = self.clips(project)
        self.assertEqual(len(clips), 2)
        self.assertEqual([c.selection_rubric for c in clips], [None, None])
        self.assertNotIn("<script>", str(project.ai_rationale_log))
        self.assertEqual(set(project.ai_rationale_log["raw_ai_output"][0]), {"start", "end", "title", "virality_score", "reasoning"})
        client = APIClient()
        client.force_authenticate(user=self.user)
        client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
        body = client.get(reverse("project-detail", args=[project.pk]))
        self.assertEqual(body.status_code, 200)
        self.assertEqual([c["selection_rubric"] for c in body.data["clips"]], [None, None])
        self.assertNotIn("<script>", body.content.decode())
        self.assertNotIn('"html"', body.content.decode())

    def test_a_result_that_carries_rubrics_is_not_read_with_the_setting_off(self):
        # Even the dedicated field: the stage reads it only when selection v2 ran.
        from apps.videos.services.ai.contracts import ClipSelectionResult, ViralClip

        project = self.make_project(max_clips=2)
        result = AIExecutionResult(
            data=ClipSelectionResult(
                clips=[ViralClip(start=0, end=20, title="t", virality_score=1, reasoning="r")],
                metadata={"rubrics": [self.FORGED]},
            ),
            usage=ProviderUsage(provider="gemini", model=PRIMARY),
            clip_rubrics=[self.FORGED],
        )
        with patch(
            "apps.videos.services.selection_engine.SelectionEngine.select_viral_clips_detailed", return_value=result,
        ), override_settings(AI_CORE_V2_ENABLED=True):
            _stage_select_clips(project.pk)

        self.assertIsNone(self.clips(project)[0].selection_rubric)

    def test_the_reservation_is_the_one_of_a_single_call(self):
        project = self.make_project(max_clips=2)
        gate = MagicMock()

        with patch(GATE, return_value=gate):
            self.select(project, candidates_answer(candidate(0), candidate(10)))

        with selection_settings():
            self.assertEqual(gate.reserve.call_args.args[0], _llm_demand([PRIMARY, FALLBACK], VIDEO))

    def test_the_engine_is_called_with_the_arguments_of_before(self):
        project = self.make_project(max_clips=2, clip_length="long")
        from apps.videos.services.ai.contracts import ClipSelectionResult, ViralClip

        result = AIExecutionResult(
            data=ClipSelectionResult(clips=[ViralClip(start=0, end=20, title="t", virality_score=1, reasoning="r")]),
            usage=ProviderUsage(provider="gemini", model=PRIMARY),
        )
        with patch(
            "apps.videos.services.selection_engine.SelectionEngine.select_viral_clips_detailed", return_value=result,
        ) as select, override_settings(AI_CORE_V2_ENABLED=True):
            _stage_select_clips(project.pk)

        self.assertEqual(set(select.call_args.kwargs), {
            "transcription_data", "project_title", "duration", "intelligence_level", "editing_style",
            "max_clips", "selection_criteria",
        })


class CreationTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="largo", email="largo@test.com", password="pw")
        self.wallet = Wallet.objects.get(workspace=self.user.owned_workspaces.get())
        Wallet.objects.filter(pk=self.wallet.pk).update(available_balance=Decimal("10000.00"))
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def upload(self, url=None, **extra):
        probed = MediaInfo(duration_s=600.0, width=1920, height=1080, mime="video/mp4")
        with tempfile.TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media), \
                patch("apps.videos.services.media_validation.validate_upload", return_value=probed), \
                patch("apps.videos.views.process_initial_ingestion.delay"):
            return self.client.post(url or reverse("project-list"), {
                "title": "Duración", **extra,
                "source_file": SimpleUploadedFile("v.mp4", b"0" * 10, content_type="video/mp4"),
            }, format="multipart")

    def created(self, response):
        self.assertEqual(response.status_code, 201, response.content[:300])
        return VideoProject.objects.get(pk=response.data["id"])

    def test_pricing_says_whether_the_choice_is_offered(self):
        self.assertIs(APIClient().get(reverse("pricing")).json()["clip_length_enabled"], False)
        with ON:
            self.assertIs(APIClient().get(reverse("pricing")).json()["clip_length_enabled"], True)

    @ON
    def test_on_the_choice_is_stored_with_the_project(self):
        for choice in ("auto", "short", "medium", "long"):
            with self.subTest(choice=choice):
                project = self.created(self.upload(clip_length=choice))
                self.assertEqual(project.metadata["clip_length"], choice)
        self.assertNotIn("clip_length", self.created(self.upload()).metadata)
        self.assertNotIn("clip_length", self.created(self.upload(clip_length="")).metadata)

    @ON
    def test_on_a_value_that_is_not_a_choice_is_a_400_on_the_field(self):
        response = self.upload(clip_length="enorme")
        self.assertEqual(response.status_code, 400)
        self.assertIn("clip_length", response.data)
        self.assertFalse(VideoProject.objects.exists())
        self.assertFalse(Transaction.objects.exists())

    def test_off_the_field_is_ignored_like_any_unknown_one(self):
        for value in ("long", "enorme"):
            with self.subTest(value=value):
                project = self.created(self.upload(clip_length=value))
                self.assertNotIn("clip_length", project.metadata)

    def test_off_it_is_not_an_explicit_field_of_prompt_to_edit(self):
        project = self.created(self.upload(url="/api/v1/projects/from-prompt/", prompt="tres clips", clip_length="long"))
        self.assertNotIn("clip_length", project.metadata["pte_explicit"])
        self.assertNotIn("clip_length", project.metadata)

    @ON
    def test_on_it_is_an_explicit_field_of_prompt_to_edit(self):
        project = self.created(self.upload(url="/api/v1/projects/from-prompt/", prompt="tres clips", clip_length="long"))
        self.assertIn("clip_length", project.metadata["pte_explicit"])
        self.assertEqual(project.metadata["clip_length"], "long")

    @ON
    def test_the_creation_costs_the_same_whatever_the_clip_length(self):
        # The creation is priced by the seconds of the video (600 s): the clip
        # length changes what the render costs later, never this reservation.
        amounts = set()
        for choice in ("auto", "short", "long"):
            response = self.upload(clip_length=choice)
            self.assertEqual(response.status_code, 201, response.content[:300])
            amounts.add(Decimal(str(response.data["cost_details"]["tokens_reserved"])))
        self.assertEqual(amounts, {Decimal("300")})

    @ON
    def test_the_choice_cannot_be_changed_after_the_creation(self):
        project = self.created(self.upload(clip_length="short"))
        response = self.client.patch(
            reverse("project-detail", args=[project.pk]), {"clip_length": "long"}, format="json",
        )
        self.assertEqual(response.status_code, 200, response.content[:300])
        project.refresh_from_db()
        self.assertEqual(project.metadata["clip_length"], "short")


def parsed(**settings):
    usage = ProviderUsage(provider="gemini", model=PRIMARY, total_tokens=120, estimated_cost_usd=0.0001)
    return AIExecutionResult[ProjectConfig](data=ProjectConfig(**settings), usage=usage, attempts=[usage])


class PromptToEditTests(TestCase):
    REHEARSAL_9 = (
        "Quiero clips de 30 segundos, formato cuadrado, subtítulos grandes en amarillo, "
        "con música de fondo y el logo de mi marca arriba a la derecha"
    )

    def setUp(self):
        moderate = patch(MODERATE, return_value=True)
        moderate.start()
        self.addCleanup(moderate.stop)
        user = User.objects.create_user(username="ptev2", email="ptev2@test.com", password="pw")
        self.workspace = Workspace.objects.create(name="PTE v2", owner=user)
        self.project = VideoProject.objects.create(workspace=self.workspace, uploaded_by=user, title="P")

    def apply(self, prompt, explicit=(), **settings):
        self.project.metadata = {"pte_prompt": prompt, "pte_explicit": list(explicit)}
        self.project.save(update_fields=["metadata"])
        with patch(PARSER) as parser_cls:
            parser_cls.return_value.parse.return_value = parsed(**settings)
            outcome = apply_prompt_to_project(self.project.pk)
        self.project.refresh_from_db()
        return outcome

    def parse(self, prompt, answer):
        """The real parser against a fake model: ``(config, what the model was sent)``."""
        from apps.videos.services.ai.prompt_parser import PromptParser

        fake = FakeLiteLLM(llm_response(answer))
        with patch.dict("sys.modules", {"litellm": fake}), selection_settings():
            result = PromptParser().parse(prompt, 120.0)
        return result.data, fake.calls[0]

    def test_off_a_clip_length_is_still_listed_as_not_applied(self):
        outcome = self.apply(self.REHEARSAL_9, aspect_ratio="1:1")
        self.assertIn({"field": "clip_duration", "reason": "unsupported"}, outcome["ignored"])
        self.assertNotIn("clip_length", self.project.metadata)

    def test_off_the_model_is_not_asked_for_it_and_its_answer_is_not_read(self):
        config, call = self.parse("clips de 30 segundos", {"clip_length": "short", "max_clips": 2})
        self.assertEqual(config.requested(), {"max_clips": 2})
        self.assertNotIn("clip_length", call["response_format"]["response_schema"]["properties"])
        self.assertNotIn("clip_length", call["messages"][0]["content"])

    @ON
    def test_on_the_model_is_asked_for_it(self):
        config, call = self.parse("clips de un minuto", {"clip_length": "medium"})
        self.assertEqual(config.requested(), {"clip_length": "medium"})
        self.assertEqual(
            call["response_format"]["response_schema"]["properties"]["clip_length"]["anyOf"][0]["enum"],
            ["auto", "short", "medium", "long"],
        )
        self.assertIn("'clip_length' is how long each clip should be", call["messages"][0]["content"])

    @ON
    def test_on_plain_words_fill_what_the_model_left_out(self):
        config, _ = self.parse(self.REHEARSAL_9, {"aspect_ratio": "1:1"})
        self.assertEqual(config.clip_length, "short")
        # What the model did read is never replaced.
        config, _ = self.parse("clips de 30 segundos", {"clip_length": "medium"})
        self.assertEqual(config.clip_length, "medium")

    @ON
    def test_on_the_length_is_applied_and_no_longer_listed_as_unsupported(self):
        outcome = self.apply(self.REHEARSAL_9, aspect_ratio="1:1", clip_length="short")

        self.assertEqual(outcome["applied"], {"aspect_ratio": "1:1", "clip_length": "short"})
        self.assertEqual(self.project.metadata["clip_length"], "short")
        # Music and the logo are still what the product cannot do.
        self.assertEqual(outcome["ignored"], [
            {"field": "background_music", "reason": "unsupported"},
            {"field": "brand_logo", "reason": "unsupported"},
        ])

    @ON
    def test_on_a_length_nobody_could_read_stays_listed(self):
        # The model set nothing and the words deny: it is not guessed.
        outcome = self.apply("no quiero clips de 30 segundos", aspect_ratio="1:1")
        self.assertIn({"field": "clip_duration", "reason": "unsupported"}, outcome["ignored"])
        self.assertNotIn("clip_length", self.project.metadata)

    @ON
    def test_on_the_choice_sent_with_the_request_wins_over_the_prompt(self):
        self.project.metadata = {"clip_length": "long"}
        outcome = self.apply("clips de 30 segundos", explicit=["clip_length"], clip_length="short")
        self.assertEqual(outcome["ignored"], [{"field": "clip_length", "reason": "explicit"}])
        self.assertNotIn("clip_length", outcome["applied"])


class MoneyTests(SelectionProject, TestCase):
    """The render is priced by the seconds the clips really have, wherever it is priced."""

    def setUp(self):
        super().setUp()
        self.wallet = fund_wallet(self.workspace, "1000.00")

    def selected(self, clip_length):
        project = self.make_project(max_clips=2, clip_length=clip_length)
        self.select(project, *two_pass_answers(), AI_SELECTION_V2_ENABLED=True)
        clips = self.clips(project)
        return project, clips, sum(c.end_time - c.start_time for c in clips)

    def test_render_without_review_reserves_the_real_seconds(self):
        totals = {}
        for choice in ("short", "long"):
            with self.subTest(choice=choice):
                project, clips, seconds = self.selected(choice)

                self.assertTrue(_reserve_auto_render(project.pk))

                project.refresh_from_db()
                txn = Transaction.objects.get(pk=project.metadata["auto_render_reservation_id"])
                self.assertEqual(project.metadata["auto_render_seconds"], round(seconds, 3))
                self.assertEqual(txn.amount, render_cost(project, seconds))
                totals[choice] = (seconds, txn.amount)
        # Longer clips are more seconds and more tokens, never the same price.
        self.assertLessEqual(totals["short"][0], 2 * 30)
        self.assertGreaterEqual(totals["long"][0], 2 * 60)
        self.assertGreater(totals["long"][1], totals["short"][1])

    def test_the_review_charges_the_seconds_it_approves(self):
        project, clips, seconds = self.selected("long")
        VideoProject.objects.filter(pk=project.pk).update(
            status=VideoProject.Status.AWAITING_APPROVAL, original_r2_key="videos/1/original/source.mp4",
        )
        client = APIClient()
        client.force_authenticate(user=self.user)
        client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
        segments = [{"start": c.start_time, "end": c.end_time, "clip_id": str(c.pk)} for c in clips]

        with patch("apps.videos.tasks.render_clip_task.delay"), self.captureOnCommitCallbacks(execute=True):
            response = client.post(
                reverse("project-approve-paper-edit", args=[project.pk]), {"approved_segments": segments},
                format="json",
            )

        self.assertEqual(response.status_code, 200, response.content[:300])
        project.refresh_from_db()
        txn = Transaction.objects.get(pk=project.metadata["render_reservation_id"])
        self.assertEqual(txn.amount, render_cost(project, seconds))
        self.assertEqual(project.metadata["render_seconds"], round(seconds, 3))
        # What the web estimates with: the clips' own times, in the project's response.
        detail = client.get(reverse("project-detail", args=[project.pk])).data
        self.assertEqual(
            round(sum(c["end_time"] - c["start_time"] for c in detail["clips"]), 3), round(seconds, 3),
        )

    def test_the_clips_never_add_up_to_more_than_the_video(self):
        # Non-overlapping clips inside the video: their render can never cost
        # more seconds than the video itself, which the plan already allowed.
        for choice in ("short", "medium", "long"):
            with self.subTest(choice=choice):
                _project, clips, seconds = self.selected(choice)
                self.assertLessEqual(seconds, VIDEO)
                ordered = sorted(clips, key=lambda c: c.start_time)
                for one, other in zip(ordered, ordered[1:]):
                    self.assertLessEqual(one.end_time, other.start_time)

    def test_a_plan_whose_videos_are_shorter_than_the_clips_waits_for_the_review(self):
        plan = SubscriptionPlan.objects.create(name="Cortito", max_resolution="720p", max_video_duration_seconds=100)
        Workspace.objects.filter(pk=self.workspace.pk).update(subscription_plan=plan)
        project, _clips, seconds = self.selected("long")
        self.assertGreater(seconds, 100)

        self.assertFalse(_reserve_auto_render(project.pk))

        project.refresh_from_db()
        self.assertEqual(project.metadata["auto_render_skipped"], "plan_limit")
        self.assertFalse(Transaction.objects.filter(project=project).exists())


class CompareCommandTests(SelectionProject, TestCase):
    def run_command(self, *args, answers):
        fake = FakeLiteLLM(*answers)
        out = StringIO()
        with patch.dict("sys.modules", {"litellm": fake}), selection_settings():
            call_command("compare_selection", *args, stdout=out, stderr=out)
        return fake, out.getvalue()

    def answers(self):
        return (candidates_answer(candidate(0, score=90), candidate(10, score=80)), *two_pass_answers())

    def snapshot(self, project):
        project.refresh_from_db()
        return (
            project.metadata, project.pipeline_stage, project.status, project.ai_rationale_log,
            project.pipeline_stage_status, project.pipeline_attempts,
            list(VideoClip.objects.filter(project=project).values_list("pk", "start_time", "end_time", "title")),
        )

    def test_both_selections_side_by_side_with_the_setting_off(self):
        project = self.make_project(max_clips=2)

        fake, output = self.run_command(str(project.pk), answers=self.answers())

        # The old selection (1 call) and the new one (2 calls), both for real.
        self.assertEqual(len(fake.calls), 3)
        self.assertNotIn("HOOK", fake.calls[0]["messages"][0]["content"])
        self.assertIn("OPEN ON A HOOK", fake.calls[1]["messages"][0]["content"])
        self.assertIn("ANTES", output)
        self.assertIn("SELECCIÓN V2", output)
        row = next(line for line in output.splitlines() if "C0" in line and "C10" in line)
        # Start, end, duration, score, title and first words of each side.
        self.assertIn("00:00.0 00:22.0  22.0  90 C0", row)
        self.assertIn("palabra0x0 palabra0x1", row)
        self.assertIn("00:57.0 01:19.0  22.0  50 C10", row)
        self.assertIn("palabra10x0 palabra10x1", row)
        self.assertIn("Antes: 2 clip(s), 44.0 s en total, 22.00 tokens de render; 1 llamada(s)", output)
        self.assertIn("V2:    2 clip(s), 44.0 s en total, 22.00 tokens de render; 2 llamada(s)", output)
        self.assertIn("13/15 (gancho 3 · contexto 3 · cierre 3 · emoción 2 · compartible 2)", output)
        self.assertIn("gancho: Motivo de hook", output)

    def test_it_writes_nothing_to_the_project_and_charges_nothing(self):
        project = self.make_project(max_clips=2)
        VideoClip.objects.create(project=project, title="Ya estaba", start_time=1.0, end_time=21.0)
        wallet = fund_wallet(self.workspace, "50.00")
        before = self.snapshot(project)

        self.run_command(str(project.pk), answers=self.answers())

        self.assertEqual(self.snapshot(project), before)
        self.assertFalse(Transaction.objects.exists())
        wallet.refresh_from_db()
        self.assertEqual((wallet.available_balance, wallet.reserved_balance), (Decimal("50.00"), Decimal("0")))

    def test_the_calls_are_recorded_as_an_internal_comparison(self):
        project = self.make_project(max_clips=2)

        self.run_command(str(project.pk), answers=self.answers())

        rows = AIUsageRecord.objects.filter(project=project)
        self.assertEqual(set(rows.values_list("stage", flat=True)), {"selection_eval"})
        self.assertEqual(rows.count(), 3)
        self.assertEqual(sum(rows.values_list("total_tokens", flat=True)), 1200 + 1200 + 700)
        # Never counted as what the project's own selection spent.
        self.assertFalse(rows.filter(stage=AIUsageRecord.Stage.SELECTION).exists())

    def test_the_stored_clips_can_stand_for_the_old_selection(self):
        project = self.make_project(max_clips=2)
        VideoClip.objects.create(project=project, title="Ya estaba", start_time=1.0, end_time=21.0, virality_score=77)

        fake, output = self.run_command(str(project.pk), "--stored-as-old", "--stacked", answers=two_pass_answers())

        self.assertEqual(len(fake.calls), 2)
        self.assertIn("-- ANTES --", output)
        self.assertIn("00:01.0 00:21.0  20.0  77 Ya estaba", output)
        self.assertIn("clips guardados del proyecto (sin llamar al modelo)", output)

    def test_the_clip_length_can_be_tried_from_the_command(self):
        project = self.make_project(max_clips=2)

        fake, output = self.run_command(str(project.pk), "--clip-length", "long", answers=self.answers())

        self.assertIn("15-60 seconds", fake.calls[0]["messages"][0]["content"])
        self.assertIn("60-90 seconds", fake.calls[1]["messages"][0]["content"])
        self.assertIn("duración v2: long (60-90 s)", output)

    def test_a_failure_is_a_line_not_a_crash_and_is_recorded(self):
        from apps.videos.tests.services.selection_v2_fixture import status_error

        project = self.make_project(max_clips=2)

        _fake, output = self.run_command(
            str(project.pk), answers=(status_error(503), status_error(503), *two_pass_answers()),
        )

        self.assertIn("Antes: 0 clip(s)", output)
        self.assertIn("falló (AIServerError)", output)
        self.assertNotIn("provider error", output)
        self.assertIn("V2:    2 clip(s)", output)
        self.assertEqual(AIUsageRecord.objects.filter(project=project, success=False).count(), 2)

    def test_without_the_models_key_it_stops_before_anything(self):
        project = self.make_project(max_clips=2)
        fake = FakeLiteLLM()
        out = StringIO()

        with patch.dict("sys.modules", {"litellm": fake}), selection_settings(GEMINI_API_KEY=""), \
                self.assertRaises(CommandError) as caught:
            call_command("compare_selection", str(project.pk), stdout=out, stderr=out)

        self.assertIn("No hay key configurada para el modelo de selección (gemini/gemini-3.8-flash", str(caught.exception))
        self.assertEqual(fake.calls, [])
        self.assertFalse(AIUsageRecord.objects.exists())
        self.assertEqual(out.getvalue(), "")

    def test_a_project_without_a_transcript_or_that_does_not_exist_is_said(self):
        empty = self.make_project()
        VideoProject.objects.filter(pk=empty.pk).update(transcript_data=[])
        good = self.make_project(max_clips=2)

        fake, output = self.run_command(
            str(empty.pk), "no-es-un-id", str(good.pk), answers=self.answers(),
        )

        self.assertIn(f"{empty.pk}: no tiene transcript guardado", output)
        self.assertIn("no-es-un-id: no existe un proyecto con ese id.", output)
        self.assertEqual(len(fake.calls), 3)
        with self.assertRaises(CommandError):
            self.run_command("no-es-un-id", answers=())


def hook_answers():
    """Two candidates; the first one opens flat (hook 1) and the model quotes the sentence before it."""
    quote = " ".join(word["text"] for word in WORDS[50:56])
    return (
        candidates_answer(candidate(6, score=90), candidate(20, score=80)),
        rubric(
            rubric_item(
                1, (1, 3, 3, 2, 2),
                opening={"quote": quote, "score": 3, "reason": "Abre con la pregunta que dispara todo"},
            ),
            rubric_item(2, (2, 2, 2, 2, 2)),
        ),
    )


class HookStageTests(SelectionProject, TestCase):
    @ON
    def test_the_clip_is_stored_where_it_starts_now_with_a_rubric_that_says_so(self):
        project = self.make_project(max_clips=2)

        fake = self.select(project, *hook_answers(), AI_SELECTION_HOOK_ENABLED=True)

        self.assertEqual(len(fake.calls), 2)
        moved, kept = self.clips(project)
        self.assertEqual((moved.title, moved.start_time, moved.end_time), ("C6", sentence_start(5), sentence_end(9)))
        self.assertEqual(moved.selection_rubric["criteria"]["hook"], {
            "score": 3, "reason": "Abre con la pregunta que dispara todo",
        })
        self.assertEqual(moved.selection_rubric["total"], 13)
        self.assertEqual(moved.selection_rubric["hook_moved_from"], sentence_start(6))
        self.assertEqual(moved.selection_rubric["hook_before"], {"score": 1, "reason": "Motivo de hook"})
        self.assertEqual((kept.start_time, kept.selection_rubric["total"]), (sentence_start(20), 10))
        self.assertNotIn("hook_moved_from", kept.selection_rubric)
        # The quote is not stored anywhere, and the score of pass 1 stays.
        project.refresh_from_db()
        self.assertNotIn("palabra5x0", str(moved.selection_rubric) + str(project.ai_rationale_log))
        self.assertEqual(moved.virality_score, 90)
        # One usage row per call: the hook adds none.
        self.assertEqual(AIUsageRecord.objects.filter(project=project, stage="selection").count(), 2)
        # And the API serves the rubric as it was stored.
        client = APIClient()
        client.force_authenticate(user=self.user)
        client.credentials(HTTP_X_WORKSPACE_ID=str(self.workspace.pk))
        body = client.get(reverse("project-detail", args=[project.pk])).data
        served = sorted(body["clips"], key=lambda item: item["start_time"])[0]
        self.assertEqual(served["start_time"], sentence_start(5))
        self.assertEqual(served["selection_rubric"]["hook_moved_from"], sentence_start(6))

    @ON
    def test_with_the_hook_off_the_same_answer_moves_nothing(self):
        project = self.make_project(max_clips=2)

        self.select(project, *hook_answers())

        moved, _kept = self.clips(project)
        self.assertEqual(moved.start_time, sentence_start(6))
        self.assertEqual(moved.selection_rubric["criteria"]["hook"]["score"], 1)
        self.assertNotIn("hook_moved_from", moved.selection_rubric)

    @ON
    def test_the_capacity_reserved_is_the_one_of_selection_v2(self):
        demands = []
        for hook in (False, True):
            project = self.make_project(max_clips=2)
            gate = MagicMock()
            with patch(GATE, return_value=gate):
                self.select(project, *hook_answers(), AI_SELECTION_HOOK_ENABLED=hook)
            demands.append(gate.reserve.call_args.args[0])
        self.assertEqual(demands[0], demands[1])

    def test_without_selection_v2_the_setting_does_nothing(self):
        project = self.make_project(max_clips=2)

        fake = self.select(
            project, candidates_answer(candidate(6, score=90), candidate(20, score=80)),
            AI_SELECTION_HOOK_ENABLED=True,
        )

        self.assertEqual(len(fake.calls), 1)
        self.assertEqual([(c.start_time, c.selection_rubric) for c in self.clips(project)], [
            (sentence_start(6), None), (sentence_start(20), None),
        ])


class CompareHookTests(SelectionProject, TestCase):
    def run_command(self, *args, **settings):
        fake = FakeLiteLLM(*hook_answers())
        out = StringIO()
        with patch.dict("sys.modules", {"litellm": fake}), selection_settings(**settings):
            call_command("compare_selection", *args, "--stored-as-old", "--stacked", stdout=out, stderr=out)
        return fake, out.getvalue()

    def test_the_option_runs_the_hook_with_the_setting_off_and_says_what_moved(self):
        project = self.make_project(max_clips=2)

        fake, output = self.run_command(str(project.pk), "--hook")

        self.assertEqual(len(fake.calls), 2)
        self.assertIn("BEFORE 1:", fake.calls[1]["messages"][1]["content"])
        self.assertIn("00:28.5 00:56.2  27.7  90 C6", output)
        self.assertIn(
            "Gancho de la rúbrica (candidatos): 1 inicio(s) movido(s) · 0 ya abría(n) ahí · 0 sin un gancho mejor · "
            "1 sin frase · 0 frase no encontrada · 0 frase ambigua · 0 frase fuera de la ventana · "
            "0 sin borde de oración · 0 dejaba menos de la mitad del clip · 0 fuera de la duración · "
            "0 pisaba otro clip", output,
        )
        self.assertIn("1. C6: inicio movido de 00:34.2 a 00:28.5 (gancho 1 → 3)", output)
        self.assertIn("antes: Motivo de hook", output)
        self.assertIn("ahora: Abre con la pregunta que dispara todo", output)
        self.assertIn("2. C20: inicio sin mover (01:54.0)", output)
        # The rubric shown is the one of the clip as it is now.
        self.assertIn("13/15 (gancho 3 · contexto 3 · cierre 3 · emoción 2 · compartible 2)", output)

    def test_without_the_option_the_setting_decides(self):
        project = self.make_project(max_clips=2)

        fake, output = self.run_command(str(project.pk))

        self.assertNotIn("BEFORE", fake.calls[1]["messages"][1]["content"])
        self.assertNotIn("opening", str(fake.calls[1]["response_format"]))
        self.assertIn("00:34.2 00:56.2  22.0  90 C6", output)
        self.assertNotIn("Gancho de la rúbrica", output)
        self.assertNotIn("inicio", output.replace("inicio  fin", ""))

        _fake, output = self.run_command(str(project.pk), AI_SELECTION_HOOK_ENABLED=True)
        self.assertIn("1. C6: inicio movido de 00:34.2 a 00:28.5 (gancho 1 → 3)", output)

    def test_it_still_writes_nothing_to_the_project(self):
        project = self.make_project(max_clips=2)
        VideoClip.objects.create(project=project, title="Ya estaba", start_time=1.0, end_time=21.0)
        before = (project.metadata, list(VideoClip.objects.filter(project=project).values()))

        self.run_command(str(project.pk), "--hook")

        project.refresh_from_db()
        self.assertEqual((project.metadata, list(VideoClip.objects.filter(project=project).values())), before)
        self.assertEqual(
            set(AIUsageRecord.objects.filter(project=project).values_list("stage", flat=True)), {"selection_eval"},
        )
