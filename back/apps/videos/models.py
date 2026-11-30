import re
import uuid
from django.db import models
from django.conf import settings
from django.core.validators import RegexValidator
from django.utils.translation import gettext_lazy as _

# --- 1. BRAND KIT ---
def _kit_file_path(folder, instance, filename):
    """
    Each kit keeps its files in a folder of its own, and each upload in a
    folder of its own inside it, so a file keeps the name it was uploaded with
    (what the person sees) and a storage name is never used twice: a render
    tells a new «logo.png» from the one it replaced by its name
    (VideoProject.kit_render_style). Files stored before this
    (``assets/logos/logo.png``, ``assets/logos/<kit>/logo.png``) stay where
    they are.
    """
    return f"{folder}/{instance.pk}/{uuid.uuid4().hex[:12]}/{filename}"


def kit_font_path(instance, filename):
    return _kit_file_path('assets/fonts', instance, filename)


def kit_logo_path(instance, filename):
    return _kit_file_path('assets/logos', instance, filename)


def kit_video_path(instance, filename):
    return _kit_file_path('assets/videos', instance, filename)


_HEX_COLOR = re.compile(r'#[0-9a-fA-F]{3,8}')


def normalize_color(value):
    """
    A hexadecimal color in capitals (``#ff2d55`` → ``#FF2D55``), as the
    defaults are written: the same color is then the same text, whoever
    compares it. Anything else (a color name, not a string) stays as it is.
    """
    if isinstance(value, str) and _HEX_COLOR.fullmatch(value.strip()):
        return value.strip().upper()
    return value


class BrandKit(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('users.Workspace', on_delete=models.CASCADE, related_name='brand_kits')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='brand_kits', null=True, blank=True)
    
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True)
    
    # Fuentes y Colores
    primary_font = models.FileField(upload_to=kit_font_path, null=True, blank=True)
    secondary_font = models.FileField(upload_to=kit_font_path, null=True, blank=True)
    
    primary_color = models.CharField(max_length=7, default="#FFFFFF") # Hex
    secondary_color = models.CharField(max_length=7, default="#000000")
    accent_color = models.CharField(max_length=7, default="#FFFF00")

    # Assets Gráficos
    watermark_logo = models.ImageField(upload_to=kit_logo_path, null=True, blank=True)
    intro_video = models.FileField(upload_to=kit_video_path, null=True, blank=True)
    outro_video = models.FileField(upload_to=kit_video_path, null=True, blank=True)
    # Set by a render that could not draw the stored file (a font PIL cannot read, a logo too
    # large to decode: services/brand_kit_render.py), cleared when the file is uploaded again
    # or removed. An asset that cannot be drawn is not part of the style (kit_render_style):
    # no clip is outdated for lacking it, and the screens say «subilo de nuevo».
    font_unusable = models.BooleanField(default=False, db_default=False, editable=False)
    logo_unusable = models.BooleanField(default=False, db_default=False, editable=False)
    
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # One default per workspace at most (none is valid). The views keep
            # it with a lock (BrandKitViewSet._save_one_default); this is the
            # last line against any other writer.
            models.UniqueConstraint(
                fields=['workspace'],
                condition=models.Q(is_default=True),
                name='one_default_brand_kit_per_workspace',
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.workspace.name})"


