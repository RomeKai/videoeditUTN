"""
Compares the clip selection of before with selection v2 on projects that
already exist, side by side.

    python manage.py compare_selection <project_id> [<project_id> ...]
        [--clip-length auto|short|medium|long] [--max-clips N]
        [--stored-as-old] [--stacked] [--words N] [--hook]

For each project it reads the stored transcript (``transcript_data``) and the
project's own settings (duration, editing style, ``max_clips``, selection
criterion, ``clip_length``), runs both selections with the real keys of the
machine and prints, for each clip: start, end, duration, score, title and its
first words. For selection v2 it also prints the rubric.

- It does not need ``AI_SELECTION_V2_ENABLED``: the new selection is run on
  purpose, whatever the setting says.
- It WRITES NOTHING to the project (no clip, no metadata, no stage) and
  CHARGES NOTHING (no wallet movement, no reservation).
- The calls are real and cost what the provider charges. They go through the
  capacity buckets when those are on, and each one leaves an
  ``AIUsageRecord`` with stage ``selection_eval``: an internal comparison,
  never counted as what the project's pipeline spent.
- ``--stored-as-old`` shows the clips the project already has as "before"
  instead of calling the old selection again (half the calls).
- ``--hook`` runs selection v2 with the rubric's hook on, whatever
  ``AI_SELECTION_HOOK_ENABLED`` says (without the option, the setting
  decides), and says for each clip whether its start moved, from where to
  where and why.

The output goes to the terminal of whoever runs it and has titles and words
of the video. Nothing of that is logged.
"""

import time
from typing import Any, Dict, List, Optional

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.videos.models import AIUsageRecord, VideoClip, VideoProject
from apps.videos.services.ai.clip_length import CLIP_LENGTH_VALUES, METADATA_KEY, rules_for
from apps.videos.services.ai.contracts import ViralClip
from apps.videos.services.ai.selection_v2 import RUBRIC_CRITERIA, clip_text
from apps.videos.services.ai.usage_recorder import record_usages, usages_for_failure, usages_for_success

CRITERIA_LABELS = {
    "hook": "gancho", "context": "contexto", "payoff": "cierre", "emotion": "emoción",
    "shareability": "compartible",
}
TITLE_WIDTH = 24
WORDS_WIDTH = 30


def _clock(seconds: float) -> str:
    minutes, rest = divmod(max(0.0, float(seconds)), 60)
    return f"{int(minutes):02d}:{rest:04.1f}"


