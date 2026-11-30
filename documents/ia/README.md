# IA en OneCreator: arquitectura general

Este set documenta el core de IA del backend (`back/`): qué hace cada pieza, en qué orden corre y qué deja escrito. El recorrido completo de un video es: **subida** (validación con ffprobe y reserva de tokens) → **ingesta** en Celery (fuente a R2, **transcripción** con Groq Whisper, **moderación** con la Moderation API de OpenAI, **selección de clips** con un LLM vía LiteLLM) → **aprobación** del usuario (paper edit) → **render** con layouts, seguimiento de caras y detección de quién habla → **metadata social** (caption y hashtags por publicación) → **publicación** por el proveedor de publicación del espacio (Ayrshare o Upload-Post). Cada llamada a Groq o al LLM del pipeline reserva capacidad propia antes de salir (si `AI_CAPACITY_ENABLED=True`) y deja filas de uso (`AIUsageRecord`) con su costo estimado.

Este README da el mapa. El detalle de cada flujo está en los documentos del [índice](#índice-de-documentos).

## Componentes

```mermaid
flowchart TD
    CLI["Cliente (front)"] -->|"HTTP con JWT"| API["API Django + DRF (VideoProjectViewSet)"]
    API -->|"validate_upload"| FF["ffmpeg / ffprobe / MoviePy"]
    API --> PG[("Postgres")]
    API -->|"encola tareas"| BR["Valkey: broker de Celery"]
    BR --> WD["Worker Celery, cola celery"]
    BR --> WR["Worker Celery, cola render"]
    WD --> PG
    WR --> PG
    WD -->|"project_lock y lock de SEO"| LK["Valkey: locks"]
    WD -->|"CapacityGate"| CB["Valkey: buckets de capacidad"]
    WD -->|"transcripción"| GQ["Groq Whisper"]
    WD -->|"selección, Prompt-to-Edit y SEO"| LL["LiteLLM: Gemini primario y fallback"]
    WD -->|"AI_Security_Shield"| OM["OpenAI Moderation API"]
    WD -->|"original, proxy y render final"| ST["R2 o disco local (USE_R2)"]
    WR --> ST
    WD --> FF
    WR --> FF
    WD -->|"caras"| MP["MediaPipe local (face_detector.tflite)"]
    WR --> MP
    WD -->|"publicación"| AY["Proveedor de publicación: Ayrshare o Upload-Post"]
```

| Componente | Archivo | Rol |
|------------|---------|-----|
| API (DRF) | [views.py](../../back/apps/videos/views.py) | `VideoProjectViewSet`: `create`, `from_prompt` (`from-prompt`), `approve_paper_edit` (`approve-paper-edit`) y `paper_edit_data`. Valida la subida, reserva tokens y encola `process_initial_ingestion`, o, al aprobar, un `render_clip_task` por segmento aprobado. Rutas bajo `api/v1/projects/`. Cada request trabaja en el workspace activo (`X-Workspace-Id`) y con el rol que el usuario tiene ahí ([01](01-creacion-de-proyecto.md#workspace-activo-y-roles)) |
| API de clips y renders pedidos (DRF) | [views_clips.py](../../back/apps/videos/views_clips.py) | `clips/:id/` (leer, título y recorte, borrar), `clips/:id/render/`, `clips/:id/retry/`, `projects/:id/rerender/`, `projects/:id/render/stop/` y `projects/:id/redispatch/`. Los renders reservan antes de volver el proyecto a `render_dispatched` ([06](06-render-caras-y-hablante.md#renders-que-pide-el-usuario)); `render/stop/` detiene el render en curso ([06](06-render-caras-y-hablante.md#detener-un-render)); el re-despacho reserva de nuevo lo que se devolvió ([02](02-pipeline-de-ingesta.md#flujo-re-entregas-idempotencia-y-re-despacho-manual)) |
| Celery | [celery.py](../../back/backend/celery.py), [settings/base.py](../../back/backend/settings/base.py) | Broker y result backend en `REDIS_URL`. `CELERY_TASK_ROUTES` manda `apps.videos.tasks.render_clip_task` y `apps.videos.tasks.render_video_segments` a la cola `render`; el resto va a la cola por defecto de Celery, `celery`. Los workers consumen las dos: `celery -A backend worker -Q celery,render` ([docker-compose.yml](../../docker-compose.yml)) |
| Postgres | `DATABASE_URL` (Postgres en `docker-compose.yml`; sin la variable, SQLite) | `VideoProject` (etapa, estado por etapa, `metadata`), `VideoClip`, `ScheduledPost`, `AIUsageRecord`, `ModerationOverride` y el wallet |
| Valkey / Redis | `REDIS_URL` (servicio `redis`, imagen `valkey/valkey:8-alpine`) | Broker de Celery, lock por proyecto (`lock:pipeline:project:<id>`), lock y resultado pendiente de SEO (`lock:seo:post:<id>`, `seo:pending:<id>`) y buckets de capacidad (`capacity:v1:<modelo>:<recurso>_per_<ventana>`) |
| Almacenamiento | [storage_service.py](../../back/apps/videos/services/storage_service.py) | `CloudflareR2Manager`: R2 con `USE_R2=True`; con `False`, todo opera sobre el disco local |
| Groq Whisper | [groq_transcription.py](../../back/apps/videos/services/ai/groq_transcription.py) | Transcripción V2 por chunks con `AI_DEFAULT_TRANSCRIPTION_MODEL` |
| LLM vía LiteLLM | [litellm_selection.py](../../back/apps/videos/services/ai/litellm_selection.py) | Selección de clips, lector de prompts y SEO. Primario `AI_DEFAULT_LLM_MODEL`, un intento de fallback con `AI_FALLBACK_LLM_MODEL` si su proveedor tiene key |
| OpenAI Moderation | [security.py](../../back/apps/core/security.py) | `AI_Security_Shield.check_content_safety`: modera por bloques y falla cerrado |
| MediaPipe (local) | [face_tracker.py](../../back/apps/videos/services/face_tracker.py) | Detección de caras en el worker, sin proveedor externo |
| ffmpeg / ffprobe | [media_validation.py](../../back/apps/videos/services/media_validation.py), [ffmpeg_utils.py](../../back/apps/videos/utils/ffmpeg_utils.py) | Validación de la subida (ffprobe), audio FLAC para Groq, proxy web y render con MoviePy |
| API de publicaciones y redes (DRF) | [views_social.py](../../back/apps/videos/views_social.py), [views_social_accounts.py](../../back/apps/videos/views_social_accounts.py) | `scheduled-posts/` (`ScheduledPostViewSet`: crear una o en lote, editar, cancelar, reintentar, regenerar el texto) y `social-accounts/` (listar, `connect/` y desconectar una red). Ningún endpoint llama a la red al escribir un post ([05](05-seo-y-publicacion.md#flujo-la-api-de-publicaciones)) |
| Proveedor de publicación | [tasks/social.py](../../back/apps/videos/tasks/social.py), [apps/integrations/social/](../../back/apps/integrations/social/__init__.py) | `upload_to_social_network` publica el clip con el texto que sale (`caption_to_publish`, `hashtags_to_publish`) por el proveedor del perfil del espacio: `AyrshareProvider` o `UploadPostProvider`. `SOCIAL_PROVIDER` (default `ayrshare`) solo elige el de los perfiles nuevos ([05](05-seo-y-publicacion.md#capa-de-proveedores)) |

## Mapa de módulos

Rutas relativas a `back/apps/videos/` salvo indicación.

| Módulo | Qué hace |
|--------|----------|
| [tasks/\_\_init\_\_.py](../../back/apps/videos/tasks/__init__.py) | Reexporta las tareas. Cada una conserva su nombre registrado `apps.videos.tasks.<nombre>` |
| [tasks/shared.py](../../back/apps/videos/tasks/shared.py) | Helpers compartidos: descarga con yt-dlp (`download_from_youtube`, que revisa el link otra vez y aplica el tope de duración del plan y de tamaño), política de reintentos (`_is_retryable_pipeline_error`, `_retry_countdown`), `_merge_metadata`, filas de uso y helpers de capacidad |
| [views_project_data.py](../../back/apps/videos/views_project_data.py) | Lecturas y descargas: actividad del proyecto, .zip de los clips, link de un clip y `probe-link` ([01](01-creacion-de-proyecto.md#actividad-del-proyecto), [06](06-render-caras-y-hablante.md#descargas-de-clips)) |
| [services/link_validation.py](../../back/apps/videos/services/link_validation.py) | `validate_video_link`: sitios admitidos y protección contra SSRF de los links ([01](01-creacion-de-proyecto.md#links-admitidos)) |
| [services/ytdlp_safe.py](../../back/apps/videos/services/ytdlp_safe.py) | La única forma de correr yt-dlp: solo los extractores de los sitios admitidos, un video que no esté en vivo, cada salto revisado y ningún pedido ni redirección a una dirección no pública ([01](01-creacion-de-proyecto.md#links-admitidos)) |
| [services/link_probe.py](../../back/apps/videos/services/link_probe.py), [services/link_probe_worker.py](../../back/apps/videos/services/link_probe_worker.py) | `probe_link`: título y duración de un link con yt-dlp en un proceso aparte, con entorno mínimo, grupo de procesos propio y tope de tiempo |
| [services/project_activity.py](../../back/apps/videos/services/project_activity.py) | `build_activity`: actividad del proyecto armada con lo guardado |
| [services/clip_download.py](../../back/apps/videos/services/clip_download.py) | Link firmado de un clip y .zip de los clips listos, con topes de tamaño y tiempo |
| [tasks/ingestion.py](../../back/apps/videos/tasks/ingestion.py) | `process_initial_ingestion`: lock, Prompt-to-Edit, etapas, espera de capacidad, fallo final y reembolso |
| [tasks/render.py](../../back/apps/videos/tasks/render.py) | `render_clip_task` (cola `render`), `finalize_project_render` y `render_video_segments` (paper edit de antes, en una sola exportación). También `render_clip_preview_task` y `cleanup_expired_previews` (la vista previa gratis, [06](06-render-caras-y-hablante.md#vista-previa-de-un-clip)) |
| [tasks/render_recovery.py](../../back/apps/videos/tasks/render_recovery.py) | `recover_stuck_renders`: renders e ingestas que quedaron sin worker ([07](07-capacidad-costos-y-operacion.md#operación-renders-trabados)) |
| [tasks/social.py](../../back/apps/videos/tasks/social.py) | `process_video_seo`, `dispatch_scheduled_posts_batch`, `upload_to_social_network` y `fill_post_links` (el link que llega después) |
| [views_clips.py](../../back/apps/videos/views_clips.py) | Los renders que pide el usuario (`_start_paid_render`), detener un render y el re-despacho |
| [views_social.py](../../back/apps/videos/views_social.py), [serializers_social.py](../../back/apps/videos/serializers_social.py) | `ScheduledPostViewSet` y el post como lo muestra el contrato de la web |
| [views_social_accounts.py](../../back/apps/videos/views_social_accounts.py) | Las redes del espacio: listar, conectar y desconectar |
| [apps/integrations/social/](../../back/apps/integrations/social/__init__.py) | Capa de proveedores de publicación: `SocialProvider` (`base.py`), `AyrshareProvider`, `UploadPostProvider`, errores propios (`errors.py`) y el perfil y las cuentas del espacio (`accounts.py`). `direct.py` es la publicación directa, apagada sin `SOCIAL_DIRECT_ACCOUNT_SOURCE` ([05](05-seo-y-publicacion.md#capa-de-proveedores)) |
| [apps/integrations/tasks.py](../../back/apps/integrations/tasks.py) | `delete_orphan_social_profiles` y `clean_social_profiles`: perfiles del proveedor que ya no usa nadie |
| [services/ai/\_\_init\_\_.py](../../back/apps/videos/services/ai/__init__.py) | Paquete del core: contratos y errores compartidos |
| [services/ai/audio_preprocessor.py](../../back/apps/videos/services/ai/audio_preprocessor.py) | `AudioPreprocessor`: FLAC 16 kHz mono y ventanas de 600 s con 2 s de solapamiento |
| [services/ai/capacity.py](../../back/apps/videos/services/ai/capacity.py) | Token buckets en Valkey: `CapacityGate.reserve` y `settle` |
| [services/ai/clip_validation.py](../../back/apps/videos/services/ai/clip_validation.py) | `sanitize_clips`: candidatos válidos, dentro del video, sin solaparse y anclados a palabras |
| [services/ai/contracts.py](../../back/apps/videos/services/ai/contracts.py) | Contratos Pydantic: transcripción, `ViralClip`, `ProviderUsage`, `AIExecutionResult` |
| [services/ai/errors.py](../../back/apps/videos/services/ai/errors.py) | Jerarquía `AIError` (reintentable o no), `is_retryable_error`, `is_billing_uncertain` |
| [services/ai/evaluation.py](../../back/apps/videos/services/ai/evaluation.py) | WER y error de timestamps del gate G1. Módulo puro |
| [services/ai/groq_transcription.py](../../back/apps/videos/services/ai/groq_transcription.py) | `GroqTranscriptionProvider`: chunks, corrección de offset y deduplicación del solapamiento |
| [services/ai/litellm_selection.py](../../back/apps/videos/services/ai/litellm_selection.py) | `LiteLLMSelectionProvider`: selección con salida estructurada, primario y un fallback |
| [services/ai/llm_credentials.py](../../back/apps/videos/services/ai/llm_credentials.py) | `provider_for_model` y `resolve_api_key`: key por llamada según el prefijo del modelo |
| [services/ai/llm_options.py](../../back/apps/videos/services/ai/llm_options.py) | `reasoning_effort_setting` y `reasoning_kwargs` (`AI_LLM_REASONING_EFFORT`), `temperature_kwargs` (sin temperatura para Gemini 3 con `AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE`) y `primary_timeout_seconds` (`AI_LLM_PRIMARY_TIMEOUT_SECONDS`) |
| [services/ai/pipeline_state.py](../../back/apps/videos/services/ai/pipeline_state.py) | Máquina de etapas con compare-and-set: `advance`, `set_stage_status`, `mark_failed`, `reopen` |
| [services/ai/pricing.py](../../back/apps/videos/services/ai/pricing.py) | Tabla de precios versionada (`PRICING_VERSION`), `estimate_llm_cost`, `estimate_asr_cost` |
| [services/ai/project_lock.py](../../back/apps/videos/services/ai/project_lock.py) | `project_lock`: lock por proyecto con dueño, TTL y heartbeat |
| [services/ai/prompt_parser.py](../../back/apps/videos/services/ai/prompt_parser.py) | `PromptParser`: prompt del usuario a `ProjectConfig` (PTE-01a) |
| [services/ai/prompt_hints.py](../../back/apps/videos/services/ai/prompt_hints.py) | `recognised_options`: las opciones que un pedido nombra con palabras fijas (formato, «sin subtítulos», color y tamaño), para completar lo que el modelo dejó afuera. `unsupported_asks`: lo que pide y el producto todavía no hace (música, logo, duración de los clips) |
| [services/ai/prompt_validator.py](../../back/apps/videos/services/ai/prompt_validator.py) | `apply_prompt_to_project` y `ConfigValidator`: valida contra el plan y aplica (PTE-01b) |
| [services/ai/rollout.py](../../back/apps/videos/services/ai/rollout.py) | `v2_enabled_for`: switch maestro y allowlist |
| [services/ai/selection_v2.py](../../back/apps/videos/services/ai/selection_v2.py) | `TwoPassSelectionProvider`: selección en dos pasadas con rúbrica y cantidad garantizada. Solo con `AI_SELECTION_V2_ENABLED` ([03](03-transcripcion-moderacion-seleccion.md#selección-v2-optativa-apagada-por-defecto)) |
| [services/ai/clip_length.py](../../back/apps/videos/services/ai/clip_length.py) | `rules_for`: la duración de los clips que eligió la persona (`clip_length`), solo con selección v2 |
| [services/ai/selection_criteria.py](../../back/apps/videos/services/ai/selection_criteria.py) | `normalize_selection_criteria`: preferencia libre del usuario para la selección (PTE-02) |
| [services/ai/transcript_formatter.py](../../back/apps/videos/services/ai/transcript_formatter.py) | `build_timestamped_transcript`: líneas `[START-END] text` para el LLM |
| [services/ai/usage_recorder.py](../../back/apps/videos/services/ai/usage_recorder.py) | `record_usages`: filas `AIUsageRecord` insert-only que nunca rompen la etapa |
| [services/transcription_engine.py](../../back/apps/videos/services/transcription_engine.py) | `TranscriptionEngine`: fachada de transcripción. `resolve_backend` elige `groq` o `local` |
| [services/selection_engine.py](../../back/apps/videos/services/selection_engine.py) | `SelectionEngine`: fachada de selección. V2 con LiteLLM o legacy con `GeminiFlashStrategy` |
| [services/seo_engine.py](../../back/apps/videos/services/seo_engine.py) | `SEOOptimizationService`: caption y hashtags por publicación. `clip_transcript`, `compose_caption` |
| [services/media_validation.py](../../back/apps/videos/services/media_validation.py) | `validate_upload`: tipo real con libmagic, ffprobe y límites `AI_UPLOAD_*` |
| [services/render_engine.py](../../back/apps/videos/services/render_engine.py) | `RenderEngine.render_clip`: layout, subtítulos, export y subida de un clip |
| [services/subtitle_engine.py](../../back/apps/videos/services/subtitle_engine.py) | `SubtitleEngine`: los subtítulos como clips de MoviePy, dibujados con Pillow |
| [services/watermark.py](../../back/apps/videos/services/watermark.py) | La marca de agua de los planes con `has_watermark`: la decide el servidor al renderizar |
| [services/render_pricing.py](../../back/apps/videos/services/render_pricing.py) | Cuánto cuesta un render y un proyecto nuevo (`price_new_project`), en un solo lugar ([01](01-creacion-de-proyecto.md#precio)) |
| [services/project_summary.py](../../back/apps/videos/services/project_summary.py) | Lo que el proyecto le cuenta a la web: `eta_seconds`, `retry_state` y `rerender_clips` / `rerender_scope` (qué renderiza un `rerender`) |
| [services/segments.py](../../back/apps/videos/services/segments.py) | Validación de los segmentos aprobados de la revisión |
| [services/clip_preview.py](../../back/apps/videos/services/clip_preview.py) | La vista previa gratis de un clip (360p, temporal), su vencimiento y su limpieza |
| [services/clip_media.py](../../back/apps/videos/services/clip_media.py) | `preview_url` y `thumbnail_url` del clip renderizado ([06](06-render-caras-y-hablante.md#ver-el-clip-en-la-app-preview_url-y-thumbnail_url)) |
| [services/brand_kit_render.py](../../back/apps/videos/services/brand_kit_render.py) | Lo que el render aplica del brand kit del proyecto: fuente y colores de los subtítulos, y el logo. Nunca rompe un render ([06](06-render-caras-y-hablante.md#el-brand-kit-en-el-render)) |
| [services/brand_kit_service.py](../../back/apps/videos/services/brand_kit_service.py) | Reglas del brand kit que tocan más de una fila o sus archivos: default único y duplicar ([01](01-creacion-de-proyecto.md#brand-kits-default-único-y-duplicar)) |
| [services/fast_composite.py](../../back/apps/videos/services/fast_composite.py) | `for_encoding` y `accelerate`: los subtítulos, la marca de agua y los paneles se componen solo donde cambian el cuadro, con los mismos píxeles que MoviePy |
| [services/layouts/](../../back/apps/videos/services/layouts/__init__.py) | `get_layout_strategy` y `LAYOUT_REGISTRY`, once layouts: `fill`, `fit`, `blurred`, `split`, `pip`, `versus`, `active`, `reaction`, `cinematic`, `podcast` y `trending`. Un nombre desconocido usa `fill` |
| [services/layouts/camera.py](../../back/apps/videos/services/layouts/camera.py) | `ManualCamera`, `preset_region` y `manual_box`: qué región de la fuente muestra la cámara en `split` y `versus`. Funciones puras |
| [services/face_tracker.py](../../back/apps/videos/services/face_tracker.py) | `FaceTracker`: detección con MediaPipe, `track_faces` y `generate_path` |
| [services/face_tracking.py](../../back/apps/videos/services/face_tracking.py) | `IoUTracker` y `FaceTracks`: une detecciones en tracks con id estable. `sampling_fps` por estilo |
| [services/tracking_utils.py](../../back/apps/videos/services/tracking_utils.py) | `TrackingPoint`, `TrackingPath`, suavizado (`MovingAverageSmoothing`, `EMASmoothing`) e `interpolate_gaps` |
| [services/speaker_engine.py](../../back/apps/videos/services/speaker_engine.py) | `SpeakerTrackingEngine`: quién habla, con energía del audio y movimiento de boca, sin pyannote |
| [services/scheduled_posts.py](../../back/apps/videos/services/scheduled_posts.py) | Las escrituras de la API de publicaciones: crear, editar, cancelar, reintentar y regenerar el texto, sin llamar a ninguna red ([05](05-seo-y-publicacion.md#flujo-la-api-de-publicaciones)) |
| [services/publishing.py](../../back/apps/videos/services/publishing.py) | `PublishingEngine`: prepara el archivo y publica por la API directa de una red. Solo corre con una cuenta directa conectada ([runbook](../runbooks/publicacion-directa.md)) |
| [services/pipeline_metrics.py](../../back/apps/videos/services/pipeline_metrics.py) | Duración por etapa, proyectos por estado y fallas por código, para `manage.py pipeline_metrics` y `GET ops/pipeline-metrics/` ([07](07-capacidad-costos-y-operacion.md#operación-métricas-logs-y-alertas)) |
| [signals.py](../../back/apps/videos/signals.py) | `generate_seo_for_new_post` (post_save de `ScheduledPost`), `queue_post_seo`, `seo_requested` |
| [checks.py](../../back/apps/videos/checks.py) | `check_ai_configuration`: chequeo de arranque `videos.E001` a `videos.E006` |
| [management/commands/export_ai_pilot_metrics.py](../../back/apps/videos/management/commands/export_ai_pilot_metrics.py) | Export de métricas del piloto en CSV o JSONL, sin texto del usuario |
| [management/commands/compare_selection.py](../../back/apps/videos/management/commands/compare_selection.py) | Selección de antes y selección v2 lado a lado sobre proyectos que ya existen, sin escribir en ellos ni cobrar |
| [management/commands/evaluate_ai_transcription.py](../../back/apps/videos/management/commands/evaluate_ai_transcription.py) | WER y error de timestamps contra referencias humanas |
| [management/commands/recover_stuck_renders.py](../../back/apps/videos/management/commands/recover_stuck_renders.py), [settle_stale_reservations.py](../../back/apps/videos/management/commands/settle_stale_reservations.py) | Renders trabados y reservas que quedaron `RESERVED`: reportan y, con `--apply`, arreglan ([07](07-capacidad-costos-y-operacion.md#operación-renders-trabados)) |
| [management/commands/pipeline_metrics.py](../../back/apps/videos/management/commands/pipeline_metrics.py) | Métricas del pipeline por consola (`--hours`, `--json`) |
| [management/commands/seed_demo.py](../../back/apps/videos/management/commands/seed_demo.py), [render_layout_samples.py](../../back/apps/videos/management/commands/render_layout_samples.py) | La cuenta de la demo ([runbook](../runbooks/demo.md)) y una muestra de cada layout para mirarla |
| [models.py](../../back/apps/videos/models.py) | `VideoProject` (campos `pipeline_*`), `VideoClip`, `ClipPreview`, `BrandKit`, `AIUsageRecord`, `ModerationOverride`, `ScheduledPost`, `PostIdempotencyKey` |
| [apps/core/security.py](../../back/apps/core/security.py) | `AI_Security_Shield`: `check_content_safety` (moderación) e `isolate_user_input` (aislamiento contra prompt injection) |

## Flujo: ciclo de vida de un video

El camino feliz con `auto_render_bypass=False` (el usuario aprueba los segmentos). Con `auto_render_bypass=True` la ingesta salta la aprobación y encola un `render_clip_task` por clip en la cola `render` (ver [06](06-render-caras-y-hablante.md)).

```mermaid
sequenceDiagram
    autonumber
    participant U as Usuario
    participant API as API (DRF)
    participant W as Worker celery
    participant VK as Valkey
    participant GQ as Groq Whisper
    participant OM as OpenAI Moderation
    participant LLM as LLM (LiteLLM)
    participant ST as R2
    participant AY as Proveedor de publicación

    U->>API: POST api/v1/projects (archivo, URL o from-prompt)
    API->>API: validate_upload, PricingEngine y reserva de tokens
    API->>VK: encola process_initial_ingestion
    W->>VK: toma project_lock
    opt el proyecto trae prompt
        W->>LLM: PromptParser, resultado en metadata.pte
    end
    W->>ST: sube original y proxy (audio_extracted)
    W->>VK: reserva capacidad de Groq
    W->>GQ: transcribe por chunks (transcribed)
    W->>OM: modera título, criterio y transcript (moderated)
    W->>VK: reserva capacidad del LLM
    W->>LLM: selecciona clips, primario y fallback (clips_selected)
    W-->>U: clips DRAFT, proyecto en awaiting_approval
    U->>API: POST projects/id/approve-paper-edit
    API->>VK: un clip por segmento y un render_clip_task por clip
    W->>W: recorte, layout con FaceTracker (y SpeakerTrackingEngine en active), subtítulos
    W->>ST: sube cada clip (status completed o partial)
    U->>API: POST scheduled-posts (una publicación o un lote)
    Note over API,W: la señal del ScheduledPost encola process_video_seo si el proyecto pagó SEO
    W->>OM: modera título y transcript del clip
    W->>LLM: caption y hashtags del post
    W->>OM: modera el caption generado
    W->>AY: upload_to_social_network en publish_at
```

1. La API valida el archivo (tipo real y ffprobe), calcula el costo con `PricingEngine`, reserva tokens del wallet y guarda `metadata['reservation_id']`. Ver [01](01-creacion-de-proyecto.md).
2. `process_initial_ingestion` toma el lock del proyecto y recorre las etapas. Cada etapa persiste su resultado antes de avanzar, así un reintento retoma donde quedó y no repite llamadas pagas. Ver [02](02-pipeline-de-ingesta.md).
3. Si el proyecto se creó con `from-prompt`, el prompt se parsea al empezar la ingesta, no en el request. Ver [04](04-prompt-to-edit.md).
4. Transcripción, moderación y selección están en [03](03-transcripcion-moderacion-seleccion.md). Antes de cada llamada a Groq o al LLM se reserva capacidad (paso 7 y 10 del diagrama) si `AI_CAPACITY_ENABLED=True`. Ver [07](07-capacidad-costos-y-operacion.md).
5. Al aprobar, la API reserva el costo del render y convierte cada segmento aprobado en un clip: actualiza el clip sugerido que nombra, crea los nuevos y borra los sugeridos que no se aprobaron. Encola un `render_clip_task` por clip, que aplica el layout del proyecto (seguimiento de caras, hablante activo) y sube el resultado; la reserva se cobra por los segundos entregados. Ver [02](02-pipeline-de-ingesta.md#aprobación-de-la-revisión-approve-paper-edit) y [06](06-render-caras-y-hablante.md).
6. Las publicaciones se crean con `POST api/v1/scheduled-posts/` (una o en lote, [05](05-seo-y-publicacion.md#flujo-la-api-de-publicaciones)), sobre las redes que el espacio conectó en `social-accounts/` ([05](05-seo-y-publicacion.md#flujo-conectar-redes)). Al crearse, `generate_seo_for_new_post` encola `process_video_seo` si el proyecto pidió SEO (`metadata['use_seo']`) y el plan lo incluye. La publicación corre en `upload_to_social_network`, por el proveedor del perfil del espacio; ningún endpoint llama a la red. Ver [05](05-seo-y-publicacion.md).
7. Con el proyecto terminado, el usuario puede pedir y pagar otro render (un clip, un reintento o todos con otro formato y estilo), detener el que está en curso, ver una vista previa gratis y descargar los clips. Ver [06](06-render-caras-y-hablante.md#renders-que-pide-el-usuario).

## Errores, reintentos y casos borde

Resumen. Cada documento tiene su tabla completa.

| Situación | Qué pasa | Dónde |
|-----------|----------|-------|
| El broker no toma la ingesta al crear | 503 al cliente, proyecto `failed` con `IngestionNotQueued` y la reserva de tokens devuelta | [01](01-creacion-de-proyecto.md) |
| Una ingesta no avanza (su mensaje se perdió o su worker murió) | `recover_stuck_renders` la re-encola con una cadena nueva; si tampoco así avanza, `failed` con `IngestionStuck` y la reserva devuelta. Una copia vieja del mensaje no corre nada | [02](02-pipeline-de-ingesta.md#flujo-ingestas-que-no-avanzan) |
| Error reintentable de proveedor o infraestructura | Backoff exponencial con jitter, hasta `PIPELINE_MAX_RETRIES` (3); cada reintento se muestra en la pantalla del proyecto | [02](02-pipeline-de-ingesta.md) |
| Error no reintentable o reintentos agotados | Proyecto `failed` con `pipeline_error_code`. Si no tiene clips, se devuelve la reserva de tokens | [02](02-pipeline-de-ingesta.md) |
| Moderación bloquea el contenido | `UnsafeContentError`, proyecto `failed` y reembolso. Un `ModerationOverride` lo libera | [03](03-transcripcion-moderacion-seleccion.md) |
| No hay capacidad en un bucket | Etapa en `pending_capacity` y la tarea se re-encola. Pasado `AI_CAPACITY_MAX_WAIT_SECONDS`, `CapacityTimeoutError` | [07](07-capacidad-costos-y-operacion.md) |
| Otro worker tiene el proyecto | `ProjectLockedError`: se re-encola con su propio contador (`lock_retries`) | [02](02-pipeline-de-ingesta.md) |
| El parser de prompts falla | El proyecto sigue con su configuración (`metadata['pte']['status']='failed'`) | [04](04-prompt-to-edit.md) |
| Falla la metadata social | El post queda `FAILED` con un código estático en `error_log` | [05](05-seo-y-publicacion.md) |
| MediaPipe no está o no ve caras | El layout usa el recorte centrado | [06](06-render-caras-y-hablante.md) |

## Datos que escribe

| Dónde | Qué | Detalle |
|-------|-----|---------|
| `VideoProject.pipeline_stage`, `pipeline_stage_status`, `pipeline_attempts`, `pipeline_error_code` | Progreso y fallos de la ingesta | [02](02-pipeline-de-ingesta.md) |
| `VideoProject.metadata` | `reservation_id`, `duration`, `full_text`, `transcription_usage`, `moderation`, `selection_usage`, `selection_reasoning_effort`, `pte`, `capacity_wait`, `capacity_waited_s` | Cada documento lista las suyas |
| `VideoProject.transcript_data`, `VideoClip` | Transcript por palabra y clips sugeridos (`DRAFT`) | [03](03-transcripcion-moderacion-seleccion.md) |
| `ClipPreview` | La vista previa gratis de un clip, con su vencimiento | [06](06-render-caras-y-hablante.md#vista-previa-de-un-clip) |
| `SocialProfile` (`apps.integrations`) | El perfil del espacio en su proveedor de publicación | [05](05-seo-y-publicacion.md#capa-de-proveedores) |
| `AIUsageRecord` | Una fila por intento de llamada paga: etapas `prompt_parse`, `transcription`, `selection`, `seo` | [07](07-capacidad-costos-y-operacion.md) |
| `ScheduledPost.generated_caption`, `generated_hashtags`, `error_log`, `post_url`, `external_id` | Metadata social, fallos de SEO y de publicación, y lo que dejó el proveedor | [05](05-seo-y-publicacion.md) |
| Logs | Eventos con nombre estable (`pipeline.*`, `capacity.*`, `seo.*`, ...), sin texto del usuario | [07](07-capacidad-costos-y-operacion.md#operación-eventos-de-log) |

## Configuración

Los interruptores principales. La referencia completa está en [07](07-capacidad-costos-y-operacion.md#configuración).

| Setting | Default | Efecto |
|---------|---------|--------|
| `AI_CORE_V2_ENABLED` | `False` | Switch maestro. `False` manda todo a legacy |
| `AI_CORE_V2_ALLOWLIST` | `[]` | Ids de usuario con V2 mientras el switch está prendido. Vacía = todos |
| `TRANSCRIPTION_BACKEND` | `groq` | Backend de transcripción con V2: `groq` o `local` |
| `AI_DEFAULT_LLM_MODEL` / `AI_FALLBACK_LLM_MODEL` | `gemini/gemini-3.8-flash` / `gemini/gemini-3.5-flash-lite` | Modelos de selección, Prompt-to-Edit y SEO |
| `AI_CAPACITY_ENABLED` | `False` | Activa los buckets de capacidad |
| `REDIS_URL` | `redis://redis:6379/0` | Broker, locks y buckets |
| `USE_R2` | `False` | R2 o disco local |
| `SOCIAL_PROVIDER` | `ayrshare` | Proveedor de publicación de los perfiles nuevos: `ayrshare` o `upload_post` |
| `RENDER_FAST_COMPOSITE` | `True` | Composición rápida del render, con los mismos píxeles ([06](06-render-caras-y-hablante.md#cuánto-tarda-un-render)) |
| `RENDER_FFMPEG_PRESET` / `RENDER_FFMPEG_CRF` | vacíos (`medium` y 23) | Preset y CRF de x264 del render |

## Glosario

| Término | Significado |
|---------|-------------|
| V2 (AI Core V2) | Camino nuevo: Groq para transcribir y LiteLLM para seleccionar. Se decide por proyecto con `v2_enabled_for` |
| Legacy | Camino anterior: Whisper local (`openai-whisper`) y el selector de una sola llamada `GeminiFlashStrategy`. Queda como kill switch |
| `pipeline_version` | `v2` o `legacy` en cada `AIUsageRecord`: el camino que corrió de verdad |
| Etapa | Valor de `VideoProject.pipeline_stage`: la última etapa terminada (`uploaded`, `audio_extracted`, `transcribed`, `moderated`, `clips_selected`, `render_dispatched`, `completed`, `partial`, `failed`). No es `status`, que es lo que ve el usuario |
| Estado de etapa | `pipeline_stage_status`: JSON con un `StageStatus` por etapa (`pending`, `running`, `completed`, `failed`, `pending_capacity`) |
| `pending_capacity` | La etapa espera capacidad del proveedor. No es un fallo ni suma a `pipeline_attempts` |
| Reserva de tokens | Saldo del wallet reservado al crear el proyecto (`Transaction` en `RESERVED`, `metadata['reservation_id']`). Se devuelve si el proyecto termina `failed` sin clips |
| Reserva de capacidad | Lo que `CapacityGate.reserve` descuenta de los buckets antes de una llamada. Se ajusta después con `settle`. No tiene relación con el wallet |
| Bucket | Token bucket en Valkey por modelo, recurso (`audio_seconds`, `tokens`, `requests`) y ventana (`minute`, `hour`, `day`) |
| `AIUsageRecord` | Una fila por intento de llamada a un proveedor, insert-only, con tokens, latencia y costo estimado |
| Allowlist | `AI_CORE_V2_ALLOWLIST`: ids de `VideoProject.uploaded_by` que reciben V2 |
| PTE (Prompt-to-Edit) | Crear un proyecto con un prompt en lenguaje natural que se traduce a la configuración del proyecto |
| Paper edit | Revisión de los clips sugeridos y aprobación de segmentos (`approve-paper-edit`): cada segmento aprobado es un clip que se renderiza con `render_clip_task`. Las aprobaciones de antes se renderizaban con `render_video_segments` en una sola exportación |
| `auto_render_bypass` | El proyecto salta la aprobación y renderiza cada clip apenas termina la selección |
| Primario / fallback | `AI_DEFAULT_LLM_MODEL` y `AI_FALLBACK_LLM_MODEL`. El fallback se intenta una vez si falla el primario. `role` en `AIUsageRecord` |
| Re-despacho | Volver a encolar `process_initial_ingestion` para un proyecto `failed`: retoma desde la última etapa completada |
| `ModerationOverride` | Registro de auditoría con el que un admin libera un proyecto bloqueado por moderación |
| `PRICING_VERSION` | Fecha de la tabla de precios con la que se calculó cada costo |
| G0, G1, G2, G3 | Gates del piloto. Ver el [runbook](../runbooks/ai-core-pilot-runbook.md#52-gates) |

## Índice de documentos

| Documento | Contenido |
|-----------|-----------|
| [README.md](README.md) | Este documento: arquitectura, componentes, mapa de módulos y glosario |
| [01-creacion-de-proyecto.md](01-creacion-de-proyecto.md) | Creación por archivo, URL o prompt, validación de la subida, precio y reserva de tokens con sus reembolsos |
| [02-pipeline-de-ingesta.md](02-pipeline-de-ingesta.md) | `process_initial_ingestion`: lock, etapas y estados, reintentos, espera de capacidad, fallo final, límites de tiempo, decisión V2 o legacy |
| [03-transcripcion-moderacion-seleccion.md](03-transcripcion-moderacion-seleccion.md) | Transcripción con Groq por chunks, moderación por bloques y override, selección de clips con primario y fallback |
| [04-prompt-to-edit.md](04-prompt-to-edit.md) | Endpoint `from-prompt`, `PromptParser`, `ConfigValidator`, reintentos y capacidad del parser, `metadata['pte']` |
| [05-seo-y-publicacion.md](05-seo-y-publicacion.md) | `ScheduledPost` y sus estados, la API de publicaciones (`scheduled-posts/`), conectar redes (`social-accounts/`), `process_video_seo` con moderación de entrada y salida, publicación, formatos y duración por red, la capa de proveedores (Ayrshare y Upload-Post) y sus códigos de error |
| [06-render-caras-y-hablante.md](06-render-caras-y-hablante.md) | Render por clip y paper edit, renders que pide el usuario (un clip, reintento, todo de nuevo con otro formato y estilo), detener un render, el brand kit en el render (fuente, colores y logo, sin cambiar el precio), vista previa gratis, layouts, seguimiento de caras, detección de quién habla, resolución, cuánto tarda un render (composición rápida y preset de x264), descargas |
| [07-capacidad-costos-y-operacion.md](07-capacidad-costos-y-operacion.md) | Buckets de capacidad, `AIUsageRecord` y precios, export del piloto, allowlist, chequeo de arranque, cache compartida, configuración completa y logs. Operación: métricas y alertas, reservas `RESERVED`, detener un render, renders trabados, planes y compras, cuentas y notificaciones |

En camino (no unido a `dev` al 2026-11-29, sin documentar acá): el zoom guiado (#231), el layout automático (#232) y la selección v2 (#236).

## Referencias

- [ADR-001: selección de proveedor LLM](../adrs/001-llm-provider-selection.md)
- [ADR-008: transcripción remota con Groq Whisper](../adrs/008-groq-whisper-migration.md)
- [ADR-011: moderación de contenido](../adrs/011-content-moderation.md)
- [ADR-012: perfiles de modelos y capacidad](../adrs/012-model-profiles-and-capacity.md)
- [ADR-013: metadata social con IA](../adrs/013-ai-social-metadata.md)
- [ADR-014: detección de quién habla](../adrs/014-speaker-detection.md)
- [ADR-003: stack de rendering](../adrs/003-rendering-stack.md)
- [ADR-005: publicación social](../adrs/005-social-publishing-strategy.md)
- [Runbook del piloto de AI Core V2](../runbooks/ai-core-pilot-runbook.md)
- [Runbook de la demo](../runbooks/demo.md) y [de la demo en la nube](../runbooks/demo-en-la-nube.md)
- [Runbook de redes sociales de prueba](../runbooks/redes-sociales-prueba.md)
- [Índice de ADRs](../adrs/README.md)