# --- 2. PROYECTO (Core) ---
class VideoProject(models.Model):
    # --- Enums de Configuración ---
    class Type(models.TextChoices):
        REPURPOSE = 'repurpose', 'Viralizar (Largo -> Cortos)'
        SINGLE_EDIT = 'single_edit', 'Edición (Clip -> Clip)'

    class EditingStyle(models.TextChoices):
        DYNAMIC = 'dynamic', 'Dinámico / Gaming'
        MINIMALIST = 'minimalist', 'Minimalista / Podcast'
        VLOG = 'vlog', 'Vlog / Lifestyle'
        HORMOZI = 'hormozi', 'Estilo Hormozi'
        CUSTOM = 'custom', 'Personalizado'

    class Status(models.TextChoices):
        UPLOADED = 'uploaded', 'Subido'
        INGESTING = 'ingesting', 'Ingesta / Analizando IA'
        AWAITING_APPROVAL = 'awaiting_approval', 'Esperando Aprobación'
        RENDERING = 'rendering', 'Renderizando'
        COMPLETED = 'completed', 'Completado'
        PARTIAL = 'partial', 'Completado con errores'
        FAILED = 'failed', 'Error'

    class PipelineStage(models.TextChoices):
        """
        Last stage the ingestion pipeline finished (see services/ai/pipeline_state.py).
        Kept apart from ``Status`` (user-facing) so retries can resume precisely.
        """
        UPLOADED = 'uploaded', 'Subido'
        AUDIO_EXTRACTED = 'audio_extracted', 'Fuente preparada'
        TRANSCRIBED = 'transcribed', 'Transcrito'
        MODERATED = 'moderated', 'Moderado'
        CLIPS_SELECTED = 'clips_selected', 'Clips seleccionados'
        RENDER_DISPATCHED = 'render_dispatched', 'Render despachado'
        COMPLETED = 'completed', 'Completado'
        PARTIAL = 'partial', 'Completado con errores'
        FAILED = 'failed', 'Error'

    class IntelligenceLevel(models.TextChoices):
        FAST = 'fast', 'Rápido (GPT-4o-mini)'
        SMART = 'smart', 'Inteligente (GPT-4o)'

    class AspectRatio(models.TextChoices):
        PORTRAIT_9_16 = '9:16', 'Vertical (TikTok/Reels)'
        SQUARE_1_1 = '1:1', 'Cuadrado (Post)'
        LANDSCAPE_16_9 = '16:9', 'Horizontal (YouTube)'

    class Layout(models.TextChoices):
        FILL = 'fill', 'Relleno (Crop Central)'
        FIT = 'fit', 'Ajustar (Bordes Negros)'
        BLURRED = 'blurred', 'Fondo Borroso'
        SPLIT = 'split', 'Split Screen (Gaming)'
        PIP = 'pip', 'Picture in Picture'
        VERSUS = 'versus', 'Versus (2 Personas)'
        ACTIVE = 'active', 'Speaker Dinámico'
        REACTION = 'reaction', 'Reacción'
        CINEMATIC = 'cinematic', 'Cinemático'
        PODCAST = 'podcast', 'Podcast (2 Personas)'
        TRENDING = 'trending', 'Trending'
        # Opt-in, behind AI_GUIDED_ZOOM_ENABLED (services/guided_zoom).
        GUIDED_ZOOM = 'guided_zoom', 'Zoom guiado (IA)'
        # Diseño automático por escena (services/layout_auto). Solo con AI_AUTO_LAYOUT_ENABLED.
        AUTO = 'auto', 'Automático (IA)'

    class PipCorner(models.TextChoices):
        BOTTOM_RIGHT = 'bottom-right', 'Abajo a la derecha'
        BOTTOM_LEFT = 'bottom-left', 'Abajo a la izquierda'
        TOP_RIGHT = 'top-right', 'Arriba a la derecha'
        TOP_LEFT = 'top-left', 'Arriba a la izquierda'

    class CameraSelectionPosition(models.TextChoices):
        LEFT = 'left', 'Izquierda'
        CENTER = 'center', 'Centro'
        RIGHT = 'right', 'Derecha'

    class GameplayPosition(models.TextChoices):
        LEFT = 'left', 'Izquierda'
        CENTER = 'center', 'Centro'
        RIGHT = 'right', 'Derecha'

    # --- Campos del Modelo ---
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    workspace = models.ForeignKey('users.Workspace', on_delete=models.CASCADE, related_name='projects')
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='uploaded_videos')
    
    title = models.CharField(max_length=255, default="Nuevo Proyecto")
    
    # Almacenamiento Cloudflare R2
    original_r2_key = models.CharField(max_length=1024, blank=True, null=True, verbose_name="Original R2 Key")
    proxy_r2_key = models.CharField(max_length=1024, blank=True, null=True, verbose_name="Proxy R2 Key")
    final_export_r2_key = models.CharField(max_length=1024, blank=True, null=True, verbose_name="Final Export R2 Key")

    # Configuración General
    project_type = models.CharField(max_length=20, choices=Type.choices, default=Type.REPURPOSE)
    editing_style = models.CharField(max_length=20, choices=EditingStyle.choices, default=EditingStyle.DYNAMIC)
    intelligence_level = models.CharField(max_length=10, choices=IntelligenceLevel.choices, default=IntelligenceLevel.FAST)
    auto_render_bypass = models.BooleanField(default=False, help_text="Si es True, salta el paso de aprobación y renderiza directo.")
    brand_kit = models.ForeignKey(BrandKit, on_delete=models.SET_NULL, null=True, blank=True)
    
    # Configuración de Renderizado
    aspect_ratio = models.CharField(max_length=10, choices=AspectRatio.choices, default=AspectRatio.PORTRAIT_9_16)
    render_layout = models.CharField(max_length=20, choices=Layout.choices, default=Layout.FILL)
    gameplay_position = models.CharField(max_length=10, choices=GameplayPosition.choices, default=GameplayPosition.CENTER)
    camera_selection_position = models.CharField(max_length=10, choices=CameraSelectionPosition.choices, default=CameraSelectionPosition.CENTER)
    # Precise Manual Crop (Normalized 0.0 - 1.0)
    manual_camera_x = models.FloatField(default=0.5)
    manual_camera_y = models.FloatField(default=0.2)
    manual_camera_zoom = models.FloatField(default=1.0)
    # Options of one layout (CORE-03), read through layout_options().
    pip_corner = models.CharField(max_length=12, choices=PipCorner.choices, default=PipCorner.BOTTOM_RIGHT)
    trending_color = models.CharField(
        max_length=7, default='#FF2D55',
        validators=[RegexValidator(r'^#[0-9a-fA-F]{6}$', 'Tiene que ser un color hexadecimal, como #FF2D55.')],
    )
    trending_text = models.CharField(max_length=60, blank=True, default='')
    speaker_tracking = models.BooleanField(default=False)
    
    # Subtítulos Pro
    class SubtitleSize(models.TextChoices):
        SMALL = 'small', 'Pequeño'
        MEDIUM = 'medium', 'Mediano'
        LARGE = 'large', 'Grande'

    class SubtitlePosition(models.TextChoices):
        TOP = 'top', 'Arriba'
        CENTER = 'center', 'Centro'
        BOTTOM = 'bottom', 'Abajo'

    add_subtitles = models.BooleanField(default=True, help_text="¿Deseas agregar subtítulos automáticos?")
    subtitle_color = models.CharField(max_length=7, default="#FFFF00", help_text="Color hexadecimal")  # DEFAULT_SUBTITLE_COLOR
    subtitle_with_emojis = models.BooleanField(default=False, help_text="¿Agregar emojis automáticos?")
    subtitle_words_per_segment = models.IntegerField(default=3, help_text="Máximo de palabras")
    subtitle_size = models.CharField(max_length=10, choices=SubtitleSize.choices, default=SubtitleSize.MEDIUM)
    subtitle_position = models.CharField(max_length=10, choices=SubtitlePosition.choices, default=SubtitlePosition.BOTTOM)

    # Opciones de IA en Renderizado
    use_facetracking = models.BooleanField(default=False, help_text="¿Deseas que la cámara siga automáticamente el rostro?")
    remove_silences = models.BooleanField(default=False, help_text='¿Deseas eliminar los silencios automáticamente para hacer el video más dinámico?')

    # Archivos Fuente (Opcional si ya está en R2)
    source_file = models.FileField(upload_to='videos/raw/%Y/%m/', null=True, blank=True)
    video_url = models.URLField(max_length=500, null=True, blank=True, help_text="URL de YouTube/Vimeo si no se sube archivo")
    
    # Metadatos IA y Paper Edit (Sprint 1 Specs)
    metadata = models.JSONField(default=dict, blank=True)
    ai_rationale_log = models.JSONField(default=dict, blank=True, verbose_name="AI Rationale")
    transcript_data = models.JSONField(null=True, blank=True, verbose_name="Transcript Data (JSON)")
    approved_segments = models.JSONField(null=True, blank=True, verbose_name="Approved Segments (Floats)")
    
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.UPLOADED)

    # Recoverable ingestion pipeline state (AICORE-7). Dedicated columns instead of
    # ``metadata`` so concurrent metadata writers cannot clobber it.
    pipeline_stage = models.CharField(max_length=32, choices=PipelineStage.choices, default=PipelineStage.UPLOADED)
    pipeline_stage_status = models.JSONField(default=dict, blank=True, help_text="Per-stage pending/running/completed/failed.")
    pipeline_attempts = models.PositiveIntegerField(default=0)
    pipeline_error_code = models.CharField(max_length=100, blank=True, default="")
    pipeline_error_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.title} ({self.workspace.name})"

    # What a render reads from the project besides the clip's trim: the style
    # (the fields of a rerender, views_clips.RERENDER_FIELDS) and the framing.
    # The resolution is not here: it was priced at creation and never changes.
    RENDER_STYLE_FIELDS = (
        'editing_style', 'render_layout', 'pip_corner', 'trending_color', 'trending_text', 'aspect_ratio',
        'add_subtitles', 'subtitle_color', 'subtitle_size', 'subtitle_position', 'subtitle_words_per_segment',
        'use_facetracking', 'remove_silences',
        'gameplay_position', 'camera_selection_position', 'manual_camera_x', 'manual_camera_y', 'manual_camera_zoom',
    )
    COLOR_FIELDS = ('trending_color', 'subtitle_color')
    # What a render applies of the project's brand kit (services/brand_kit_render.py), as part
    # of the style: the name of its font and logo files and its two subtitle colors. All empty
    # without a kit. The kit's name, accent color, secondary font, intro and outro are not here:
    # no render reads them, so changing them changes no video.
    KIT_STYLE_FIELDS = ('kit_font', 'kit_primary_color', 'kit_secondary_color', 'kit_logo')
    # The subtitle color of a new project: with it the person chose none, and a kit's
    # primary color is the text color instead.
    DEFAULT_SUBTITLE_COLOR = '#FFFF00'

    @classmethod
    def render_style_value(cls, name, value):
        """
        ``value`` of the field ``name`` as it is compared: a color whatever its
        case, an aspect ratio under its current name. Two values that give the
        same video are then equal.
        """
        if name in cls.COLOR_FIELDS:
            return normalize_color(value)
        if name == 'aspect_ratio':
            from .services.ai.contracts import LEGACY_ASPECT_RATIOS

            return LEGACY_ASPECT_RATIOS.get(value, value)
        return value

    @classmethod
    def kit_render_style(cls, kit):
        """What a render applies of ``kit`` (KIT_STYLE_FIELDS); every value empty for None."""
        if kit is None:
            return dict.fromkeys(cls.KIT_STYLE_FIELDS, '')
        # Only what can be drawn: a font or a logo marked unusable counts as none.
        return {
            'kit_font': kit.primary_font.name if kit.primary_font and not kit.font_unusable else '',
            'kit_primary_color': normalize_color(kit.primary_color) or '',
            'kit_secondary_color': normalize_color(kit.secondary_color) or '',
            'kit_logo': kit.watermark_logo.name if kit.watermark_logo and not kit.logo_unusable else '',
        }

    def render_style(self, changes=None):
        """
        The style a render of this project reads now (RENDER_STYLE_FIELDS and
        KIT_STYLE_FIELDS), as it is compared. With ``changes`` (field -> new
        value, ``brand_kit`` among them), the style it would read once saved.
        """
        changes = changes or {}
        style = {
            name: self.render_style_value(name, changes[name] if name in changes else getattr(self, name))
            for name in self.RENDER_STYLE_FIELDS
        }
        style.update(self.kit_render_style(changes['brand_kit'] if 'brand_kit' in changes else self.current_brand_kit()))
        return style

    def current_brand_kit(self):
        """The project's kit, or None: without one, or deleted since this row was read (SET_NULL)."""
        try:
            return self.brand_kit
        except BrandKit.DoesNotExist:
            return None

    def legacy_render_style(self):
        """
        The style of a file rendered before VideoClip.rendered_style, as far as
        anyone knows: the one the project has now, without a kit. No render
        drew a kit before each one recorded its style.
        """
        return {**self.render_style(), **self.kit_render_style(None)}

    # Fields a render only reads with one setting of another: the options of one
    # layout, and how the subtitles look when there are any.
    _LAYOUT_ONLY_FIELDS = {'pip_corner': 'pip', 'trending_color': 'trending', 'trending_text': 'trending'}
    _SUBTITLE_ONLY_FIELDS = (
        'subtitle_color', 'subtitle_size', 'subtitle_position', 'subtitle_words_per_segment',
        'kit_font', 'kit_primary_color', 'kit_secondary_color',
    )

    @classmethod
    def effective_render_style(cls, style):
        """
        ``style`` (a render_style()) without what a render with it never reads:
        the options of a layout it does not use, and the look of subtitles it
        does not add (the kit's font and colors among it; its logo is always
        read). The text color is the one drawn: the kit's primary color when
        the project keeps DEFAULT_SUBTITLE_COLOR, the project's otherwise. Two
        styles equal here give the same video.
        """
        skipped = {name for name, layout in cls._LAYOUT_ONLY_FIELDS.items() if style.get('render_layout') != layout}
        if style.get('add_subtitles') is False:
            skipped.update(cls._SUBTITLE_ONLY_FIELDS)
        effective = {name: value for name, value in style.items() if name not in skipped}
        if 'kit_primary_color' in effective:
            kit_color = effective.pop('kit_primary_color')
            if kit_color and effective.get('subtitle_color') == cls.DEFAULT_SUBTITLE_COLOR:
                effective['subtitle_color'] = kit_color
        return effective

    def keep_rendered_style(self, changes):
        """
        Before ``changes`` (field -> new value) are saved without a render having
        delivered them (the project's PATCH, the style of a rerender that may
        fail): the clips whose file has no style of its own (rendered before
        VideoClip.rendered_style) get the style the project has now, the one
        they were rendered with as far as anyone knows, without a kit
        (legacy_render_style). Call it with the project's row locked, before
        saving.
        """
        current = self.render_style()
        wanted = self.render_style(changes)
        # A field of the style, or a kit that draws something else (never the kit for its own sake).
        if any(wanted[name] != current[name] for name in self.RENDER_STYLE_FIELDS) or (
            self.effective_render_style(wanted) != self.effective_render_style(current)
        ):
            (
                VideoClip.objects.filter(project_id=self.pk, rendered_style__isnull=True)
                .exclude(s3_object_key__isnull=True).exclude(s3_object_key='')
                .update(rendered_style=self.legacy_render_style())
            )

    def layout_options(self):
        """The options of one layout only (CORE-03), as get_layout_strategy takes them."""
        return {
            'pip_corner': self.pip_corner,
            'trending_color': self.trending_color,
            'trending_text': self.trending_text,
        }