def _cut(text: str, width: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


class Command(BaseCommand):
    help = (
        "Corre la selección de antes y la selección v2 sobre el transcript guardado de proyectos que "
        "ya existen y las muestra lado a lado. No escribe nada en los proyectos ni cobra nada; las "
        "llamadas al modelo son reales y quedan como uso interno (stage selection_eval)."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("project_ids", nargs="+", help="Ids de proyectos con transcript guardado.")
        parser.add_argument(
            "--clip-length", choices=CLIP_LENGTH_VALUES, default=None,
            help="Duración de los clips para la selección v2. Por defecto, la del proyecto (o auto).",
        )
        parser.add_argument("--max-clips", type=int, default=None, help="Cantidad de clips. Por defecto, la del proyecto.")
        parser.add_argument(
            "--stored-as-old", action="store_true",
            help="Usa los clips que el proyecto ya tiene como «antes», sin volver a llamar a la selección de antes.",
        )
        parser.add_argument("--stacked", action="store_true", help="Una tabla debajo de la otra (terminales angostas).")
        parser.add_argument("--words", type=int, default=8, help="Cuántas palabras del inicio de cada clip mostrar.")
        parser.add_argument(
            "--hook", action="store_true",
            help=(
                "Corre la selección v2 con el gancho de la rúbrica prendido, aunque AI_SELECTION_HOOK_ENABLED "
                "esté apagado, y muestra qué inicios se movieron."
            ),
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if options["max_clips"] is not None and options["max_clips"] < 1:
            raise CommandError("--max-clips tiene que ser 1 o más.")
        from django.conf import settings

        from apps.videos.services.ai.llm_credentials import provider_for_model, resolve_api_key

        model = getattr(settings, "AI_DEFAULT_LLM_MODEL", "") or ""
        if not model or not resolve_api_key(model):
            # Before anything runs: no call, no usage row.
            raise CommandError(
                f"No hay key configurada para el modelo de selección ({model or 'AI_DEFAULT_LLM_MODEL vacío'}, "
                f"proveedor {provider_for_model(model) if model else '-'}). No se llamó al modelo ni se registró nada."
            )
        failed = 0
        for project_id in options["project_ids"]:
            try:
                self._compare(project_id, options)
            except CommandError as exc:
                failed += 1
                self.stderr.write(f"{project_id}: {exc}")
        if failed == len(options["project_ids"]):
            raise CommandError("No se pudo comparar ningún proyecto.")

    # -- one project ---------------------------------------------------------

    def _compare(self, project_id: str, options: Dict[str, Any]) -> None:
        from django.core.exceptions import ValidationError

        from apps.videos.services.selection_engine import SelectionEngine

        try:
            project = VideoProject.objects.filter(pk=project_id).first()
        except (ValueError, ValidationError):
            project = None
        if project is None:
            raise CommandError("no existe un proyecto con ese id.")
        segments = project.transcript_data or []
        if not isinstance(segments, list) or not segments:
            raise CommandError("no tiene transcript guardado (transcript_data).")
        metadata = project.metadata if isinstance(project.metadata, dict) else {}
        data = {"full_text": metadata.get("full_text") or "", "segments": segments, "duration": metadata.get("duration")}
        try:
            duration = SelectionEngine._resolve_duration(metadata.get("duration"), data)
        except ValueError:
            raise CommandError("no se conoce la duración del video.")
        max_clips = options["max_clips"] if options["max_clips"] is not None else metadata.get("max_clips")
        target = SelectionEngine._target_clip_count(duration, max_clips)
        clip_length = options["clip_length"] or metadata.get(METADATA_KEY) or "auto"
        rules = rules_for(clip_length, force=True)
        call = dict(
            transcript=str(data["full_text"]), video_duration=duration, target_count=target,
            editing_style=project.editing_style, segments=segments,
            selection_criteria=metadata.get("selection_criteria"),
            # El idioma detectado al transcribir (None en proyectos viejos).
            language=metadata.get("transcript_language"),
        )

        self.stdout.write("")
        self.stdout.write(
            f"== Proyecto {project.pk} · video de {_clock(duration)} · {target} clip(s) pedidos · "
            f"duración v2: {clip_length} ({rules.min_seconds:g}-{rules.max_seconds:g} s) =="
        )
        if options["stored_as_old"]:
            old = self._stored(project)
            old_note = "clips guardados del proyecto (sin llamar al modelo)"
        else:
            old, old_note = self._run(project, "antes", two_pass=False, call=call, duration=duration)
        # ``--hook`` forces the rubric's hook on; without it the setting decides.
        hook = True if options.get("hook") else None
        new, new_note = self._run(
            project, "v2", two_pass=True, call={**call, "rules": rules}, duration=duration, hook=hook,
        )

        words = max(1, int(options["words"]))
        old_rows = [self._row(clip, segments, words) for clip in old["clips"]]
        new_rows = [self._row(clip, segments, words) for clip in new["clips"]]
        if options["stacked"]:
            self._table("ANTES", old_rows)
            self._table("SELECCIÓN V2", new_rows)
        else:
            self._side_by_side(old_rows, new_rows)
        self.stdout.write(f"Antes: {self._summary(project, old, old_note)}")
        self.stdout.write(f"V2:    {self._summary(project, new, new_note)}")
        self._rubrics(new)
        self._hooks(new)

    def _stored(self, project) -> Dict[str, Any]:
        clips = [
            ViralClip(
                start=clip.start_time, end=clip.end_time, title=clip.title or "-",
                virality_score=max(0, min(100, clip.virality_score or 0)), reasoning=clip.ai_reasoning or "-",
            )
            for clip in VideoClip.objects.filter(project_id=project.pk).order_by("start_time")
            if clip.end_time > clip.start_time
        ]
        return {"clips": clips, "rubrics": [], "attempts": [], "hook": None}

    def _run(
        self, project, label: str, *, two_pass: bool, call: Dict[str, Any], duration: float,
        hook: Optional[bool] = None,
    ):
        """One selection: ``({clips, rubrics, attempts}, note)``. A failure is a note, not a crash."""
        from apps.videos.services.ai.capacity import CapacityUnavailable
        from apps.videos.services.ai.litellm_selection import LiteLLMSelectionProvider
        from apps.videos.services.ai.selection_v2 import TwoPassSelectionProvider
        from apps.videos.tasks.shared import (
            _capacity_gate,
            _llm_demand,
            _llm_identity,
            _llm_usage_by_model,
            _selection_failure_usage,
            _selection_models,
            _selection_v2_demand,
        )
        from django.conf import settings

        empty = {"clips": [], "rubrics": [], "attempts": [], "hook": None}
        gate, reservation, models = _capacity_gate(), None, _selection_models(True)
        if gate is not None:
            demand = _selection_v2_demand(models, duration) if two_pass else _llm_demand(models, duration)
            try:
                reservation = gate.reserve(demand, stage="selection_eval")
            except CapacityUnavailable as exc:
                return empty, f"sin capacidad ahora: probá en {exc.wait_seconds:.0f} s (no se llamó al modelo)"
        provider = TwoPassSelectionProvider(hook=hook) if two_pass else LiteLLMSelectionProvider()
        started = time.monotonic()
        try:
            result = provider.select_clips(**call)
        except Exception as exc:
            if gate is not None:
                gate.settle(reservation, _selection_failure_usage(models, exc))
            provider_name, model = _llm_identity(getattr(settings, "AI_DEFAULT_LLM_MODEL", "unknown"))
            attempts = usages_for_failure(exc, provider_name, model, time.monotonic() - started)
            self._record(project, attempts)
            # The class only: a provider message can carry text of the video.
            return {**empty, "attempts": attempts}, f"falló ({type(exc).__name__})"
        attempts = usages_for_success(result)
        if gate is not None:
            gate.settle(reservation, _llm_usage_by_model(models, attempts))
        self._record(project, attempts)
        rubrics = list(result.clip_rubrics or []) if two_pass else []
        # The counts of the rubric's hook: there only when the hook ran.
        hook_stats = (result.selection_stats or {}).get("hook") if two_pass else None
        return {
            "clips": list(result.data.clips), "rubrics": rubrics, "attempts": attempts, "hook": hook_stats,
        }, ""

    @staticmethod
    def _record(project, attempts) -> None:
        record_usages(
            project.pk, AIUsageRecord.Stage.SELECTION_EVAL, AIUsageRecord.PipelineVersion.V2, attempts,
            attempt=project.pipeline_attempts,
        )

    # -- output --------------------------------------------------------------

    @staticmethod
    def _row(clip: ViralClip, segments, words: int) -> List[str]:
        first_words = " ".join(clip_text(segments, clip).split()[:words])
        return [
            _clock(clip.start), _clock(clip.end), f"{clip.end - clip.start:5.1f}",
            f"{clip.virality_score:3.0f}", _cut(clip.title, TITLE_WIDTH), _cut(first_words, WORDS_WIDTH),
        ]

    HEADER = ["inicio", "fin", "dur s", "pts", "título", "primeras palabras"]
    WIDTHS = [7, 7, 5, 3, TITLE_WIDTH, WORDS_WIDTH]

    def _line(self, cells: Optional[List[str]]) -> str:
        cells = cells or [""] * len(self.WIDTHS)
        return " ".join(cell.ljust(width) for cell, width in zip(cells, self.WIDTHS))

    def _table(self, title: str, rows: List[List[str]]) -> None:
        self.stdout.write(f"-- {title} --")
        self.stdout.write(self._line(self.HEADER))
        for row in rows:
            self.stdout.write(self._line(row))
        if not rows:
            self.stdout.write("(sin clips)")

    def _side_by_side(self, old_rows: List[List[str]], new_rows: List[List[str]]) -> None:
        width = sum(self.WIDTHS) + len(self.WIDTHS) - 1
        self.stdout.write(f"{'ANTES'.ljust(width)} | SELECCIÓN V2")
        self.stdout.write(f"{self._line(self.HEADER)} | {self._line(self.HEADER)}")
        for index in range(max(len(old_rows), len(new_rows), 1)):
            left = old_rows[index] if index < len(old_rows) else None
            right = new_rows[index] if index < len(new_rows) else None
            self.stdout.write(f"{self._line(left)} | {self._line(right)}".rstrip())

    def _summary(self, project, outcome: Dict[str, Any], note: str) -> str:
        from apps.videos.services.render_pricing import render_cost

        clips, attempts = outcome["clips"], outcome["attempts"]
        seconds = sum(clip.end - clip.start for clip in clips)
        try:
            tokens = f"{render_cost(project, seconds)} tokens de render" if clips else "0 tokens de render"
        except Exception as exc:
            tokens = f"render sin precio ({type(exc).__name__})"
        costs = [attempt.estimated_cost_usd for attempt in attempts]
        if not attempts:
            llm = "sin llamadas"
        elif any(cost is None for cost in costs):
            llm = f"{len(attempts)} llamada(s), costo desconocido"
        else:
            llm = (
                f"{len(attempts)} llamada(s), {sum(a.total_tokens for a in attempts)} tokens del modelo, "
                f"USD {sum(costs):.6f}"
            )
        text = f"{len(clips)} clip(s), {seconds:.1f} s en total, {tokens}; {llm}"
        return f"{text}. {note}" if note else text

    def _rubrics(self, outcome: Dict[str, Any]) -> None:
        rubrics = outcome["rubrics"]
        if not any(rubrics):
            return
        self.stdout.write("Rúbrica de la selección v2 (0 a 3 por criterio):")
        for number, (clip, rubric) in enumerate(zip(outcome["clips"], rubrics), start=1):
            if not rubric:
                self.stdout.write(f"  {number}. {_cut(clip.title, TITLE_WIDTH)}: sin rúbrica")
                continue
            scores = " · ".join(
                f"{CRITERIA_LABELS[name]} {rubric['criteria'][name]['score']}" for name in RUBRIC_CRITERIA
            )
            self.stdout.write(
                f"  {number}. {_cut(clip.title, TITLE_WIDTH)}: {rubric['total']}/{rubric['max']} ({scores})"
            )
            for name in RUBRIC_CRITERIA:
                reason = rubric["criteria"][name].get("reason")
                if reason:
                    self.stdout.write(f"       {CRITERIA_LABELS[name]}: {reason}")

    def _hooks(self, outcome: Dict[str, Any]) -> None:
        """What the rubric's hook did: the totals of the run and, for each clip, whether its start moved."""
        stats = outcome.get("hook")
        if stats is None:
            return
        self.stdout.write(
            "Gancho de la rúbrica (candidatos): "
            f"{stats.get('moved', 0)} inicio(s) movido(s) · {stats.get('unchanged', 0)} ya abría(n) ahí · "
            f"{stats.get('not_better', 0)} sin un gancho mejor · {stats.get('no_opening', 0)} sin frase · "
            f"{stats.get('not_found', 0)} frase no encontrada · {stats.get('ambiguous', 0)} frase ambigua · "
            f"{stats.get('out_of_window', 0)} frase fuera de la ventana · "
            f"{stats.get('rejected_boundary', 0)} sin borde de oración · "
            f"{stats.get('rejected_coverage', 0)} dejaba menos de la mitad del clip · "
            f"{stats.get('rejected_duration', 0)} fuera de la duración · "
            f"{stats.get('rejected_overlap', 0)} pisaba otro clip"
        )
        for number, (clip, rubric) in enumerate(zip(outcome["clips"], outcome["rubrics"]), start=1):
            title = _cut(clip.title, TITLE_WIDTH)
            moved_from = (rubric or {}).get("hook_moved_from")
            if moved_from is None:
                self.stdout.write(f"  {number}. {title}: inicio sin mover ({_clock(clip.start)})")
                continue
            before = rubric.get("hook_before") or {}
            after = rubric["criteria"]["hook"]
            self.stdout.write(
                f"  {number}. {title}: inicio movido de {_clock(moved_from)} a {_clock(clip.start)} "
                f"(gancho {before.get('score', '?')} → {after['score']})"
            )
            if before.get("reason"):
                self.stdout.write(f"       antes: {before['reason']}")
            if after.get("reason"):
                self.stdout.write(f"       ahora: {after['reason']}")