# --- 3. CLIP ---
class VideoClip(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Borrador'
        RENDERING = 'rendering', 'Renderizando'
        COMPLETED = 'completed', 'Listo para descargar'
        PUBLISHED = 'published', 'Publicado'
        FAILED = 'failed', 'Error'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(VideoProject, on_delete=models.CASCADE, related_name='clips')
    
    title = models.CharField(max_length=255)
    # Mantener s3_object_key por compatibilidad con r2_key
    s3_object_key = models.CharField(max_length=1024, blank=True, null=True, verbose_name="R2/S3 Key")
    # One frame of the rendered file (a JPEG next to it), made at the end of
    # the render, best effort: None when there is no render or it could not
    # be made (services/clip_media.py). It goes with the file it shows.
    thumbnail_object_key = models.CharField(max_length=1024, blank=True, null=True, editable=False)
    
    start_time = models.FloatField()
    end_time = models.FloatField()
    # The trim of the file in s3_object_key: written with it when a render saves it
    # (RenderEngine.render_clip), so it always describes that file. A trim saved without
    # rendering («Guardar» in the editor, views_clips.ClipDetailView) leaves it as it was,
    # and the clip does not go out until it is rendered again (scheduled_posts.render_outdated).
    # None: a file rendered before these columns, whose trim is taken as the saved one.
    rendered_start_time = models.FloatField(null=True, blank=True, editable=False)
    rendered_end_time = models.FloatField(null=True, blank=True, editable=False)
    # The style of the file in s3_object_key (VideoProject.render_style()), written with
    # it like the trim. A PATCH of the project that changes the style without rendering
    # leaves it as it was: the project then reads render_outdated (VideoProjectSerializer).
    # None: no file, or one rendered before this column; the PATCH that first changes the
    # style writes the style it had (VideoProjectSerializer.update).
    rendered_style = models.JSONField(null=True, blank=True, editable=False)

    def style_outdated(self, style):
        """True when this clip's file was rendered with another style than ``style`` (a project's render_style())."""
        if not self.s3_object_key or not isinstance(self.rendered_style, dict):
            return False
        # A field the old render did not save counts as unchanged.
        rendered = {
            name: VideoProject.render_style_value(name, self.rendered_style[name]) if name in self.rendered_style else value
            for name, value in style.items()
        }
        # Only what a render reads: an option of another layout, or the look of
        # subtitles that are off, changes no video.
        return VideoProject.effective_render_style(rendered) != VideoProject.effective_render_style(style)

    virality_score = models.IntegerField(default=0)
    ai_reasoning = models.TextField(blank=True)
    # Selection v2 (AI_SELECTION_V2_ENABLED): how the rubric scored the clip,
    # ``{version, total, max, criteria: {hook|context|payoff|emotion|shareability:
    # {score 0-3, reason}}, topic?}`` (services/ai/selection_v2.py). virality_score stays the first pass's.
    # None for every clip selected without it, and for one it could not score.
    selection_rubric = models.JSONField(null=True, blank=True, editable=False)
    
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.DRAFT)
    # Which delivery of render_clip_task owns the RENDERING clip: set by the
    # claim, replaced when a redelivered copy takes it over, cleared when the
    # clip leaves RENDERING. Every later write of a delivery is conditional on
    # it, so a copy that lost the clip never resets, fails or completes it.
    render_claim_token = models.UUIDField(null=True, blank=True, editable=False)
    # Render starts whose delivery never ended (its worker died): +1 on each
    # claim, -1 when that delivery ends, 0 when the clip reaches a final
    # state. Capped by RENDER_CLIP_MAX_STARTS. db_default keeps the default in
    # the database, so a worker running the previous code (which does not know
    # the column) can still insert clips between the migration and its restart.
    render_unfinished_starts = models.PositiveIntegerField(default=0, db_default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.title} @ {self.start_time}s"


# --- 4. CAPA / OVERLAY ---
class ClipLayer(models.Model):
    class LayerType(models.TextChoices):
        TEXT = 'text', 'Texto / Subtítulo'
        IMAGE = 'image', 'Imagen / Logo'
        VIDEO = 'video', 'Video Overlay'
        AUDIO = 'audio', 'Audio / Música'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    clip = models.ForeignKey(VideoClip, on_delete=models.CASCADE, related_name='layers')
    
    layer_type = models.CharField(max_length=20, choices=LayerType.choices)
    start_time = models.FloatField(default=0.0)
    end_time = models.FloatField(null=True, blank=True)
    
    content = models.TextField(blank=True) 
    asset_file = models.FileField(upload_to='assets/layers/', null=True, blank=True)
    
    config = models.JSONField(default=dict, blank=True)
    is_ai_generated = models.BooleanField(default=False)
    prompt_used = models.CharField(max_length=255, blank=True)

    def __str__(self):
        return f"{self.layer_type} @ {self.start_time}s"


class ScheduledPost(models.Model):
    """
    State Machine for social media distribution.
    Orchestrates when and where a video clip is published.
    """
    class Platform(models.TextChoices):
        TIKTOK = 'TIKTOK', 'TikTok'
        INSTAGRAM_REELS = 'INSTAGRAM_REELS', 'Instagram Reels'
        YOUTUBE_SHORTS = 'YOUTUBE_SHORTS', 'YouTube Shorts'

    class Status(models.TextChoices):
        DRAFT = 'DRAFT', 'Borrador'
        SCHEDULED = 'SCHEDULED', 'Programado'
        QUEUED = 'QUEUED', 'En Cola (ETA)'
        PROCESSING = 'PROCESSING', 'Publicando...'
        PUBLISHED = 'PUBLISHED', 'Publicado'
        FAILED = 'FAILED', 'Fallido'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    video_clip = models.ForeignKey(VideoClip, on_delete=models.CASCADE, related_name='scheduled_posts')
    
    platform = models.CharField(max_length=20, choices=Platform.choices)
    publish_at = models.DateTimeField(verbose_name="Publish Date (UTC)")
    
    status = models.CharField(
        max_length=20, 
        choices=Status.choices, 
        default=Status.DRAFT
    )
    
    error_log = models.TextField(null=True, blank=True)
    retry_count = models.IntegerField(default=0)
    
    # AI SEO Metadata (Generated)
    generated_caption = models.TextField(null=True, blank=True, verbose_name="AI Caption")
    generated_hashtags = models.JSONField(null=True, blank=True, verbose_name="AI Hashtags")

    # What will be published (DIST-03). Empty means "the AI suggestion", which the API
    # shows in its place until the user writes their own text.
    caption = models.TextField(blank=True, default='')
    hashtags = models.JSONField(default=list, blank=True)
    # The user emptied that part over the AI's (a PATCH with `caption: ""` or `hashtags: []` while
    # the post had the AI's): it goes out empty, as the API showed it, never with the AI's
    # (rehearsal 8). An empty part saved before any AI text keeps meaning "the AI's". Set by
    # services/scheduled_posts.update_post; a «Regenerar» that replaces the user's text clears it.
    # db_default: a worker of the previous release inserts posts without the columns during a deploy.
    caption_cleared = models.BooleanField(default=False, db_default=False, editable=False)
    hashtags_cleared = models.BooleanField(default=False, db_default=False, editable=False)
    # Link to the post once published; null while the network still processes it (TikTok).
    post_url = models.URLField(max_length=500, null=True, blank=True)
    # The post's id at the publishing provider (Ayrshare's post id), once it accepted it.
    external_id = models.CharField(max_length=255, null=True, blank=True)
    # Version of the idempotency key the publisher sends (apps.integrations.social.idempotency_key).
    # Moves only when the key can no longer publish: the user's "Reintentar" (services/scheduled_posts.py
    # retry_post), or a definitive answer that nothing went out. The worker's own retries keep it, so the
    # provider refuses a second copy of an attempt that did reach it. db_default: a worker of the previous
    # release inserts posts without the column during a deploy.
    publish_key_version = models.PositiveIntegerField(default=0, db_default=0, editable=False)
    # The current key went to the provider without a clear answer yet (set before each attempt, cleared
    # by a clear one): an attempt with it may have published. While set, the worker never changes the
    # key, and a refusal or running out of retries is an unknown outcome, never "try again".
    publish_key_unclear = models.BooleanField(default=False, db_default=False, editable=False)
    # Retries stick to the same route. A lost response must never lead to
    # another upload through a different provider.
    publish_route = models.CharField(max_length=12, default='', db_default='', editable=False)
    # TikTok direct-post options (privacy_level, allow_comment, ...); null for other platforms.
    tiktok = models.JSONField(null=True, blank=True)
    # When the API asked for the AI text (a post created with SEO, or "Regenerar"),
    # until process_video_seo stores it or fails: the API shows `seo_status:
    # "pending"` meanwhile, over the previous text (services/scheduled_posts.py).
    seo_requested_at = models.DateTimeField(null=True, blank=True, editable=False)
    # When the user last saved `caption` or `hashtags` through the API (a PATCH, or created with
    # them and an AI text request: the request's own time). A "Regenerar" replaces that text only
    # if it was asked for after it (process_video_seo), and the post waits for it meanwhile
    # (services/scheduled_posts.waits_for_ai_text).
    text_edited_at = models.DateTimeField(null=True, blank=True, editable=False)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['publish_at']
        indexes = [
            models.Index(fields=['status', 'publish_at']),
            # The posts whose AI text is on its way, a few rows: fail_lost_ai_texts reads them on every
            # beat run and after every write that leaves a post due (services/scheduled_posts.py).
            models.Index(
                fields=['seo_requested_at'], name='post_seo_requested_idx',
                condition=models.Q(seo_requested_at__isnull=False),
            ),
        ]

    def __str__(self):
        return f"{self.platform} @ {self.publish_at}"

    # What goes out. The one rule the API (ScheduledPostSerializer) and the publisher
    # (upload_to_social_network) share: the user's text, or else the AI's, each part on its own.
    # A part the user emptied over the AI's (`*_cleared`) is theirs: it goes out empty.
    def caption_to_publish(self):
        if self.caption or self.caption_cleared:
            return self.caption
        return self.generated_caption or ''

    def hashtags_to_publish(self):
        if self.hashtags or self.hashtags_cleared:
            return self.hashtags
        return self.generated_hashtags or []


class PostIdempotencyKey(models.Model):
    """
    The `Idempotency-Key` of a POST /scheduled-posts/ (or /bulk/) that created
    posts: a request that repeats it in the same workspace gets those posts
    back and creates nothing (contract `social.createPost`). Claimed at the
    start of the request's transaction, so a concurrent copy waits on the
    unique index and then answers with what the first one created.
    """
    id = models.BigAutoField(primary_key=True)
    workspace = models.ForeignKey('users.Workspace', on_delete=models.CASCADE, related_name='+')
    key = models.CharField(max_length=255)
    # sha256 of the endpoint and the body: the same key with another body is a 409.
    fingerprint = models.CharField(max_length=64)
    post_ids = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['workspace', 'key'], name='one_post_request_per_key'),
        ]
        indexes = [models.Index(fields=['workspace', 'created_at'], name='post_idem_ws_created_idx')]

    def __str__(self):
        return f"Idempotency-Key de publicaciones ({self.workspace_id})"


class AIUsageRecord(models.Model):
    """
    One row per executed AI call attempt (AICORE-8): source of the pilot metrics
    export. Insert-only: rows are never updated or replaced, so a stage that runs
    twice (redelivery, lost ownership) leaves two rows and both charges stay visible.

    Privacy by construction: no free-text column exists. ``error_code`` is the
    CLASS NAME of the AIError (never ``str(exc)``) and ``resolved_model`` is a
    model name reported by the provider, so a title, transcript, prompt or
    provider message can never reach this table.
    """

    class Stage(models.TextChoices):
        PROMPT_PARSE = 'prompt_parse', 'Prompt-to-Edit parse'
        TRANSCRIPTION = 'transcription', 'Transcription'
        SELECTION = 'selection', 'Selection'
        SEO = 'seo', 'Social metadata'
        MODERATION = 'moderation', 'Content moderation'
        # Calls of `manage.py compare_selection`: an internal comparison of the
        # selection on a project's stored transcript. Never part of what the
        # project's own pipeline spent.
        SELECTION_EVAL = 'selection_eval', 'Selection comparison (internal)'

    class PipelineVersion(models.TextChoices):
        LEGACY = 'legacy', 'Legacy'
        V2 = 'v2', 'AI Core V2'

    class Role(models.TextChoices):
        PRIMARY = 'primary', 'Primary'
        FALLBACK = 'fallback', 'Fallback'

    # Cost history outlives the project (AICORE-18): deleting a project leaves its
    # rows, and their project_id, in the pilot export. No DB constraint, so the
    # dangling id is allowed; `record.project` raises DoesNotExist for those rows.
    project = models.ForeignKey(
        VideoProject, on_delete=models.DO_NOTHING, db_constraint=False,
        related_name='ai_usage_records', db_index=True,
    )
    stage = models.CharField(max_length=16, choices=Stage.choices)
    pipeline_version = models.CharField(max_length=8, choices=PipelineVersion.choices)
    attempt = models.PositiveSmallIntegerField(help_text="VideoProject.pipeline_attempts when recorded.")
    role = models.CharField(max_length=8, choices=Role.choices)

    provider = models.CharField(max_length=64)
    model = models.CharField(max_length=64)
    resolved_model = models.CharField(max_length=64, null=True, blank=True)

    success = models.BooleanField()
    error_code = models.CharField(max_length=64, null=True, blank=True)

    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    # Billed as output but not part of completion_tokens (Gemini thinking).
    reasoning_tokens = models.PositiveIntegerField(default=0)
    total_tokens = models.PositiveIntegerField(default=0)
    cache_read_tokens = models.PositiveIntegerField(default=0)
    audio_seconds = models.FloatField(null=True, blank=True)
    latency_seconds = models.FloatField()
    cached = models.BooleanField(default=False)

    # 9 decimals (the plan said 6): LLM costs per call are often below 1e-6 USD
    # and pricing.py rounds to 9 places, so 6 would truncate them to zero.
    estimated_cost_usd = models.DecimalField(max_digits=14, decimal_places=9, null=True, blank=True)
    pricing_version = models.CharField(max_length=16, null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=['created_at', 'project'], name='ai_usage_created_project_idx'),
            # NOT unique on purpose: rows are insert-only, one per actual execution.
            # A redelivery or a lost-ownership re-run keeps the same ``attempt``, and
            # overwriting would hide a second billed execution.
            models.Index(
                fields=['project', 'stage', 'attempt', 'role'], name='ai_usage_pk_stage_att_role_idx'
            ),
        ]

    def __str__(self):
        return f"{self.stage}/{self.role} attempt={self.attempt} ({self.project_id})"


class ModerationOverride(models.Model):
    """
    ADR-011 D-M5: an admin lets a project blocked by moderation through the
    ingestion moderation stage. Insert-only audit record (who, when, why); the
    stage passes without calling the API while one exists for the project.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    project = models.ForeignKey(
        VideoProject, on_delete=models.CASCADE, related_name='moderation_overrides'
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, editable=False,
        related_name='+',
    )
    reason = models.TextField(help_text="Por qué se permite el contenido (revisión humana).")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"Override de moderación {self.project_id} ({self.created_at:%Y-%m-%d})"

class ClipPreview(models.Model):
    """
    PTE-03: low-resolution, free, temporary render of a clip, so the user sees
    the layout and subtitles before paying for the final render.

    - Rendered at PREVIEW_HEIGHT (360p) with no face tracking and no silence
      removal, to stay fast; it never touches the wallet.
    - It expires PREVIEW_TTL_SECONDS after it is ready: the API stops serving
      it and ``cleanup_expired_previews`` deletes the row and its file.
    """
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pendiente'
        RENDERING = 'rendering', 'Renderizando'
        READY = 'ready', 'Lista'
        FAILED = 'failed', 'Error'

    ACTIVE_STATUSES = (Status.PENDING, Status.RENDERING)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    clip = models.ForeignKey(VideoClip, on_delete=models.CASCADE, related_name='previews')
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+',
    )
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    # Local path (USE_R2=False) or R2 object key of the rendered file.
    storage_key = models.CharField(max_length=1024, blank=True, default='')
    # Static error class name, never a message (log privacy).
    error_code = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    ready_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(db_index=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['clip', 'status'])]

    def __str__(self):
        return f"Preview {self.status} de {self.clip_id}"
