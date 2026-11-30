# Render, caras y hablante

Este documento cubre cómo se renderiza un clip: el recorte al formato y la resolución pedidos, el layout, el seguimiento de caras (face tracking v2, CORE-01) y la detección de quién habla para el layout `active` (CORE-02, [ADR-014](../adrs/014-speaker-detection.md)). El render de clips corre en la cola `render` cuando la ingesta termina con `auto_render_bypass` o en un video completo, y cuando el usuario aprueba la revisión con `approve-paper-edit`: cada segmento aprobado es un clip ([ver 02-pipeline-de-ingesta](02-pipeline-de-ingesta.md#aprobación-de-la-revisión-approve-paper-edit)). Con el proyecto terminado, el usuario puede pedir y pagar otro render: un clip desde su editor, el reintento de un clip fallido o todos los clips con otro estilo ([renders que pide el usuario](#renders-que-pide-el-usuario)). El render del paper edit en una sola exportación (`render_video_segments`) solo queda para las aprobaciones anteriores a ese cambio que seguían en curso al desplegar. El stack (MoviePy 2 + FFmpeg) está decidido en [ADR-003](../adrs/003-rendering-stack.md). Ninguna de estas etapas llama a un proveedor de IA externo: los subtítulos salen de la transcripción que ya hizo la ingesta.

## Componentes

| Componente | Archivo | Rol |
|------------|---------|-----|
| `render_clip_task`, `ClipRenderTask`, `_claim_clip_for_render`, `_release_clip_claim`, `_fail_owned_clip`, `_fail_unclaimed_clip` | [tasks/render.py](../../back/apps/videos/tasks/render.py) | Tarea por clip: claim con CAS y dueño (`render_claim_token`), tope de renders que no terminaron, render, limpieza de la clave vieja en R2, cierre del fan-out. |
| `finalize_project_render` | [tasks/render.py](../../back/apps/videos/tasks/render.py) | Cierra el proyecto (`COMPLETED` o `PARTIAL`) cuando todos los clips terminaron. |
| `ClipDetailView`, `ClipRenderView`, `ClipRetryView`, `ProjectRerenderView`, `_start_paid_render` | [views_clips.py](../../back/apps/videos/views_clips.py) | API del clip (leer, cambiar título y recorte, borrar) y los renders que pide el usuario con el proyecto terminado: reservan, vuelven el proyecto a `render_dispatched` y encolan (`CLIP_RENDER`). |
| `render_queued_rule` | [tasks/ingestion.py](../../back/apps/videos/tasks/ingestion.py) | Qué clips `draft` de un proyecto esperan a un worker, con la regla de `_whole_video_render_allowed`: da `render_queued` del clip en la API y el `clip_rendering` de un reintento repetido. |
| `render_queued_rules` | [tasks/ingestion.py](../../back/apps/videos/tasks/ingestion.py) | La misma regla para varios proyectos a la vez (una página de la lista), con una sola consulta de reservas. |
| `render_video_segments`, `_resolve_approved_segments` | [tasks/render.py](../../back/apps/videos/tasks/render.py) | Render del paper edit de antes: corta y concatena los segmentos aprobados. Solo aprobaciones sin `render_clip_ids`. |
| `recover_stuck_renders`, `recover_stuck_renders_now` | [tasks/render_recovery.py](../../back/apps/videos/tasks/render_recovery.py) | Paper edits de antes cuya reserva del render quedó `RESERVED` sin nada que los traiga de vuelta: los re-encola, cobra los entregados o, si perdieron su worker demasiadas veces, los falla con reembolso. También los clips trabados de una revisión aprobada o un render automático (`decide_clips`): los re-encola, con el derecho a tomar los que quedaron `RENDERING`. También el comando [recover_stuck_renders](../../back/apps/videos/management/commands/recover_stuck_renders.py). |
| `RenderEngine.render_clip`, `_get_target_resolution` | [services/render_engine.py](../../back/apps/videos/services/render_engine.py) | Subclip, layout, subtítulos, escritura, quitar silencios, subida y guardado `COMPLETED` solo si la entrega sigue siendo dueña del clip. |
| `SubtitleEngine`, `fit_subtitle` | [services/subtitle_engine.py](../../back/apps/videos/services/subtitle_engine.py) | Los subtítulos del clip: corte en líneas, tamaño de la fuente y posición del bloque dentro del cuadro y sus márgenes. |
| `subtitle_look`, `kit_font`, `apply_brand_logo`, `logo_box`, `logo_corner` | [services/brand_kit_render.py](../../back/apps/videos/services/brand_kit_render.py) | Lo que el render aplica del brand kit del proyecto: fuente y colores de los subtítulos, y el logo. |
| `get_layout_strategy`, `LAYOUT_REGISTRY` | [services/layouts/\_\_init\_\_.py](../../back/apps/videos/services/layouts/__init__.py) | Elige la clase de layout por `render_layout`. |
| `BaseLayout` | [layouts/interface.py](../../back/apps/videos/services/layouts/interface.py) | Parámetros comunes, `editing_style` y `tracking_fps`. |
| `FillLayout`, `FitLayout` | [layouts/standard.py](../../back/apps/videos/services/layouts/standard.py) | Recorte con seguimiento de cara, y letterbox. |
| `GamingLayout`, `camera_size`, `static_box`, `tracked_box` | [layouts/gaming.py](../../back/apps/videos/services/layouts/gaming.py) | Cámara arriba y gameplay abajo. |
| `ManualCamera`, `preset_region`, `manual_box`, `fit_size`, `place` | [layouts/camera.py](../../back/apps/videos/services/layouts/camera.py) | Qué región de la fuente muestra la cámara en `split` y `versus`. Python puro. |
| `BlurredLayout` | [layouts/blur_pip.py](../../back/apps/videos/services/layouts/blur_pip.py) | Fondo desenfocado y primer plano nítido. |
| `VersusLayout`, `versus_size`, `versus_boxes`, `pane_size`, `ActiveSpeakerLayout` | [layouts/pro.py](../../back/apps/videos/services/layouts/pro.py) | Dos mitades, y cámara que sigue a quien habla. |
| `AutoLayout`, `ScreenFaceLayout`, `detect_scenes`, `classify_scene`, `choose_layout`, `auto_layout_enabled` | [services/layout_auto/](../../back/apps/videos/services/layout_auto/__init__.py) | Layout `auto`: parte el clip en escenas, las clasifica en la máquina y arma cada una con un layout existente ([diseño automático por escena](#flujo-diseño-automático-por-escena-layout-auto)). |
| `get_face_detector`, `_SharedDetector`, `FaceTracker` | [services/face_tracker.py](../../back/apps/videos/services/face_tracker.py) | Detector MediaPipe compartido por proceso, muestreo del clip, camino de encuadre. |
| `Detection`, `FaceTrack`, `IoUTracker`, `FaceTracks`, `sampling_fps` | [services/face_tracking.py](../../back/apps/videos/services/face_tracking.py) | Asociación de caras en el tiempo con ids estables y elección de la cara a encuadrar. Python puro. |
| `EMASmoothing`, `interpolate_gaps`, `TrackingPath` | [services/tracking_utils.py](../../back/apps/videos/services/tracking_utils.py) | Suavizado sin retraso, relleno de huecos e interpolación por frame. |
| `speech_activity`, `mouth_activity`, `SpeakerTrackingEngine`, `speaker_at` | [services/speaker_engine.py](../../back/apps/videos/services/speaker_engine.py) | Voz por energía, movimiento de boca por cara y timeline de turnos. |
| `for_encoding`, `accelerate` | [services/fast_composite.py](../../back/apps/videos/services/fast_composite.py) | Compone los subtítulos, la marca de agua y los paneles de un layout solo donde cambian el cuadro, con los mismos píxeles que MoviePy. |
| `render_encode_options` | [utils/moviepy_utils.py](../../back/apps/videos/utils/moviepy_utils.py) | El preset y la calidad (CRF) de x264 del render, desde los settings. |

## Flujo: render de un clip

```mermaid
sequenceDiagram
    participant ING as Ingesta o aprobación
    participant T as render_clip_task
    participant DB as PostgreSQL
    participant RE as RenderEngine
    participant L as Layout
    participant FT as FaceTracker
    participant SP as SpeakerTrackingEngine
    participant R2 as Cloudflare R2

    ING->>T: delay(clip_id) en la cola render, después del commit
    T->>DB: lee el VideoClip
    alt COMPLETED con s3_object_key
        T->>DB: finalize_project_render y termina
    else hay que renderizar
        T->>DB: _claim_clip_for_render, DRAFT a RENDERING con un render_claim_token nuevo
        Note over T,DB: si otra entrega ya lo tomó, termina sin renderizar
        T->>RE: render_clip(clip_id, claim_token)
        RE->>RE: subclipped y _get_target_resolution
        RE->>L: get_layout_strategy(render_layout).apply(clip)
        opt use_facetracking o layout active
            L->>FT: generate_path o track_faces a tracking_fps
            FT-->>L: TrackingPath o FaceTracks
        end
        opt layout active con caras
            L->>SP: timeline(clip, faces)
            SP-->>L: turnos (inicio, fin, face_id)
            L->>L: faces.path_following(speaker_at(timeline))
        end
        L-->>RE: clip encuadrado al tamaño final
        RE->>RE: subtítulos, write_videofile y remove_silences opcional
        RE->>R2: upload_video
        RE->>R2: make_clip_thumbnail (un cuadro con ffmpeg, si sale)
        alt el clip sigue RENDERING con su token
            RE->>DB: s3_object_key, su recorte, thumbnail_object_key y COMPLETED, sin token
            T->>R2: delete_object de la clave y la miniatura anteriores si cambiaron
        else una re-entrega lo tomó
            RE->>R2: delete_object de lo que subió
        end
        T->>DB: finalize_project_render
        Note over T,DB: error transitorio con intentos pendientes: _release_clip_claim (RENDERING a DRAFT, solo con su token) y self.retry con backoff
    end
```

1. **Encolado.** `_stage_dispatch_render` encola un `render_clip_task` por clip `DRAFT` con `transaction.on_commit`, y la aprobación de la revisión uno por clip aprobado (`_queue_clip_renders`, también después del commit); `_resume_render_dispatch` vuelve a encolar los que quedaron `DRAFT`. `CELERY_TASK_ROUTES` manda la tarea a la cola `render`, así un render pesado no bloquea la ingesta; el worker consume `-Q celery,render`.
2. **Entrega segura.** La tarea usa `acks_late=True` y `reject_on_worker_lost=True`: si el worker muere a mitad del render (por ejemplo, OOM en MoviePy), el broker re-entrega el mensaje en lugar de perder el clip.
3. **Idempotencia.** Un clip `COMPLETED` con `s3_object_key` no se vuelve a renderizar: solo se llama a `finalize_project_render`.
4. **Claim.** `_claim_clip_for_render` hace un compare-and-set `DRAFT` → `RENDERING` con el lock de la fila. Solo una entrega gana; la otra termina con `"Clip <id> already claimed"`. Un clip `FAILED` nunca se reclama: falló del todo y su parte de la reserva ya se liquidó, así que un mensaje duplicado o tardío lo volvería a renderizar (y a cobrar). Ningún camino encola uno a propósito: el despacho, el re-despacho y `recover_stuck_renders` encolan clips `DRAFT` (y `RENDERING` con derecho a tomarlos). Un render que pide el usuario sobre un clip fallido o ya entregado (`clips/:id/retry/`, `clips/:id/render/`, `projects/:id/rerender/`) reserva su render y vuelve el clip a `DRAFT` antes de encolarlo ([renders que pide el usuario](#renders-que-pide-el-usuario)). Un mensaje re-entregado (`delivery_info['redelivered']`), o el reintento de uno que falló antes del claim (header `render_takeover`), puede tomar además el clip si sigue `RENDERING` con el dueño que encontró cuando volvió: su worker pudo morir y nadie más lo terminaría. La entrega que gana escribe un `render_claim_token` nuevo (un uuid por claim) y suma un render empezado. Ver [dueño del claim](#dueño-del-claim-y-renders-que-no-terminan).
5. **Fuente y tamaño.** `RenderEngine.render_clip` abre el archivo local `project.source_file.path`, lo corta con `subclipped(start_time, end_time)` y calcula el tamaño con `_get_target_resolution(aspect_ratio, metadata['render_resolution'])` (ver [resolución](#flujo-resolución-y-formato-de-salida)).
6. **Layout.** `get_layout_strategy` recibe `render_layout`, el tamaño, `use_facetracking`, `gameplay_position`, `camera_selection_position`, las coordenadas manuales y `editing_style`, y devuelve una instancia que aplica el encuadre (ver [layouts](#flujo-layouts)).
7. **Subtítulos** (`add_subtitles`). Se dibujan con la fuente y los colores del brand kit del proyecto, si tiene uno, y encima va su logo ([brand kit](#el-brand-kit-en-el-render)). Con `transcript_data` usa los ítems que caen en el clip (`_slice_segments`) agrupados con `TranscriptionEngine.group_words(..., max_words=subtitle_words_per_segment)`. Sin transcripción guardada, el clip se renderiza sin subtítulos y se loguea `render.subtitles_skipped`. No se vuelve a transcribir: esa llamada iba al proveedor sin reserva de capacidad ni filas de `AIUsageRecord`, y todo proyecto del pipeline se transcribe antes de tener clips. `subtitle_with_emojis` existe en el modelo, en la API y en `ProjectConfig`, pero el render no lo lee: los emojis no están en el MVP (C1 ofrece tamaño, posición, color y palabras por línea).
   - **Dónde entra cada subtítulo** (`SubtitleEngine.generate_subtitle_clips`, `fit_subtitle`). El tamaño de la fuente es un porcentaje del alto (`small` 4 %, `medium` 6 %, `large` 9 %) y el bloque empieza en la posición elegida (`top` 20 %, `center` 50 %, `bottom` 85 %), nunca más abajo de `MAX_TOP_RATIO` (70 %). El texto se corta en líneas por los espacios, nunca dentro de una palabra, en una caja de `SAFE_WIDTH_RATIO` (85 %) del ancho: queda un margen de 7,5 % a cada lado. Solo si una palabra no entra en la caja, o las líneas no entran entre el comienzo del bloque y `SAFE_BOTTOM_RATIO` (95 %) del alto, la fuente se achica al tamaño más grande con el que entran. Ese tamaño se busca por bisección (`layout_at` en cada tamaño probado): bajar de a 1 px volvía a cortar todas las palabras en cada paso, y un video completo con segmentos de decenas de palabras tardaba el triple (revisión del PR #214). Un texto que ya entraba sale como antes. Si igual el bloque terminara más abajo del 95 %, sube, nunca por encima de `SAFE_TOP_RATIO` (5 %). Una palabra que no entra ni con la fuente mínima (`MIN_FONT_RATIO`, 1,2 % del alto y al menos 8 px) se parte: no pasa con palabras reales.
   - El alto de la imagen del subtítulo es el del bloque entero (del ascenso de la fuente en la primera línea al descenso en la última), y el texto se dibuja desde arriba. `TextClip` lo medía con las letras dibujadas, más corto, y la última línea perdía la parte de abajo (una «y» sin su cola). El `TextClip` se arma con `method='label'` y los dos lados de la imagen: dibuja lo mismo que `caption` sin volver a cortar el texto, que medía el texto entero una vez por letra.
   - Lo encontró el ensayo 8: en 9:16 a 720p (406×720), los subtítulos grandes del preset «Podcast» salían cortados a los costados («video, toda», «subtitles. T»: `TextClip` cortaba las palabras largas por la mitad y dibujaba líneas más anchas que su caja) y un subtítulo de tres líneas se salía por abajo.
8. **Escritura.** `write_videofile` con `RENDER_CODEC` (`libx264`), `RENDER_AUDIO_CODEC` (`aac`), `RENDER_FPS` (24), 4 hilos (`RENDER_THREADS`) y el preset y los parámetros de FFmpeg de `render_encode_options`: sin settings, `medium` y `FFMPEG_PARAMS` (`-pix_fmt yuv420p`), con la calidad constante por defecto de x264 (CRF 23). El clip pasa antes por `for_encoding`: ver [Cuánto tarda un render](#cuánto-tarda-un-render). Con `remove_silences`, `RenderEngine._remove_silences` reemplaza el archivo por el clip sin sus pausas antes de subirlo: ver [Quitar silencios](#quitar-silencios).
9. **Subida.** `CloudflareR2Manager.upload_video` devuelve la clave (`videos/<user_id>/<project_id>/<uuid>.mp4`). El clip queda `COMPLETED` con esa clave solo si sigue `RENDERING` con el token de esta entrega; si no, no se guarda nada y se borra lo subido. En el mismo `UPDATE` guarda el recorte que leyó este render (`rendered_start_time`, `rendered_end_time`): publicar mira ese archivo, no un recorte guardado después ([05](05-seo-y-publicacion.md#flujo-la-api-de-publicaciones), punto 1). Guarda también el estilo que leyó (`rendered_style`, lo que da `VideoProject.render_style()`): ver [Estilo guardado sin renderizar](#estilo-guardado-sin-renderizar). Si había una clave anterior distinta, `render_clip_task` borra ese objeto de R2. El archivo temporal lleva un uuid en el nombre: dos copias del mismo clip en el mismo host no se pisan.
10. **Cierre del fan-out.** `finalize_project_render` toma el lock de fila del proyecto y solo actúa si está en `RENDER_DISPATCHED` y ningún clip sigue `DRAFT` o `RENDERING`: con algún clip `FAILED` pasa a `PARTIAL`, si no a `COMPLETED` (etapa y estado). En una revisión aprobada solo cuentan los clips de `render_clip_ids` y los de un render pedido después (`clip_render_clip_ids`). Mientras ese render sigue `reserved`, el cierre espera solo a sus clips: un `draft` que dejó un render anterior ya liquidado no lo deja abierto. Se llama después de cada clip; solo la llamada que ve terminar al último hace la transición. Registra `pipeline.render_finalized`. En un video completo (`single_edit`), cada llamada liquida además la reserva de creación según cómo terminó el proyecto (`_settle_whole_video_reservation`). Con "Renderizar sin revisar", una revisión aprobada o un render pedido después liquida la reserva que pagó los clips: cobra la parte de los segundos entregados (`_settle_clip_render_reservations`, ver [02](02-pipeline-de-ingesta.md)). Y `render_clip_task` no renderiza un clip pago (video completo, render automático, aprobación o render pedido después) si el proyecto ya no está en `RENDER_DISPATCHED` o su reserva ya no está `reserved` (`_whole_video_render_allowed`), ni un clip que su reserva no paga (fuera de `auto_render_clip_ids`, de `render_clip_ids` o de `clip_render_clip_ids`). Un video completo se renderiza con su reserva de creación o, una vez cobrada, solo con un render pedido después que lo pague. Decide la reserva que paga el clip: una que no lo paga (por ejemplo, un render automático liquidado) no lo bloquea.
11. **Reintentos.** Si algo falla, `RenderEngine.render_clip` deja el clip en `RENDERING`: la tarea tiene el claim y decide. Un error transitorio (`_is_retryable_render_error`) con intentos pendientes devuelve el claim (`_release_clip_claim`, `RENDERING` → `DRAFT`, solo con su token), registra `render.retrying` y llama a `self.retry` con el backoff del pipeline (`_retry_countdown`), hasta `RENDER_CLIP_MAX_RETRIES` (2) reintentos. Si una re-entrega le había tomado el clip, no lo devuelve ni reintenta (`render.claim_lost`): ese claim sigue vivo y un reintento lo renderizaría otra vez. El reintento toma el clip con el mismo CAS que cualquier entrega: si otra entrega lo tomó durante la espera, el reintento termina con `already claimed` y nadie lo renderiza dos veces. Mientras espera, el clip está `DRAFT`, así que `finalize_project_render` no cierra el proyecto. Un error determinista, o el último intento, propaga la excepción y `ClipRenderTask.on_failure` marca el clip `FAILED` si esta entrega todavía es su dueña (`_fail_owned_clip`) o, sin claim, si está `DRAFT` sin dueño (`_fail_unclaimed_clip`), y siempre llama a `finalize_project_render`: así un video completo cuyo render falló del todo llega a su reembolso. Las dos consultas de `_whole_video_render_allowed` (antes y después del claim) corren también en cada reintento, porque un reintento vuelve a reclamar el clip.
   - Transitorio es lo mismo que en la ingesta (`_is_retryable_pipeline_error`: errores de IA reintentables, timeout y conexión, base de datos, R2 con 5xx, 408, 429 o `SlowDown`, una subida fallida, broker), salvo un `OSError` genérico: así reporta MoviePy un archivo que no puede leer o un encode que falla, y renderizar de nuevo no lo arregla. Los errores de transporte de botocore con R2 (`ReadTimeoutError`, `ConnectTimeoutError`, `EndpointConnectionError`, `ConnectionClosedError`, `SSLError`, `ProxyConnectionError`) también son `OSError` y se miran antes: reintentan (`_is_transient_storage_connection_error`).
   - `upload_file` de boto3 envuelve el throttling y los 5xx en `S3UploadFailedError`. Se clasifica por el `ClientError` que envuelve (su `__context__`): `SlowDown` o un 5xx reintentan, un 4xx como `AccessDenied` o `NoSuchBucket` falla enseguida. Sin ese detalle, reintenta.
   - Un fallo al cerrar el fan-out después de subir el clip también reintenta: el reintento encuentra el clip `COMPLETED` y solo llama a `finalize_project_render`.
   - Si el reintento no se puede encolar (el broker no responde), Celery lanzaría `Reject` y descartaría el mensaje sin `on_failure`: el clip quedaría `DRAFT` y el proyecto abierto para siempre. La tarea lo atrapa (`render.retry_not_queued`) y vuelve a lanzar el error original, así corre `on_failure`: la entrega ya no tiene claim, marca `FAILED` el clip si sigue `DRAFT` sin dueño y cierra el fan-out.
12. **Tiempo máximo.** `render_clip_task` tiene `soft_time_limit=RENDER_CLIP_SOFT_TIME_LIMIT` (2 h) y `time_limit=RENDER_CLIP_TIME_LIMIT` (soft + 300 s), fijos como en las demás tareas (ninguna escala su límite con la entrada). El soft limit lanza `SoftTimeLimitExceeded`, que nunca reintenta (`_is_retryable_render_error`): `on_failure` marca el clip `FAILED` y borra su claim, así un render colgado no se queda con el clip. El hard limit solo mata a un worker que ignoró el soft; Celery hace ack de ese mensaje, el clip queda `RENDERING` con un dueño muerto y lo toma `recover_stuck_renders`. `RENDER_STUCK_AFTER_SECONDS` nunca es menor que ese hard limit + 15 min, así esa recuperación nunca toma un render vivo.
13. **Inicio registrado.** Después del claim, `_record_clip_start` escribe `metadata['render_clip_started_at']`, que lee `recover_stuck_renders`. Ningún render corre sin eso: si la escritura falla (`render.start_not_recorded`), el error sube y la tarea devuelve el claim y reintenta como con cualquier error transitorio. Sin el inicio, la recuperación podía tomar un render vivo. Un render de clip no tiene heartbeat: este inicio y el hard limit alcanzan.

### Quitar silencios

Con `remove_silences` (se prende en «Nuevo proyecto» y en el diálogo de re-render), el clip ya escrito pasa por `FFmpegManager.remove_silences_from_video` ([utils/ffmpeg_utils.py](../../back/apps/videos/utils/ffmpeg_utils.py)) antes de subirse. Las pausas se cortan **del video y del audio en los mismos puntos**, así la voz sigue en sincronía con la imagen y con los subtítulos quemados.

1. **Detectar.** `detect_silences` corre `silencedetect` sobre el audio del clip renderizado. Una pausa es audio por debajo de `SILENCE_NOISE_DB` (-30 dB) durante `SILENCE_MIN_SECONDS` (0,5 s) o más.
2. **Tramos a conservar** (`keep_segments`).
   - De cada pausa se deja `SILENCE_MARGIN_SECONDS` (0,1 s) a cada lado, para no comerse el final ni el comienzo de una palabra. En una pausa que toca el comienzo o el final del clip, ese lado se quita entero.
   - Un corte de menos de `SILENCE_MIN_CUT_SECONDS` (0,1 s) no se hace: los dos tramos quedan unidos.
   - Un tramo de menos de `SILENCE_MIN_KEEP_SECONDS` (0,2 s) se descarta.
   - `_segments_to_frames` lleva cada borde a un cuadro entero, hacia afuera: video y audio se cortan en el mismo instante.
3. **Cortar** (`_cut_command`). Un solo ffmpeg saca cada tramo de los dos streams con `trim` y `atrim` y los pega con `concat`. El video se re-codifica con `RENDER_CODEC`, el preset, los hilos y los parámetros de `render_encode_options`, y el audio con `RENDER_AUDIO_CODEC`: lo mismo que la escritura del render. Mantiene los cuadros por segundo y el tamaño del clip.
4. **Reemplazar.** El corte se escribe en un archivo aparte (`.parcial`). Solo si ffmpeg termina bien y la duración es la esperada (`SILENCE_DURATION_TOLERANCE_SECONDS`, 0,5 s) pasa a ser el archivo procesado, y `RenderEngine._remove_silences` reemplaza con él la salida del render de una sola vez (`os.replace`). Nunca queda un archivo a medio escribir.

Cuándo el clip sale sin cortar:

- **Sin pausas para quitar**: se sube el archivo del render tal cual, sin re-codificar.
- **Sin audio**, o **todo el clip es pausa** (`render.silences_skipped reason=all_silence`): no se entrega un video vacío.
- **Más de `SILENCE_MAX_SEGMENTS` (300) tramos** (`reason=too_many_segments`).
- **Cualquier error o timeout** de ffprobe o ffmpeg (`render.silences_failed` con la clase del error, sin rutas ni el stderr). El render no falla por este paso.

Cada proceso tiene su tope: `PROBE_TIMEOUT_SECONDS` (120 s), `SILENCE_DETECT_TIMEOUT_SECONDS` (600 s) y `SILENCE_CUT_TIMEOUT_SECONDS` (1800 s), todos por debajo del soft limit del render. El límite de tiempo de la tarea (`SoftTimeLimitExceeded`) no se atrapa: sube y el clip falla como en cualquier otro paso.

Qué no cambia:

- **Lo guardado del clip.** `start_time`, `end_time`, `rendered_start_time` y `rendered_end_time` siguen siendo el recorte sobre la fuente. El archivo entregado dura menos que ese recorte.
- **Lo que se cobra.** El render se reserva y se liquida igual.
- **La vista previa**, que no quita silencios (`simplified.silence_removal: false`).

La miniatura sí mira el archivo cortado: cuando el clip quedó sin sus pausas, `render_clip` le pasa a `make_clip_thumbnail` la duración real del archivo (`RenderEngine._file_seconds`, con `get_media_duration`) en lugar de la del recorte. Así un clip que queda en menos de 1 s (`THUMBNAIL_AT_SECONDS`) igual tiene miniatura. Si esa duración no se puede leer, usa la del recorte.

`parse_silences` lee los números de `silencedetect` con exponente: ffmpeg escribe `6.80272e-05` para una pausa que empieza casi en el segundo 0.

**Cuánto tarda** (2026-11-30, 4 CPU compartidas, clip de 30 s en 9:16 con 12 pausas, que queda en 14 s): detectar y cortar tarda 3 s de reloj (7 s de CPU) en 720p (406×720) y 6 s (14 s de CPU) en 1080p (608×1080) con `medium`; con `veryfast` y CRF 20, 2 s y 3 s. Lo de antes tardaba 0,3 s porque copiaba el video sin tocarlo. Un clip de 5 minutos con 199 tramos usa la misma memoria que uno con 4 (unos 320 MB en 720×1280).

Límites conocidos:

- El clip se codifica dos veces (la escritura del render y el corte), con la pérdida de calidad de una segunda pasada al mismo CRF.
- La detección es por volumen: música de fondo o ruido por encima de -30 dB no cuentan como pausa, y una voz muy baja puede contarse como una.
- Un subtítulo que estaba en pantalla durante una pausa se corta con ella: lo que se ve y lo que se oye siguen juntos, pero el texto puede saltar.
- Publicar mira el recorte guardado, no el archivo (`overlong_clip_duration`): un clip que sin sus pausas entraría en el límite de una red se rechaza igual si su recorte lo pasa. Es conservador: nunca deja pasar uno más largo.

Antes este paso usaba `silenceremove` con `-vcodec copy`: acortaba solo el audio y dejaba el video entero. Cada pausa quitada adelantaba el audio un poco más, y el dueño veía un «delay» que crecía a lo largo del clip. En el clip de prueba (10 s, cuatro pitidos con su destello), el cuarto pitido quedaba 4,4 s antes que su destello, y el video duraba 10 s contra 5 s de audio.

### Dueño del claim y renders que no terminan

Con Redis, un corte de la conexión con el broker puede re-entregar un `render_clip_task` que sigue corriendo (`acks_late`). La copia re-entregada (B) toma el clip en `RENDERING` y las dos renderizan. Para que solo una escriba en el clip:

- **Token.** `VideoClip.render_claim_token` dice qué entrega es dueña del clip. Lo escribe el claim: un uuid nuevo en cada entrega y en cada reintento, que vuelve a reclamar. La toma de B lo reemplaza. Se borra cuando el clip sale de `RENDERING` (`DRAFT`, `FAILED` o `COMPLETED`).
- **Derecho a tomar el clip** (`TakeoverRight`, `_resolve_takeover`). Solo una entrega con este derecho puede tomar un clip en `RENDERING`, y solo del dueño para el que es:
  - Un mensaje re-entregado (`delivery_info['redelivered']`) lee el clip al empezar. Si está `RENDERING`, el derecho queda fijado a su `render_claim_token` de ese momento (o a "sin token", un clip que tomó un worker con el código anterior). Si está `DRAFT`, no hace falta: lo reclama como cualquier entrega. Uno `FAILED` no se reclama.
  - El claim y el `FAILED` de `on_failure` con este derecho solo aplican a `RENDERING` con ese token (más el caso de siempre: `DRAFT` sin dueño). Un clip que alguien reclamó después, por ejemplo el reintento del dueño anterior tras devolverlo, no se toca.
  - Un reintento es un mensaje nuevo, nunca re-entregado, así que el derecho viaja en el header `render_takeover` (`RENDER_TAKEOVER_HEADER`) con el token fijado (`unowned` si no tenía). Si la entrega no pudo leer el clip, el header dice `observe` y el reintento lo fija en su primera lectura. Límite conocido: si esa lectura llega después de que el dueño vivo devolvió el clip y su propio reintento lo volvió a tomar, el derecho queda fijado a ese nuevo dueño sano (su render se pierde, o en el último intento se marca `failed`). Hace falta un corte del broker y errores de base en cada primera lectura durante todo el backoff; si pasara seguido, la solución es guardar cuándo se tomó el clip (`render_claimed_at`) y fijar solo dueños anteriores a la re-entrega. Es un header y no un kwarg por la misma razón que `render_lock_retries` del paper edit: en un deploy escalonado, un worker con el código anterior lo ignora. Sin el header, ese reintento encontraba el clip `RENDERING` con el token de un worker muerto, terminaba con `already claimed` y el clip quedaba trabado.
  - Si el mensaje del reintento vuelve a ser re-entregado (su propio worker murió), gana la re-entrega: fija el dueño que encuentra ahora.
  - El reintento de una entrega que ya tomó el clip y lo devolvió no lo lleva: el clip está `DRAFT`.
- **Escrituras con dueño.** Cada escritura posterior de una entrega es un `update` filtrado por el clip, `RENDERING` y su token: devolver el claim antes de un reintento (`_release_clip_claim`), `FAILED` en `on_failure` o en el chequeo de pago después del claim (`_fail_owned_clip`) y el guardado `COMPLETED` de `RenderEngine.render_clip`. La copia que perdió el clip (A) no escribe nada en él:
  - Con un error transitorio no lo devuelve a `DRAFT` ni reintenta (`render.claim_lost`). Antes lo devolvía y su reintento lo renderizaba una tercera vez.
  - En su último intento, `on_failure` no lo marca `FAILED`. Antes el proyecto se cerraba `PARTIAL`, un video completo se devolvía y después B lo entregaba gratis.
  - Si termina su render, no guarda y borra lo que subió. Si el guardado falla con un error, también lo borra, salvo que el clip ya apunte a esa clave.
- **`on_failure`** corre dentro del request de la entrega que falló y lee de ahí su token. Siempre llama a `finalize_project_render`.
  - Sin token (falló antes del claim, o devolvió el claim para un reintento que no se pudo encolar) marca `FAILED` el clip si está `DRAFT` sin dueño (`_fail_unclaimed_clip`): nadie lo renderiza y, si no, el proyecto quedaría abierto para siempre. Es definitivo: un mensaje posterior de ese clip no lo reclama.
  - Sin token y con el derecho a tomar el clip sin usar (re-entregada y falló antes del claim), también marca `FAILED` el clip si sigue `RENDERING` con el dueño fijado, en un solo `update` que borra ese token. Si no, el clip de un worker muerto quedaba `RENDERING` para siempre y la reserva de un video completo nunca se liquidaba. El costo solo alcanza a ese dueño, el que estaba cuando el mensaje volvió: si seguía vivo después de un corte del broker, su render se descarta (ya no puede guardar y borra lo que subió). Un dueño que reclamó después no se toca.
  - Con token, marca `FAILED` el clip si sigue siendo suyo. Si no, no lo toca: lo tomó otra entrega, o esa entrega lo devolvió para su propio reintento. La excepción es cuando su propia devolución del claim lanzó un error (`render.release_failed`): el `update` pudo confirmarse en la base aunque el driver falló, así que marca `FAILED` el clip si está `DRAFT` sin dueño.
- **Chequeo de pago antes del claim** (video completo). Sin claim, la entrega solo falla un clip `DRAFT` sin dueño (`_fail_unclaimed_clip`). Una entrega con el derecho a tomar el clip además toma y falla el clip si sigue `RENDERING` con el dueño fijado, en el mismo `update`: borra el token, así la copia que lo tenía ya no puede guardarlo.
- **Renders que no terminan.** `VideoClip.render_unfinished_starts` sube uno en cada claim y baja uno cuando esa entrega termina: entregó, devolvió el claim para un reintento, falló o perdió el clip. Vuelve a 0 cuando el clip llega a `COMPLETED` o `FAILED`. Lo que queda son renders cuyo worker murió (`render.restarted`). Es la misma regla que `metadata['render_unfinished_starts']` del paper edit.
  - Si después del claim hay más de `RENDER_CLIP_MAX_STARTS` (3, nunca menos de 2), contando el suyo, la tarea no renderiza: lanza `NonRetryableAIError` con código `render_worker_lost` (`render.worker_lost`) y `on_failure` marca el clip `FAILED`. Un clip que siempre mata a su worker (un OOM) se renderiza 3 veces y falla en la cuarta entrega, en lugar de volver para siempre.
  - Los reintentos por errores transitorios no gastan el tope: cada intento termina antes de que empiece el siguiente. Un claim que gana una copia mientras la anterior sigue viva sí cuenta esa copia hasta que termine. Por eso el mínimo es 2: con 1, un solo corte del broker fallaría un clip sano.
- **Columna nueva.** `render_unfinished_starts` tiene `db_default=0`: la base conserva el default, así un worker con el código anterior (que no conoce la columna) puede seguir creando clips entre la migración y su reinicio.

### Renders que pide el usuario

Con el proyecto terminado, el usuario puede pedir otro render. Lo paga aparte, con la reserva `CLIP_RENDER` (`clip_render_reservation_id`, `clip_render_clip_ids` y `clip_render_seconds` en `metadata`). Las vistas están en [views_clips.py](../../back/apps/videos/views_clips.py):

| Ruta | Vista | Qué renderiza | Rol |
|------|-------|---------------|-----|
| `POST clips/:id/render/` | `ClipRenderView` | El clip con su recorte actual (D4) | `clip.edit` |
| `POST clips/:id/retry/` | `ClipRetryView` | Un clip `failed` (D3) | `clip.edit` |
| `POST projects/:id/rerender/` | `ProjectRerenderView` | Todos los clips con otro estilo: en un proyecto de clips, los entregados, los fallidos y los `draft` que un render pagó y nunca entregó (nunca un sugerido de la revisión); en un video completo, su único clip (D5). Un brand kit que dibuja lo mismo, solo, no es un estilo: 400 ([brand kit](#el-brand-kit-en-el-render)) | `project.review` |
| `POST projects/:id/render/stop/` | `ProjectRenderStopView` | Nada: detiene el render en curso ([Detener un render](#detener-un-render)) | `project.review` |

Qué clips toma un `rerender` lo decide una sola función, `rerender_clips` ([project_summary.py](../../back/apps/videos/services/project_summary.py)). La usan `ProjectRerenderView` y el campo `rerender` del detalle del proyecto (`{ clip_ids, seconds }`, `VideoProjectSerializer.get_rerender`; no viene en la lista). La web estima el costo con ese campo antes de pedir el render, así que su número es el que la vista reserva: un `draft` que un render pagó y no entregó cuenta aunque su `render_queued` ya sea `false`. Con un post `SCHEDULED`, `QUEUED` o `PROCESSING` sobre un clip con archivo, el `rerender` responde 409 `posts_pending` con la frase del proyecto («Hay clips con publicaciones programadas o en curso: cancelalas o esperá a que se publiquen antes de renderizar todo de nuevo.»); el render de un clip conserva «Este clip tiene…».

Los tres pasan por `_start_paid_render`, en una transacción con la fila del proyecto bloqueada:

1. **Liquidación pendiente.** Antes del lock corre `finalize_project_render`: liquida un fan-out que cerró y cuya liquidación no llegó a correr (un worker que murió en el medio).
2. **Estado.** El proyecto tiene que haber terminado (`completed`, `partial` o `failed`, en estado y etapa) y ninguna reserva de render suya puede seguir `reserved` (`_render_reservation_open`: la aprobación, también una de antes, el render automático, un render pedido antes y, en un video completo, la de creación). Si no, 409 `{ error, code }`: `clip_rendering` (el clip se renderiza o espera su render), `project_rendering`, `project_processing`, `awaiting_approval` (los clips de una revisión se renderizan y se pagan al aprobarla) o `render_unsettled`.
3. **Publicaciones.** Un clip con archivo no se renderiza de nuevo mientras tiene posts `SCHEDULED`, `QUEUED` o `PROCESSING` (409 `posts_pending`): el render nuevo reemplaza ese archivo y borra el viejo debajo del post. Se cancelan o se esperan antes.
4. **Largo y precio.** Cada clip tiene que entrar en un render (`max_render_segment_seconds`, la regla de `check_segment_lengths`): si no, 400. El precio es `render_cost` de la suma de sus segundos. Sobre el límite del plan, 403 con `code` `resolution` o `duration` (y `limit`), los códigos que lee el frontend.
5. **Reserva.** `reserve_funds`, con el proyecto y la categoría `render` en la misma fila (el re-despacho, con `project`). Sin saldo, 402 `{ error, required }` y no se escribe nada.
6. **Escrituras**, en la misma transacción:
   - el estilo, solo en `rerender`, validado como el PATCH del proyecto: los campos de `RERENDER_FIELDS`, con las opciones del layout (`pip_corner`, `trending_color` y `trending_text`, las de `layout_options()`). Uno inválido es 400 en su campo y no reserva nada. `render_resolution` no cambia: se cobró al crear. `brand_kit` (`RERENDER_SAVED_FIELDS`) se guarda con el estilo y cuenta como un cambio solo si dibuja otra cosa ([brand kit](#el-brand-kit-en-el-render));
   - los clips a `draft`, con un compare-and-set sobre las filas bloqueadas;
   - la etapa a `render_dispatched` (`advance` desde `completed`, `partial` o `failed`), `status=rendering` y sin `pipeline_error_code`;
   - las claves de `CLIP_RENDER`, `clip_render_scope` (`clip` si es el render de un clip, desde su editor o un reintento; `project` si es «renderizar todo de nuevo» o cualquier render de un video completo) y en `clip_render_previous` el estado y el archivo de cada clip que ya estaba entregado. Solo un render del proyecto reinicia los tiempos de «Renderizar» (`_metadata_for_render_dispatch`, [02](02-pipeline-de-ingesta.md)). Se borran los contadores de `recover_stuck_renders` del render anterior, y la reserva que esta reemplaza en su clave queda en `metadata['replaced_reservation_ids']`.
7. **Despacho.** Después del commit, `_dispatch_approved_clips` encola un `render_clip_task` por clip. Si uno no entra, encola un re-despacho a los 60 s; si tampoco, lo trae `recover_stuck_renders`.

El render y el cobro siguen el camino de siempre:

- `render_clip_task` toma el clip `draft`: `_whole_video_render_allowed` lo deja pasar porque `CLIP_RENDER` lo paga y sigue `reserved`. Al guardar el clip nuevo borra el archivo del render anterior.
- `finalize_project_render` cierra el proyecto cuando terminan los clips de este render y liquida `CLIP_RENDER` con `_clip_render_settlement`: cobra los segundos entregados y devuelve el resto. Si el render falla del todo, devuelve la reserva entera. La reserva anterior ya estaba liquidada, así que un clip nunca se cobra dos veces.
- **Un clip entregado no se pierde.** Solo cuenta como entregado un archivo nuevo: un clip de `clip_render_previous` con su archivo viejo no se cobra. Si su render nuevo falla, o nunca empezó y la reserva ya se liquidó (el proyecto terminó con el clip todavía `draft`), `_restore_rerendered_clips` lo devuelve a `completed` o `published` con su archivo viejo, que sigue en el storage (solo un archivo nuevo lo reemplaza). Corre al principio de cada `finalize_project_render`, después de cada liquidación de las reservas clip por clip y cuando `settle_stale_reservations` liquida una `clip_render`. Si falla después de que la liquidación hizo commit (`render.clip_restore_failed`), la liquidación queda y `recover_stuck_renders` la reintenta cada 15 min (`kind=restore`, [07](07-capacidad-costos-y-operacion.md#restauraciones-pendientes-kindrestore)). Mientras la reserva sigue `reserved`, un `draft` no se toca: su render todavía lo puede tomar. Decide con la fila del proyecto bloqueada, la misma que toma un render pago para volver sus clips a `draft` y reservar: una primera lectura sin lock solo descarta lo que no tiene nada para devolver, y la reserva se vuelve a mirar bajo el lock. Así un render pedido justo después (un doble click sobre «Volver a renderizar» después de un fallo) conserva su clip en `draft` y lo renderiza; si se devolviera, el render lo saltearía como ya renderizado y se devolvería sin hacer lo que el usuario pagó. Un clip `published` que se renderiza bien sigue `published`, con el archivo nuevo. Log `render.clip_restored`.
- **Cierre.** Si al cerrar queda un clip del proyecto que este render no renderizó y nunca se entregó (un `draft` de un render anterior ya liquidado, por ejemplo uno que no se pudo pagar con `AutoRenderNotPaid`), el proyecto cierra `partial`, no `completed`: ese clip se puede renderizar desde su editor o con un `rerender`.
- Un re-despacho de la ingesta que encuentra el proyecto en `render_dispatched` con `CLIP_RENDER` `reserved` solo vuelve a encolar los clips de ese render (`_resume_render_dispatch`). No reserva un render automático (`pipeline.auto_render_not_needed reason=clip_render`) ni pide la reserva de creación de un video completo.
- `recover_stuck_renders` lo trata como cualquier render clip por clip, también en un video completo, y `settle_stale_reservations` lo liquida con `kind=clip_render` ([07](07-capacidad-costos-y-operacion.md#operación-reservas-de-tokens-que-quedaron-reserved)).

**El reintento también cobra.** Cuando un clip falla, el reparto por segundos ya devolvió su parte. Reservar de nuevo hace que se pague una vez en total; un reintento gratis lo entregaría sin pago. El modelo no guarda por qué falló un clip, así que no hay "reintento gratis si el error fue nuestro". La respuesta es el clip más `final_cost` y `transaction_id`.

**En cola, no sugerido.** Un render pago deja sus clips en `draft` hasta que un worker los toma, y `draft` es también el estado de una sugerencia de la revisión. Para separarlos, el clip de la API trae `render_queued` (`VideoClipSerializer`, solo lectura): `true` para un `draft` que un render va a tomar. Es la regla con la que `render_clip_task` toma un clip (`_whole_video_render_allowed`), leída por `render_queued_rule`:

- el proyecto está en `render_dispatched`, y
- una reserva todavía `reserved` paga el clip: la de creación de un video completo, o una reserva clip por clip que lo lista (render automático, aprobación o `CLIP_RENDER`). En un proyecto sin reservas clip por clip (un render de antes de ellas), todos sus `draft`.

Es `false` para cualquier otro estado (`rendering` ya lo dice el estado), para una sugerencia y para un `draft` que un render ya liquidado nunca entregó. `render_queued_rule` se lee una vez por proyecto, con una consulta como mucho y solo si el proyecto está en `render_dispatched`. La lista de proyectos usa `render_queued_rules`, que lee las reservas de todos los proyectos de la página juntas: una sola consulta, sin importar cuántos estén renderizando ni cuántos clips tengan.

**Redondeo.** Cada render se cobra por segundos enteros (`render_cost` redondea hacia arriba la suma de su render), y la parte devuelta sale de la proporción de segundos exactos. Un clip de 2,5 s de una aprobación de 5 s devuelve 1,25 al fallar y su reintento cuesta 1,50 (3 s). La diferencia es de menos de un segundo por render y se acepta.

**Un render por proyecto a la vez.** Mientras un clip se renderiza, el proyecto está `rendering`: otro clip del mismo proyecto recibe 409 `project_rendering` hasta que termine.

**Concurrencia.** La fila del proyecto serializa los pedidos:

- Doble click: el segundo pedido espera el lock, encuentra el proyecto `rendering` y recibe 409. Queda una sola reserva y un solo mensaje. En `retry/`, el clip ya no está `failed`: antes de responder `not_failed`, un clip `rendering` o en cola para el render abierto (`render_queued_rule`) recibe `clip_rendering`. Un clip que no es de ese render sigue recibiendo `not_failed`.
- Reintento durante un render: 409 `project_rendering`.
- Cambiar el recorte durante el render: el PATCH del clip responde 409 `project_rendering`; el título sí cambia. El render lee los bordes del clip cuando empieza.
- Cambiar el proyecto durante el render: su PATCH solo cambia `title` (`CHANGES_WHILE_RENDERING`); lo demás, también el brand kit, es 409 (`ProjectRenderingError`).
- Borrar un clip durante un render: 409. Un clip entregado que se borra dejaría corto el cobro de su reserva.
- `rerender` con la reserva de una aprobación o de un render automático abierta: 409.
- Un post que publica mientras el clip se renderiza: no pasa. El render se rechaza mientras el clip tiene posts pendientes, y un post que se programa después publica el archivo que el clip tiene en ese momento (el viejo, completo, hasta que el nuevo se guarda).

**Leer, editar y borrar el clip** (`ClipDetailView`, `clips/:id/`):

- `GET` devuelve el clip como dentro del proyecto (`VideoClipSerializer`, con `render_queued`, `layers` y `posts`, sus publicaciones: ver [05](05-seo-y-publicacion.md#flujo-la-api-de-publicaciones), punto 9), para cualquier rol. Las capas y las publicaciones se leen una vez por respuesta, nunca una consulta por clip.
- `PATCH` cambia `title`, `start_time` y `end_time` (`clip.edit`). Nunca renderiza. El título cambia siempre: el render no lo lee. El recorte no cambia mientras el proyecto renderiza o tiene una reserva de render abierta (409 `project_rendering`), ni mientras el pipeline lo procesa (409 `project_processing`: un render automático pudo haber cobrado esos bordes). Es 400 si el fin no es mayor que el inicio, si pasa el final del video (`metadata['duration']`, medio segundo de margen) o si el clip dura más de lo que un render termina. Un recorte nuevo borra las vistas previas del clip (filas ahora, archivos después del commit). El archivo del clip sigue con el corte viejo (`rendered_start_time` y `rendered_end_time` no cambian; para un archivo de antes de esas columnas, el `PATCH` guarda primero el recorte que tenía): hasta renderizarlo de nuevo no se publica (`clip_render_outdated`, [05](05-seo-y-publicacion.md#flujo-la-api-de-publicaciones)). Por eso el recorte tampoco cambia mientras el clip tiene una publicación programada, en cola o subiéndose: 409 `posts_pending`, como su render (`_posts_refusal`), y el título sí.
- `DELETE` borra el clip con sus posts programados, capas y vistas previas, y sus archivos después del commit (`clip.edit`). Es 409 mientras el proyecto renderiza o procesa, y mientras un post del clip se está subiendo (`post_processing`).

**Borrar el proyecto** (`VideoProjectViewSet.destroy`, `project_delete_decision`) sigue la misma regla, con la fila bloqueada. Nada liquida una reserva cuyo proyecto ya no existe: `settle_stale_reservations` solo la reporta como `unlinked`.

- Un post de alguno de sus clips se está subiendo (`PROCESSING`): 409 `post_processing`, lo mismo que al borrar ese clip. Se mira antes que todo lo demás, también en un proyecto trabado. Los posts del proyecto quedan bloqueados, como los bloquea la tarea que publica: uno que empieza a subirse en ese momento se ve. Uno trabado se cancela antes (`cancel_post`). Los `SCHEDULED` y `QUEUED` se borran con el proyecto.
- Terminado (`completed`, `partial` o `failed`) con una reserva de creación o de render `reserved`: 409 `reservation_open`. El pipeline, `recover_stuck_renders` o `settle_stale_reservations` la liquidan pronto.
- `uploaded`, `ingesting` o `rendering`: 409 `project_processing` mientras puede estar en curso.
- Trabado del todo (`_stuck`: ningún worker tiene su lock y no pasó nada en `RENDER_STUCK_AFTER_SECONDS`: ni la creación, ni una reserva, ni un error, ni una espera de capacidad, ni un inicio de render o un re-encolado) y sin nada entregado bajo sus reservas abiertas (`_delivered_under`, las reglas de sus liquidaciones): devuelve esas reservas y lo borra en la misma transacción (`project.deleted_stuck`). Pasa con una ingesta cuyo mensaje se perdió, o un paper edit de antes que la recuperación ya solo reporta. Si algo se entregó, sigue el 409: la liquidación cobra esa parte.
- Si no, no devuelve nada de lo cobrado.

#### Detener un render

`POST projects/:id/render/stop/` (`ProjectRenderStopView`, rol `project.review`, el mismo que aprueba y que renderiza todo de nuevo) detiene el render en el que está el proyecto: el de una aprobación, el automático o uno pedido después (también el de un video completo que se renderiza de nuevo). El primer render de un video completo no se detiene. La web lo ofrece con «Detener render» en el encabezado del proyecto mientras su estado es `rendering`, con un diálogo que dice qué pasa con los tokens antes de pedir nada.

Con el lock de fila del proyecto y las filas de sus clips bloqueadas, en una sola transacción:

1. **No está renderizando** (`status` distinto de `rendering` o etapa distinta de `render_dispatched`): 409 `{ error, code: "not_rendering" }`. Es lo que recibe un segundo click después de detenerlo todo.
2. **Primer render de un video completo** (la reserva `RESERVED` que paga el render es la de creación, `metadata['reservation_id']`): 409 `{ error, code: "whole_video_first_render" }`, sin tocar nada. Esa reserva paga juntos el procesamiento (transcripción, moderación, adicionales) y el render, y es todo o nada con su único clip: detenerlo en cola la devolvería entera, y un reintento pagaría después solo el render. Su mensaje se renderiza y se cobra como siempre.
3. **Clips en cola.** Los `DRAFT` sin dueño (`render_claim_token` vacío) que esperan un render que los paga (`render_queued_rule`, la misma regla de `render_queued`) pasan a `FAILED`. Es el estado que ninguna entrega reclama (`_claim_clip_for_render`): si su mensaje sigue en el broker, el worker lee la fila, no la reclama y no renderiza nada. No se revoca ningún mensaje (los ids de las tareas no se guardan): la corrección no depende de eso. Un sugerido de la revisión (un `DRAFT` que ningún render paga) no se toca.
4. **Clips renderizando.** Los `RENDERING` no se tocan: terminan y se cobran como en cualquier render. Un render no se corta por la mitad.
5. **Registro.** La parada queda en `metadata['render_stops']` (`RENDER_STOPS_KEY`): `{reservation, clips, by, at}`, la reserva que pagaba el render, los clips que sacó de la cola, quién y cuándo. Un segundo pedido sobre el mismo render suma sus clips a la misma entrada. Quedan las últimas 50.
6. **Cierre.** Llama a `finalize_project_render` dentro de la misma transacción: si no queda nada renderizando, cierra el fan-out y liquida la reserva ahí mismo. Si quedan clips renderizando, lo cierra el último que termina, como siempre.

**Carrera con un worker que justo empieza.** El claim y la parada escriben el clip con su fila bloqueada y solo desde `DRAFT`, así que gana uno solo. Si ganó el worker, la parada lo lee `RENDERING` y lo cuenta entre los que terminan (`finishing`): se renderiza y se cobra. Si ganó la parada, el claim no encuentra nada que reclamar y la tarea termina sin renderizar: no se cobra. Nunca las dos cosas.

**Plata.** No hay un cobro ni una devolución nuevos. Cada render tiene una sola reserva, que se liquida una vez por los segundos entregados (`_settle_clip_render_reservation`; la creación de un video completo, `_settle_whole_video_reservation`), y solo si sigue `RESERVED`. Un clip detenido nunca se entrega, así que su parte vuelve en esa liquidación:

- Sin nada renderizando, la reserva se liquida en el pedido: vuelve entera si no se entregó nada, o la parte de lo no entregado. La respuesta lo dice en `refunded`.
- Con clips renderizando, sigue `RESERVED` hasta que termina el último. La respuesta trae `refund_pending`, un estimado: la parte de los segundos detenidos sobre los que la reserva cotizó. Si un clip de los que seguían falla, vuelve también su parte.
- Un mensaje tardío de un clip detenido, una tarea que falla, otro cierre, `settle_stale_reservations` o un segundo pedido no mueven nada: la transacción ya no está `RESERVED` y el clip `FAILED` no se reclama.
- Un video completo en su primer render no llega acá: lo paga su reserva de creación y no se detiene (409 `whole_video_first_render`). Uno que se renderiza de nuevo tiene su propia reserva (`CLIP_RENDER`) y se detiene como cualquier otro: vuelve esa reserva y queda el video que tenía.

**Cómo queda cada clip.** Uno que ya tenía archivo (un «renderizar de nuevo») vuelve a `completed` o `published` con ese archivo (`_restore_rerendered_clips`, que corre en cada cierre). Uno que nunca se renderizó queda `failed` y se renderiza después con `clips/:id/retry/` o `rerender/`, pagando ese render. El proyecto termina con las reglas de siempre (`_close_render_fan_out`): `partial` si quedó algún clip sin entregar, `completed` si todos tienen archivo.

**Qué se cuenta.** El cierre guarda en la entrada de `render_outcomes` cuántos clips detuvo la parada (`stopped`, solo en un render detenido) y no los cuenta entre los que fallaron (`failed`). Con eso:

- **Actividad.** Un solo ítem `render_finished`, con quien lo detuvo como autor: «Render detenido: 3 clips sin renderizar. Te devolvimos 15 tokens.». Si los que ya renderizaban dejaron algo: «Render detenido: 2 clips sin renderizar y 1 clip listo. Te devolvimos 10 tokens.» En un video completo: «Render detenido: quedó el video anterior. Te devolvimos 15 tokens.», o «el video quedó sin renderizar» si no tenía uno (`project_activity.stopped_render_text`).
- **Campana.** Un render detenido entero no avisa a nadie: no terminó ningún render, y quien lo detuvo leyó la respuesta. Si los clips que ya renderizaban dejaron algo, un `render_finished` con las mismas palabras de la actividad (`notify_render_stopped`), nunca «parte del render falló»: «terminó el render» si hay algún clip listo; «no se pudo renderizar» (con `reason` `RENDER_FAILED`) si lo único que dejaron fue un clip con error.

**En la web.** El botón se muestra deshabilitado, con el motivo, cuando no puede detener nada: en el primer render de un video completo (`cost.state` `reserved`) y cuando no queda ningún clip en cola (`render_queued`). Mientras terminan los clips que seguían, «Reintentar» de un clip detenido también está deshabilitado («Esperá a que terminen los clips que se están renderizando»): el backend respondería 409 `project_rendering`.

Respuesta 200: `{ message, stopped, finishing, refunded, refund_pending, project_status }`. Log: `render.stopped project_id stopped finishing`.

#### El brand kit en el render

El render aplica lo básico del brand kit del proyecto (`project.brand_kit`), en [services/brand_kit_render.py](../../back/apps/videos/services/brand_kit_render.py). Lo usan los tres caminos que dibujan un video: `RenderEngine.compose_clip` (el render de un clip y la vista previa) y el paper edit de antes (`_render_final_edit`).

| Del kit | Qué hace el render |
|---------|--------------------|
| `primary_font` | La fuente de los subtítulos. Sin fuente en el kit, `Montserrat-Bold.ttf`, la de siempre. |
| `primary_color` («Texto») | El color del texto de los subtítulos, solo si el proyecto tiene el color por defecto (`VideoProject.DEFAULT_SUBTITLE_COLOR`, `#FFFF00`). Un `subtitle_color` distinto es un color que la persona eligió, y gana. |
| `secondary_color` («Fondo») | El contorno de los subtítulos. Con kit, el contorno mide `KIT_STROKE_RATIO` (8 %) del tamaño de la fuente, al menos 1 px: el contorno de 1 px de un render sin kit no dejaría ver el color. |
| `watermark_logo` | El logo sobre el video, con su transparencia. |
| `accent_color`, `secondary_font`, `intro_video`, `outro_video` | Nada todavía. Los subtítulos no resaltan palabras, así que el color de acento no tiene dónde ir. |

- **Subtítulos** (`subtitle_look`, `kit_font`). `kit_font` copia la fuente del storage a un archivo temporal propio de ese render (local o R2, da igual) y lo borra cuando los textos ya están dibujados. `fit_subtitle` mide con esa fuente y con su contorno, así que las garantías no cambian: el bloque queda dentro del cuadro y sus márgenes, y ninguna palabra se corta. Con `stroke_ratio` el contorno sigue al tamaño con que se dibuja cada texto: una fuente que se achica no queda tapada por su contorno. Un color del kit que no es hexadecimal (`#RGB` o `#RRGGBB`) se ignora.
- **Logo** (`apply_brand_logo`, `logo_box`, `logo_corner`, `logo_inset`). Entra en un cuadrado de `LOGO_SIZE_RATIO` (12 %) del lado corto del cuadro, sin deformarse, a `LOGO_MARGIN_RATIO` (3 %) de la esquina de arriba a la derecha. Se dibuja con y sin subtítulos, encima de ellos. Solo se mezcla la caja del logo en cada cuadro (una transformación del cuadro con numpy): componer un cuadro entero para una imagen tan chica costaba más de medio segundo en un clip de 3 s. Antes de estampar, `apply_brand_logo` acelera el clip (`fast_composite.accelerate`, con `RENDER_FAST_COMPOSITE`): la estampa es una transformación, y debajo de ella el encode final ya no alcanza a los composites de los subtítulos y del layout. Dónde va según lo demás:
  - Los subtítulos nunca empiezan más arriba del 20 % del alto, y la marca de agua del plan (`apply_watermark`, en `services/watermark.py`, para los planes con `has_watermark`) va abajo a la derecha: cuando van las dos quedan en esquinas distintas.
  - Con el layout `pip` y `pip_corner` `top-right`, el logo va arriba a la izquierda.
  - Con el layout `trending` y `trending_text`, el texto ocupa una banda arriba, de lado a lado: el logo va debajo de la banda, dentro del video (`logo_inset`, con `trending_geometry`). Ahí quedaría sobre la primera línea de unos subtítulos puestos arriba, así que en esa combinación los subtítulos empiezan debajo del cuadrado que puede ocupar el logo (`subtitles_top`), y `fit_subtitle` recibe el alto que queda, como con cualquier posición: siguen dentro del cuadro y sin palabras cortadas. Sin texto no hay banda y el logo va en la esquina, sobre el borde.
  - Los demás layouts no reservan la esquina: el logo se dibuja encima de lo que haya ahí.
  - La esquina que elige la web (`watermark_position`) no llega al backend: no se usa.
  - Un logo de más de `LOGO_MAX_SIDE` (4096 px) de lado o de `LOGO_MAX_PIXELS` (16 MP) no se abre: decodificada, una imagen ocupa 4 bytes por píxel pese lo que pese el archivo (un PNG de 13000 × 13000 y 684 KB se llevaba 1,5 GB del worker). El tamaño se lee de la cabecera, antes de decodificar. La subida lo rechaza con un 400 (`logo_too_large`), y el render de uno guardado antes lo deja afuera. Un PNG en gris de 16 bits se pasa a 8 bits antes de convertirlo (Pillow lo dejaba blanco).
- **Nunca rompe un render.** Un kit es decoración. Si la fuente o el logo no se pueden dibujar, el render sigue con los valores por defecto. Hay dos casos:
  - **El archivo no sirve, seguro** (`_Unusable`): un logo que pasa el tope de tamaño según su cabecera, un archivo leído entero (los bytes leídos son los que el storage dice que tiene) que PIL no reconoce como imagen (`UnidentifiedImageError`) o no puede decodificar (una cabecera válida con los píxeles cortados o dañados; nunca un `MemoryError`), o una copia entera de la fuente que FreeType no abre y que ni siquiera empieza como una fuente (`_starts_as_a_font`: FreeType da el mismo error cuando al worker no le quedan descriptores de archivo). Loguea `render.kit_font_unusable` o `render.kit_logo_unusable` y el render lo marca en el kit (`BrandKit.font_unusable` / `logo_unusable`, `_mark_unusable`, solo si el kit sigue teniendo ese archivo). Desde ahí ese archivo no es parte del estilo (`kit_render_style` lo da vacío): ningún clip queda desactualizado por no tener lo que ningún render le puede dar, nadie paga un render de nuevo para conseguirlo, y los renders siguientes ni lo intentan. La API del kit trae las dos marcas y la web pide subirlo de nuevo, en el editor del kit, junto al kit del proyecto y en el diálogo de volver a renderizar (que entonces no promete aplicarlo). **La marca solo se va subiendo otro archivo o quitándolo** (`BrandKitSerializer.validate`); por eso se pone únicamente con esas causas. Una copia de «Duplicar» se lleva la marca con el archivo.
  - **No se pudo esta vez** (cualquier otro error): el storage no responde, el archivo no está (es lo mismo que ve un worker sin el volumen de media montado), la lectura quedó corta, no hay disco para la copia de la fuente, no hay memoria para decodificar, FreeType rechaza una fuente que sí empieza como fuente. Loguea `render.kit_font_unavailable` o `render.kit_logo_unavailable` y **no marca el kit**. Ese render guarda `kit_font` o `kit_logo` vacío en `rendered_style` (`drawn_style`), el clip queda con `style_outdated` y el próximo render sano lo dibuja.
  - `SoftTimeLimitExceeded` no es ninguno de los dos: se relanza (`_reraise_time_limit`) y el render termina como cualquier otro que se quedó sin tiempo.
  - La subida valida para que no entren archivos así: el logo tiene que decodificar entero, no solo su cabecera (400 `invalid_image`: un JPEG cortado no entra), la fuente tiene que abrir con `ImageFont.truetype` (400 `invalid_font`: un `.exe` o un `.woff2` con otro nombre no entran) y los tres colores tienen que ser `#RRGGBB`. Las marcas quedan para lo guardado antes.
  - Un kit borrado deja `brand_kit` en nulo (`SET_NULL`) y `render_style()` lo lee como sin kit (`current_brand_kit`), también si se borró a mitad de un render. Los clips ya entregados no cambian: el kit quedó dibujado en su archivo.
- **Contorno que se lee** (`readable_outline`). Si el color de fondo del kit es el del texto o casi (menos de `MIN_OUTLINE_CONTRAST` de diferencia en todos los canales), el contorno pasa a negro bajo un texto claro o a blanco bajo uno oscuro.
- **Nombres de archivo.** Cada subida va a una carpeta propia dentro de la del kit (`assets/logos/<kit>/<12 hex>/logo.png`, `_kit_file_path`): el archivo conserva el nombre con que se subió, que es el que ve la persona, y un nombre de storage no se usa dos veces. Así otro `logo.png` subido después de quitar el primero es otro logo para `kit_render_style`, y los clips quedan desactualizados. Al borrar o reemplazar un archivo se va también su carpeta, y la del kit con el último, si quedan vacías (`_remove_upload_folder`; solo en disco local, en R2 no hay carpetas).

**Plata.** El kit nunca cambia un precio: `render_cost` y `price_new_project` leen los segundos y la resolución. Lo que cambia es qué cuenta como un cambio del video:

- **Qué cuenta.** `VideoProject.KIT_STYLE_FIELDS` son parte de `render_style()`: `kit_font` y `kit_logo` (el nombre del archivo en el storage), `kit_primary_color` y `kit_secondary_color`. Sin kit, los cuatro vacíos. `effective_render_style` deja solo lo que se dibuja: sin subtítulos, del kit cuenta solo el logo; con un `subtitle_color` elegido, `kit_primary_color` no cuenta. El nombre, la descripción, el color de acento, la fuente secundaria, la intro y el outro no están: cambiarlos no cambia ningún video.
- **Al crear.** Un proyecto con kit cuesta lo mismo que sin él. El estimado (`POST pricing/estimate/`) no lo trae.
- **PATCH del proyecto.** Guarda el kit gratis y nunca renderiza (es lo que usa la web, D1 y D5). Si el kit nuevo dibuja otra cosa, los clips entregados quedan con `style_outdated` y el proyecto con `render_outdated` ([estilo guardado sin renderizar](#estilo-guardado-sin-renderizar)). Mientras el proyecto renderiza es 409: `brand_kit` ya no está en `CHANGES_WHILE_RENDERING`, porque el render lo lee.
- **`rerender`.** `brand_kit` (`RERENDER_SAVED_FIELDS`) se guarda con el estilo, en la misma transacción que la reserva. Un kit que dibuja otra cosa es un cambio de estilo como cualquier otro: 202, una reserva, el precio de siempre, y se liquida por lo entregado (un render que falla se devuelve). Si el pedido trae `brand_kit`, ningún campo de `RERENDER_FIELDS` cambia, el kit dibuja lo mismo que el actual (el mismo kit, u otro con la misma fuente, los mismos colores y el mismo logo) y todos los archivos entregados ya se dibujaron con él (`_a_clip_lacks_the_kit`: uno de antes del kit, o uno cuyo logo no se pudo leer, no cuenta como dibujado), responde 400 `{ error, code: "brand_kit_not_rendered" }` antes de liquidar, bloquear o reservar nada, y no guarda el kit: ese render daría el mismo video. Un pedido sin cuerpo sigue siendo un render del estilo guardado, kit incluido: es el que aplica un kit guardado con el PATCH. Mientras el proyecto renderiza no se mira el kit: un segundo click recibe el 409 de cualquier render (`clip_rendering` o `project_rendering`).
- **Editar o borrar el kit.** Cambia el estilo de todos los proyectos que lo usan, sin tocar sus filas: `render_style()` lee el kit. Sus clips entregados quedan con `style_outdated` si cambió algo que se dibuja. Editar un kit no renderiza ni cobra nada. Mientras un proyecto que usa el kit renderiza (`status` `rendering`), cambiar algo que se dibuja (`brand_kit_service.DRAWN_FIELDS`) o borrarlo es 409 `{ detail, error, code: "brand_kit_rendering" }` (`BrandKitViewSet.perform_update` y `perform_destroy`): un render pagado no sale con dos versiones del kit entre sus clips. Se decide con las filas de los proyectos que usan el kit bloqueadas hasta el commit (`used_by_a_render`, `select_for_update`): son las filas que bloquea primero todo comienzo de render (`_start_paid_render`, la aprobación, el PATCH del proyecto), así que un render que empieza a la vez espera y lee el kit nuevo, y uno que empezó antes se ve. Orden de locks: el workspace (solo si cambia el default), el kit, sus proyectos por id; nada bloquea un kit con un proyecto tomado. El nombre, la descripción, el acento, la intro, el outro y el default cambian igual.
- **Clips de antes.** Un archivo renderizado antes de que el render dibujara el kit no lo tiene. Cuando hay que guardarle un estilo (`keep_rendered_style`, `keep_rendered_style_of_projects`), se le guarda el del proyecto sin kit (`legacy_render_style`): quitarle el logo al kit no lo marca, y ponérselo sí. Solo cuando cambia algo que se dibuja: editar el nombre, la descripción o el acento no guarda nada en ningún clip.
- **Lo que no se mira.** Dos kits con archivos distintos cuentan como distintos aunque el contenido sea igual (una copia de «Duplicar» tiene sus propios archivos): se compara el nombre del archivo, no sus bytes. Ese `rerender` se acepta y se cobra como un render sin cuerpo.

**Nota de deploy.** La migración `0029_brand_kit_archivos_que_no_se_pueden_usar` agrega `BrandKit.font_unusable` y `logo_unusable`, booleanos con `db_default=False`: en PostgreSQL no reescribe la tabla, y un proceso de la versión anterior crea kits sin ellos.

### Estilo guardado sin renderizar

El `PATCH` del proyecto guarda el estilo y nunca renderiza. La web solo manda `title` y `brand_kit`; un kit que dibuja otra cosa, o cualquier campo que lee el render cambiado por la API, deja el estilo guardado distinto del de los clips. La API lo dice, no lo rechaza: el estilo nuevo es el que usa el próximo render.

- **Qué lee el render.** `VideoProject.RENDER_STYLE_FIELDS`: los campos de `RERENDER_FIELDS` más el encuadre (`gameplay_position`, `camera_selection_position`, `manual_camera_x`, `manual_camera_y`, `manual_camera_zoom`). Y lo que aplica del brand kit, `KIT_STYLE_FIELDS` ([brand kit](#el-brand-kit-en-el-render)). `VideoProject.render_style()` los da como se comparan (`render_style_value`): un color sin mirar mayúsculas y `1:Post` como `1:1`.
- **Colores.** `trending_color` y `subtitle_color` del proyecto, y los tres colores de un brand kit, se guardan en mayúsculas (`normalize_color`; un valor que no es hexadecimal queda como llegó). `rerender` compara con `render_style_value`: `#ff2d55` por `#FF2D55` no es un cambio, tampoco contra una fila guardada antes en minúsculas.
- **Qué guarda cada render.** `RenderEngine.render_clip` escribe `VideoClip.rendered_style` con el archivo, en el mismo `UPDATE` que el recorte. Es el estilo del proyecto que leyó ese render.
- **Lo que este estilo no lee.** `style_outdated` compara con `VideoProject.effective_render_style`: no cuentan las opciones de un layout que no se usa (`pip_corner` fuera de `pip`; `trending_color` y `trending_text` fuera de `trending`) ni cómo se ven los subtítulos con `add_subtitles` en falso (`subtitle_color`, `subtitle_size`, `subtitle_position`, `subtitle_words_per_segment`, y la fuente y los colores del kit). El color del texto es el que se dibuja: el del kit si el proyecto tiene el color por defecto. Cambiarlas no cambia el video.
- **Clips de antes de la columna.** Tienen `rendered_style` nulo y no cuentan como desactualizados. Un clip con `rendered_style` de antes del kit no tiene `KIT_STYLE_FIELDS`: un campo que falta cuenta como sin cambios, así que al desplegar ningún clip pasa solo a desactualizado. A los de `rendered_style` nulo se les guarda el estilo del proyecto sin kit (`legacy_render_style`). Antes de guardar un cambio de `RENDER_STYLE_FIELDS`, o un kit que dibuja otra cosa, sin que un render lo haya entregado, `VideoProject.keep_rendered_style` les guarda el estilo que tenía el proyecto, con su fila bloqueada: lo llaman el `PATCH` del proyecto (`VideoProjectSerializer.update`) y `rerender` (`_start_paid_render`, porque ese render puede fallar y dejar el archivo viejo). Es lo que hace el `PATCH` del clip con el recorte.
- **Qué dice la API.** Cada clip trae `style_outdated`: `true` si está `completed` o `published` y su archivo se renderizó con otro estilo que el del proyecto. El proyecto trae `render_outdated`: `true` si algún clip lo está («Los clips no tienen todavía estos cambios»). Salen en el detalle, en la lista y en la respuesta del `PATCH`, sin consultas de más: el proyecto lo calcula de los clips que ya serializó.
- **Cómo se va.** Con un render que entregue el clip: `rerender` (todos) o `clips/{id}/render/` (uno). También si otro `PATCH` vuelve al estilo de los clips, o el kit vuelve a ser el que tenían. Mientras el clip renderiza no cuenta. Si el render falla, el clip conserva su archivo y su `rendered_style`, y sigue desactualizado.
- **Publicar.** No se bloquea: el archivo es un clip válido con el estilo anterior. Solo el recorte desactualizado bloquea (`clip_render_outdated`).

La web dice en cada pantalla que elige o muestra un kit qué aplica y qué no («El brand kit aplica la fuente, los colores de los subtítulos y el logo a los clips. La intro y el outro todavía no.», `front/src/lib/brand-kit.ts`), y junto al kit de un proyecto con `render_outdated`, que los clips todavía no tienen el estilo guardado.

### Paper edit (`render_video_segments`)

Es el render de las aprobaciones anteriores a los clips por segmento: una sola exportación de todos los segmentos. `approve_paper_edit` ya no la encola; sigue para las aprobaciones que estaban en curso al desplegar (`rendering`, con `metadata['render_reservation_id']` y sin `render_clip_ids`). Se puede borrar, junto con `recover_stuck_renders`, cuando ya no quede ninguna con su reserva del render `RESERVED`. Nunca toca una aprobación clip por clip (`_renders_per_clip`): no la renderiza (`render.skipped`), no la falla (`render.fail_skipped`) ni liquida su reserva (`render.settle_skipped`), todos con `reason=per_clip`.

1. La aprobación de antes reservó el costo, guardó `approved_segments` y encoló `render_video_segments(project_id)`.
2. **Entrega segura.** La tarea usa `acks_late=True` y `reject_on_worker_lost=True`, como la ingesta: si el worker muere a mitad del render, el mensaje vuelve a la cola en lugar de dejar el proyecto en `RENDERING` con la reserva tomada. Todo pasa con el lock del proyecto tomado (`project_lock`, renovado por heartbeat): el render (`_render_final_edit`) y también lo que hace un error (`_handle_render_error`).
   - **Lock.** Un mensaje puede volver con su worker vivo: esperó su countdown o en el prefetch del worker, y eso también cuenta para `CELERY_VISIBILITY_TIMEOUT`. Esa copia encuentra el lock tomado y se re-encola cada `PIPELINE_LOCK_RETRY_SECONDS` (45 s) hasta `PIPELINE_LOCK_MAX_RETRIES` (8) veces (`render.lock_busy_retrying`); después termina sin tocar el proyecto (`render.skipped`). Ese margen supera el TTL del lock, así que el lock de un worker muerto vence antes.
   - **Re-encolado que el broker no acepta.** Si el `apply_async` del re-encolado falla (broker caído), la entrega no termina con ese error: con `acks_late`, Celery hace ack de una tarea que falló y el único mensaje del proyecto se perdería. `_publish_requeue` (en `tasks/shared.py`, el mismo que usa la ingesta) loguea `render.requeue_not_published` (`requeue=lock`), espera `REQUEUE_NOT_PUBLISHED_PAUSE_SECONDS` (5 s) y lanza `Reject(requeue=True)`: el broker recibe el mismo mensaje de vuelta, con su header sin cambios. Volver a lanzar el error lo perdería (ack por fallo) y `self.retry` publica otro mensaje, que falla igual y termina en `Reject(requeue=False)`. La pausa evita un loop caliente mientras el broker siga fallando. Si Redis tampoco acepta el reject, el mensaje sigue sin ack y vuelve después de `CELERY_VISIBILITY_TIMEOUT`.
   - **Contador en un header.** Los re-encolados por lock llevan su contador en el header `render_lock_retries` (`RENDER_LOCK_RETRIES_HEADER`), no en un kwarg: en un deploy escalonado, un worker con el código anterior ignora un header desconocido, pero fallaría con `TypeError` ante un kwarg desconocido. La tarea lo lee de `self.request.headers`.
   - **Al empezar.** Un proyecto `COMPLETED` con `final_export_r2_key` no se vuelve a renderizar: solo se liquida la reserva del render (`render.already_delivered`), un no-op si ya se cobró. Si no, solo renderiza un proyecto `RENDERING` cuya reserva del render siga `RESERVED` (o que no tenga una). Una copia que llega después de un fallo final, o de una reserva ya devuelta, termina sin renderizar (`render.skipped`): no hay render gratis.
   - **Al guardar.** Antes de guardar mira si el lock se perdió (`handle.lost`): en ese caso borra lo que subió y no guarda. Guarda solo sobre un proyecto que sigue `RENDERING` y sin `final_export_r2_key`, y crea el `VideoClip` final solo si ese `update` cambió una fila. Si no cambió ninguna, borra lo subido (`render.not_persisted`): otra copia ya entregó, o el proyecto falló mientras tanto.
   - **Workers muertos.** `metadata['render_unfinished_starts']` sube uno cuando un render empieza y baja uno cuando termina, entregado o con un error manejado. Lo que queda son renders cuyo worker murió (`render.restarted`). Cada inicio guarda también la hora en `metadata['render_started_at']`, en la misma escritura y con el lock tomado: la usa `recover_stuck_renders`. Si al empezar ya hay más de `RENDER_SEGMENTS_MAX_REDELIVERIES` (2), el proyecto falla con `render_worker_lost` y se devuelve la reserva: un render que siempre mata a su worker (un OOM) no vuelve para siempre. Una re-entrega que no llegó a renderizar (un corte del broker, un apagado del worker, el lock ocupado) no cuenta.
3. `_resolve_approved_segments` lee la columna `approved_segments` (o `metadata['approved_segments']` en proyectos viejos) y la valida con `validate_approved_segments`. Sin segmentos o con segmentos inválidos levanta `NonRetryableAIError` con código `no_approved_segments` o `invalid_approved_segments`.
4. Descarga `original_r2_key` de R2 a un directorio temporal, corta cada segmento, los concatena y aplica el mismo `get_layout_strategy` (con `editing_style` y las mismas opciones de cámara que los clips) y `_get_target_resolution`.
5. Los subtítulos usan el `text` de cada segmento aprobado con tiempos recalculados sobre el video final.
6. Escribe con preset `slow` y sube a `<project_id>/final`. En una sola transacción guarda `final_export_r2_key`, deja el proyecto `COMPLETED` y crea un `VideoClip` "VIDEO FINAL EDITADO": una re-entrega nunca encuentra la mitad. Cobra la reserva después de cerrar MoviePy y los archivos temporales.
7. **Errores** (`_handle_render_error`, con el lock tomado):
   - Si la exportación ya se guardó (por ejemplo, falló al cerrar MoviePy), el render cuenta como entregado: se cobra y no se reintenta.
   - Si quedan reintentos, `self.retry` a 60 s y el proyecto **sigue `RENDERING`**, con la reserva tomada. El reintento es una entrega nueva: no hereda el header del lock (`headers={}`).
   - En el último intento, con un `NonRetryableAIError`, con el soft time limit, o si el reintento no se pudo encolar (`Reject`, `render.retry_not_queued`): `_fail_render` lo marca `FAILED` (nunca sobre un proyecto `COMPLETED`), guarda el código en `pipeline_error_code` y devuelve la reserva si no hubo entrega.
   - Si el lock se perdió y quedan reintentos, reintenta sin tocar el proyecto: otra copia puede tenerlo. En el último intento falla igual (`_fail_render`, `render.lock_lost`): si no, el proyecto quedaría `RENDERING` con la reserva tomada. Es seguro aunque otra copia lo tenga, porque `_fail_render` nunca toca un proyecto `COMPLETED` y una entrega solo se guarda sobre uno `RENDERING`.
   - Si no pudo tomar el lock (Redis caído), nada corrió: reintenta o, en el último intento, falla igual. `_fail_render` es seguro sin el lock, porque una entrega solo se guarda sobre un proyecto `RENDERING`.
8. **Límite de tiempo.** `RENDER_SEGMENTS_SOFT_TIME_LIMIT` (3 h) lanza `SoftTimeLimitExceeded`: fallo final con reembolso, sin reintento. `RENDER_SEGMENTS_TIME_LIMIT` (soft + 300 s) mata al worker que lo ignoró. Celery hace ack del mensaje de una tarea que mató por tiempo, así que nada lo re-entrega: el proyecto lo levanta `recover_stuck_renders` (punto 9). Los dos quedan por debajo de `CELERY_VISIBILITY_TIMEOUT`.
9. **Renders trabados** (`recover_stuck_renders`, en `tasks/render_recovery.py`). Algunos casos no vuelven solos: el hard time limit; una re-entrega después de un corte del broker que después pierde su worker (el reject apunta a un delivery tag que el broker ya había restaurado); y un render que nunca se encoló (falló el `delay` de la aprobación). Todos dejan el proyecto `RENDERING` con la reserva `RESERVED`. Un hard kill entre guardar la exportación y cobrar la deja `COMPLETED` con la reserva `RESERVED`.
   - **Candidatos.** Proyectos `RENDERING` o `COMPLETED` cuya reserva del render (`metadata['render_reservation_id']`) sigue `RESERVED`, aprobados antes de los clips por segmento: uno con `render_clip_ids` nunca entra. No toca uno con el lock tomado, ni uno con algo en `RENDER_STUCK_AFTER_SECONDS` (por defecto, y como mínimo, el mayor de `RENDER_SEGMENTS_TIME_LIMIT` y `RENDER_CLIP_TIME_LIMIT`, + 15 min): un inicio (`render_started_at`), la aprobación (`created_at` de la reserva) o un re-encolado de esta rutina (`render_recovery_requeued_at`). Esos chequeos van antes de tomar el lock: un mensaje del render que llega en ese momento no pierde un reintento de lock. Un video completo nunca entra: renderiza con `render_clip_task` y no tiene reserva de render.
   - **Qué hace.** Toma el lock del proyecto y el lock de fila, y vuelve a decidir:
     - `COMPLETED` con `final_export_r2_key`: se entregó y no se cobró, así que cobra la reserva. Nunca la devuelve. Si el cobro no se hizo en esta llamada, la salida no dice `charged`: `already_settled` si otro lo liquidó, o `error=settle_failed` (con `render.settle_failed`) si la billetera falló.
     - `RENDERING` con más de `RENDER_SEGMENTS_MAX_REDELIVERIES` (2) inicios perdidos en `render_unfinished_starts`, la misma regla que aplica `render_video_segments` al empezar: `_fail_render` con `render_stuck`, `FAILED` y reserva devuelta.
     - `RENDERING` con `RENDER_RECOVERY_MAX_REQUEUES` (10) re-encolados de esta rutina ya hechos (`metadata['render_recovery_requeues_total']`): solo lo reporta (`render.recovery_reported`, `requeue_total_cap`). Nunca lo falla ni lo devuelve: decide un operador.
     - `RENDERING` sin render: lo re-encola y anota el re-encolado (cuenta seguida, total y hora). La primera vez, pasado `RENDER_STUCK_AFTER_SECONDS`. Si ese mensaje tampoco empieza, la ventana se duplica con cada re-encolado seguido (`metadata['render_recovery_requeues']`), hasta 24 h (`RENDER_RECOVERY_MAX_BACKOFF_SECONDS`); mientras la espera, cada corrida lo reporta (`render.recovery_not_started`, `never_started`). Un inicio posterior al último re-encolado pone la cuenta seguida en cero.
   - **Nunca falla un render que no empezó.** Su mensaje puede estar esperando un worker de render caído o con cola, y un paper edit `FAILED` no tiene vuelta atrás. Si todas las copias del mensaje se perdieron (por ejemplo, el broker se recreó), el próximo re-encolado lo trae de vuelta. Solo fallan, con reembolso, los renders que empezaron y perdieron su worker más veces que el tope. Un mensaje duplicado por un re-encolado no renderiza ni cobra dos veces.
   - **Cota.** Un render que empieza y muere se re-encola a lo sumo 2 veces antes de fallar. Uno que nunca empieza se re-encola con la ventana 1, 2, 4 y 8 veces el umbral (tope 24 h) y después una vez por día: con el umbral por defecto, los 10 re-encolados ocupan unos 8 días. El total también corta el caso que el tope de inicios no ve: un re-encolado que empieza, termina con un error manejado (cierra su inicio) y cuyo reintento se pierde, una y otra vez.
   - **Cuándo corre.** Cada 15 min desde `CELERY_BEAT_SCHEDULE` (`recover-stuck-renders`), y a mano o desde cron con `manage.py recover_stuck_renders --apply`. Operación en [07](07-capacidad-costos-y-operacion.md#operación-renders-trabados).

## Flujo: layouts

| `render_layout` | Clase | Caras | Qué hace |
|-----------------|-------|-------|----------|
| `fill` (también un valor desconocido) | `FillLayout` | Con `use_facetracking` | Recorte al aspecto destino. La x sigue la cara y la y queda centrada. Zoom 1,3 si la cara mide menos del 15 % del alto. |
| `fit` | `FitLayout` | No | Video completo sobre fondo negro. |
| `pip` | `FitLayout` | No | Igual que `fit`: no hay layout PiP propio, ni región de cámara. |
| `blurred` | `BlurredLayout` | Con `use_facetracking` | Fondo desenfocado (sigma 30) y oscurecido; primer plano al ancho, con recorte vertical que sigue la y de la cara. |
| `split` | `GamingLayout` | Con `use_facetracking`, solo en la región elegida y sin cámara manual | Cámara arriba (35 % del alto) según la [cámara](#cámara-región-y-encuadre-manual); gameplay abajo (65 %) según `gameplay_position`. |
| `versus` | `VersusLayout` | No | Mitad izquierda arriba y mitad derecha abajo, cada una recortada al aspecto de su panel con al menos el 60 % de su alto. La cámara manual encuadra las dos. |
| `active` | `ActiveSpeakerLayout` | Siempre | Sigue a quien habla. Sin caras, o ante cualquier error, recorte centrado. |
| `guided_zoom` | `GuidedZoomLayout` | No | El encuadre va al texto en pantalla que se nombra. Opt-in, con `AI_GUIDED_ZOOM_ENABLED`. Ver [zoom guiado](#flujo-zoom-guiado-por-lo-que-se-dice). |
| `auto` | `AutoLayout` | Siempre | Un layout por escena. Solo con `AI_AUTO_LAYOUT_ENABLED` ([diseño automático por escena](#flujo-diseño-automático-por-escena-layout-auto)). |

- `BaseLayout.tracking_fps` devuelve `sampling_fps(editing_style)`: cada layout que sigue caras muestrea según el estilo de edición (ver la tabla de muestreo más abajo).
- `ActiveSpeakerLayout` no mira `use_facetracking`: siempre llama a `FaceTracker().track_faces`, porque sin caras no sabe quién habla. En C1, con el layout "Quien habla" el switch "Seguir caras" se muestra prendido y deshabilitado. La vista previa (`render_preview`) pasa `static=True` a `compose_clip`: ningún layout sigue caras ni hablante, y `active` usa directamente `_centered`. El render final no cambia. Si no hay tracks o el camino queda vacío, usa `_centered`. Cualquier excepción registra `layout.active_speaker_failed` y también cae en `_centered`. El encuadre usa todo el alto de la fuente con el aspecto destino y mueve la x con `path.get_at(t)`; registra `layout.active_speaker`.
- `VideoProject.speaker_tracking` no se lee en el render: seguir a quien habla es el layout `active`. Por eso, al crear, `speaker_tracking=true` sin `render_layout` ni `layout` en el pedido deja `render_layout='active'` (`VideoProjectSerializer.create`). Prompt-to-Edit hace lo mismo en `ConfigValidator` ([ver 04-prompt-to-edit](04-prompt-to-edit.md#qué-puede-pedir-un-prompt)). Un layout explícito siempre gana.
- `gameplay_position` elige la franja vertical del gameplay cuando la fuente es más ancha que el panel: `left`, `center` o `right`. Cualquier otro valor es el centro. El análisis de movimiento que elegía la franja sola (`GameplaySaliencyDetector`) se quitó: con las opciones del modelo no había forma de pedirlo.

### Cámara: región y encuadre manual

Solo `split` y `versus` tienen una región de cámara. Los demás layouts (`fill`, `fit`, `pip`, `blurred`, `active`) no leen `camera_selection_position` ni la cámara manual. El render de clips, la vista previa y el paper edit pasan las mismas opciones.

**Cámara manual** (`ManualCamera.from_coords`). Está activa solo si alguno de `manual_camera_x`, `manual_camera_y` o `manual_camera_zoom` cambió de su default (0,5, 0,2 y 1). Con los tres en el default, el layout encuadra como siempre.

- `x` e `y` (de 0 a 1) son el centro del recorte. Un valor fuera de rango se lleva al borde; uno que no es un número cuenta como el default.
- El zoom va de 1 a `MAX_ZOOM` (4). Zoom 1 es el tamaño del recorte que el layout usa sin seguir caras (`camera_size` con un tercio del alto en `split`, `versus_size` en `versus`). Sin seguir caras, prender la cámara manual mueve el encuadre sin alejarlo; con seguir caras, el zoom 1 es el del encuadre sin caras, así que puede quedar más abierto o más cerrado que el recorte que seguía la cara. Zoom 2 es la mitad de ancho y de alto.
- `manual_box` centra el recorte en (x, y) y lo corre hasta que entra entero en la fuente (o en la mitad, en `versus`).

**`split`** (`GamingLayout._camera`) elige el recorte de la cámara en este orden:

```mermaid
flowchart TD
    A["Panel de cámara de split"] --> B{"Cámara manual activa?"}
    B -- "sí" --> C["manual_box: tamaño de camera_size dividido por el zoom, centrado en x e y, sin seguir caras"]
    B -- "no" --> D["preset_region(camera_selection_position)"]
    D --> E{"use_facetracking?"}
    E -- "sí" --> F["FaceTracker.generate_path solo dentro de la región"]
    F --> G["tracked_box: 2,2 alturas de cara, sigue la cara y queda dentro de la fuente"]
    E -- "no" --> H["static_box: recorte fijo centrado en la región y en el alto"]
```

- `preset_region`: `left` es la mitad izquierda, `right` la mitad derecha y `center` (o cualquier otro valor) toda la fuente.
- Con `use_facetracking`, el detector solo ve la región (`clip.cropped`), así una cara del gameplay no se lleva la cámara. El recorte sigue la cara y puede salir de la región, pero no de la fuente. Sin caras en la región, el camino queda en su centro.
- Sin seguimiento, el recorte tiene el tamaño de siempre (`camera_size`: 2,2 veces un tercio del alto, con el aspecto del panel) y se centra en la región. Desde una fuente 16:9 a 9:16 ese recorte es más ancho que media fuente, así que `left` y `right` quedan pegados a cada borde.
- Con `center` y la cámara manual en el default, el panel es el mismo de antes: recorte centrado, o el que sigue la cara principal de todo el cuadro.
- Con cámara manual, `layout.split_camera mode=manual` queda en el log.

**`versus`** (`versus_boxes`) pone la mitad izquierda de la fuente arriba y la derecha abajo.

- `versus_size`: cada mitad se recorta con el aspecto de su panel, pero nunca con menos del 60 % de su alto (`VERSUS_MIN_HEIGHT`). Un panel ancho (1:1, 16:9) dejaría una franja fina y cortaría las cabezas; ahí el recorte conserva el 60 % y `pane_size` lo encaja en el panel con negro a los costados.
- Si el recorte con el aspecto del panel queda a menos de un 3 % por debajo de ese piso (`VERSUS_FLOOR_TOLERANCE`), se usa tal cual y el panel queda lleno: el piso solo agregaría unas columnas negras. Pasa, por ejemplo, con una fuente 1440 × 1080 en 9:16, que conserva 638 de 1080 (59 %).
- Sin cámara manual, el recorte va centrado en el ancho de la mitad y a la altura del 40 % (`VERSUS_CENTER_Y`), corrido hasta que entra: las caras suelen estar arriba.
- Antes cada mitad entera se escalaba por el alto y el panel no llenaba el ancho (por ejemplo, 284 de 360 px en 9:16).
- La cámara manual encuadra las dos mitades igual: `x` e `y` se miden dentro de cada mitad, el zoom divide el tamaño de `versus_size` y el recorte no sale de la mitad.

| Fuente 1920 × 1080, salida 1080p | Recorte de cada mitad (960 de ancho) | Panel |
|----------------------------------|--------------------------------------|-------|
| 9:16 (paneles de 608 × 540) | 852 de alto (79 %), desde y = 6 | Lleno |
| 1:1 (paneles de 1080 × 540) | 648 de alto (60 %), desde y = 108 | 800 × 540, con negro a los costados |
| 16:9 (paneles de 1920 × 540) | 648 de alto (60 %), desde y = 108 | 800 × 540, con negro a los costados |
- `camera_selection_position` y `gameplay_position` no se usan en `versus`: siempre hay dos personas, una por mitad.

## Flujo: diseño automático por escena (layout `auto`)

Una charla o un tutorial 16:9 alterna entre una persona a cámara, dos personas y pantallas (diapositivas, código). Con un solo layout para todo el clip, seguir la cara recorta las diapositivas y el fondo desenfocado desperdicia las partes habladas. El layout `auto` («Automático (IA)» en la web) parte cada clip en escenas y arma cada una con el layout que le conviene. Todo el análisis corre en el worker de render: **no llama a ningún proveedor de IA** ni gasta cuota de LLM.

Es optativo y nunca es el default. Lo habilita `AI_AUTO_LAYOUT_ENABLED` (default `False`):

- Apagado, `GET /api/v1/pricing/` devuelve `auto_layout_enabled: false`, la web no muestra la opción y `VideoProjectSerializer` rechaza `render_layout='auto'` (y el alias `layout`) con 400 y código `auto_layout_disabled`, al crear, en el PATCH y en `rerender`.
- Un proyecto que ya tiene `auto` lo conserva si después se apaga: se sigue renderizando así y puede cambiar a otro layout, pero no volver a `auto`.
- Prompt-to-Edit no lo elige: `auto` no está en `LayoutValue`.
- En la web, «Nuevo proyecto» y el diálogo de rerender arman sus opciones con la misma lista (`availableLayouts` de `new-project-config.ts`, con los dos flags de `/pricing/`). El diálogo siempre incluye el layout que el proyecto ya tiene.

Se cobra como cualquier layout y `rendered_style` y `style_outdated` lo tratan como un valor más de `render_layout`. El código está en `services/layout_auto/`; el render solo lo conoce por `LAYOUT_REGISTRY['auto']`, así que el render de clips, la vista previa y el paper edit lo usan sin cambios.

```mermaid
flowchart TD
    A["AutoLayout.apply(clip)"] --> B["detect_scenes: cortes y fundidos, mínimo 2 s"]
    B --> C["classify_scene: caras y pantalla, 5 cuadros por escena"]
    C --> D["plan_scenes: un layout por escena, vecinas iguales unidas"]
    D --> E["compose: cada tramo con su layout, concatenados"]
    E --> F["Audio del clip entero y subtítulos sobre el resultado"]
    A -- "el análisis falla" --> G["blurred para todo el clip"]
```

1. **Escenas** (`scenes.py`). `detect_scenes` muestrea el clip a `SAMPLE_FPS` (4 por segundo) y compara una firma de cada cuadro (gris, 64 x 36) con la anterior. Una diferencia media de `HARD_CUT_THRESHOLD` (0,10) o más es un corte: una persona hablando da entre 0,005 y 0,03, y pasar de una cara a una diapositiva, 0,5. Un fundido no tiene un cuadro donde todo cambia: se detecta comparando con la muestra de `SOFT_WINDOW_SECONDS` (1 s) atrás, con `SOFT_CUT_THRESHOLD` (0,18). El instante de un corte se afina por bisección (`refine_cut`) hasta `REFINE_TOLERANCE_SECONDS` (0,0001 s) y se lleva al comienzo exacto del cuadro de la fuente (`k / fps`), así ningún cuadro de la escena nueva sale con el layout de la anterior, a 24, 25, 30 o 60 fps. Si el clip arranca entre dos cuadros de la fuente, queda el instante de la bisección. `split_scenes` descarta un corte a menos de `MIN_SCENE_SECONDS` (2 s) del anterior, del comienzo o del final: ninguna escena dura menos y el diseño no parpadea. Un clip de menos de 4 s es una sola escena.
2. **Caras** (`classify.detect_faces`). Usa el detector de MediaPipe del seguimiento de caras (`FaceTracker.detect`), sobre `FRAMES_PER_SCENE` (5) cuadros de cada escena. El detector achica lo que recibe a un cuadrado chico: sobre el cuadro 16:9 entero una cara sale deformada y con puntaje bajo (0,5), y la de una cámara web en una esquina no se ve. Por eso mira ventanas cuadradas que se pisan (`face_windows`): primero del alto del cuadro y, solo si no hay ninguna cara, de la mitad. Cuenta una cara desde `MIN_FACE_SCORE` (0,6; las reales dan 0,85 o más) y `MIN_FACE_HEIGHT_RATIO` (4 % del alto). La escena tiene la mediana de caras de sus cuadros.
3. **Pantalla** (`classify.screen_features`). Dos medidas del cuadro en gris a 320 px de ancho, fuera de las personas (cada cara con su cabeza y hombros se excluye, `person_box`):
   - `flat_ratio`: parte de los bloques de 8 x 8 px casi uniformes (desvío menor que `FLAT_BLOCK_STD`, 3). Una diapositiva o un editor tienen fondos lisos grandes.
   - `edge_ratio`: parte de los píxeles con un salto de brillo de `SHARP_EDGE_DELTA` (40) o más respecto del vecino. El texto y las líneas son bordes finos de mucho contraste.

   Es pantalla con `flat_ratio` ≥ `SCREEN_MIN_FLAT_RATIO` (0,40) y `edge_ratio` ≥ `SCREEN_MIN_EDGE_RATIO` (0,010), en más de la mitad de los cuadros. Con una cara grande (`LARGE_FACE_HEIGHT_RATIO`, 15 % del alto: la persona es el plano) hace falta la densidad de bordes de un texto (`SCREEN_MIN_EDGE_RATIO_LARGE_FACE`, 0,08): una pared lisa con un estante también da fondo liso y algunos bordes. Valores medidos en la fuente de prueba (1280 x 720): diapositiva con título y cinco líneas, `flat` 0,59 a 0,65 y `edge` 0,12 a 0,15; persona con fondo liso y objetos, 0,75 y 0,04; dos personas con banderas detrás, 0,08 y 0,20.
4. **Elección** (`choose.choose_layout`):

   | Caras | Pantalla | Layout de la escena |
   |-------|----------|---------------------|
   | 0 | sí o no | `blurred` (`BlurredLayout`): el cuadro entero al ancho sobre fondo desenfocado. Nada se recorta. |
   | 1 | no | `fill` (`FillLayout`) con seguimiento de cara. |
   | 2 o más, una en cada mitad del cuadro | no | `versus` (`VersusLayout`): la mitad izquierda arriba y la derecha abajo. |
   | 2 o más, del mismo lado | no | `fill` con seguimiento: sigue a la cara principal. |
   | 1 o más | sí | `screen_face` (`ScreenFaceLayout`): el contenido entero arriba y la cara abajo. |

   Dos escenas vecinas con el mismo layout se unen (`plan_scenes`): el seguimiento de cara es uno solo. Dos `screen_face` se unen solo si la cara está en el mismo lugar.
5. **`screen_face`** es la única composición propia, hecha con piezas existentes. `pip` y `reaction` recortan el contenido al aspecto de su panel, y en 9:16 una diapositiva pierde los costados. Acá el contenido ocupa el 55 % de arriba con `BlurredLayout` (entero, al ancho) y la cara el 45 % de abajo (`SCREEN_FACE_CAMERA_SHARE`) con la cámara de `split` (`camera_size`, `tracked_box`). La cámara busca la cara solo en un cuadrado de 5 caras de lado alrededor de la que encontró la clasificación (`face_region`): ahí el detector ve una cámara web chica, y si no la ve, el recorte queda fijo en ese lugar.
6. **Armado** (`AutoLayout.compose`). Cada escena se arma con su layout sobre su tramo de la fuente (`clip.subclipped`) y los tramos se concatenan. Los tramos cubren el clip entero sin huecos. Cada tramo pasa por `fast_composite.for_encoding` antes de concatenarse (vía rápida y sin máscara, con los mismos píxeles): concatenados ya no son un composite que el render pueda acelerar desde afuera. `RENDER_FAST_COMPOSITE=False` lo apaga también acá. El audio es el del clip original, sin cortes. Los subtítulos los pone `compose_clip` después, sobre el clip armado, con las mismas garantías de `fit_subtitle`. Con una sola escena no hay concatenación.

`AutoLayout` no lee `use_facetracking` (como `active`): seguir la cara es parte del diseño, y la web muestra el switch «Seguir caras» prendido y deshabilitado. Tampoco lee la cámara manual, `camera_selection_position` ni `gameplay_position`. Con `static=True` (la vista previa) las escenas se eligen igual y cada layout usa su recorte fijo. Registra `layout.auto scenes=<n> plan=<layout>:<inicio>-<fin>,...` (solo números y nombres de layout).

**Costo de tiempo.** El análisis suma unos 0,3 s por segundo de clip en una máquina de 4 CPU (20 s de clip con 4 escenas: 6 s). Lo más caro es la segunda pasada de ventanas chicas en las escenas sin caras.

**Límites conocidos.**

- El detector es el de corto alcance de MediaPipe: una cara de perfil, tapada o muy lejos no se cuenta. La escena queda sin caras y sale con `blurred`: se ve entera, pero sin acercar a la persona.
- Una persona grande delante de una pantalla con poco texto (cara de 15 % del alto o más y `edge_ratio` menor que 0,08) cuenta como una persona sola: `fill` sigue la cara y recorta la pantalla.
- Una persona chica en un cuarto de paredes lisas con objetos puede contar como pantalla: sale con `screen_face`, que no recorta nada.
- `versus` no sigue caras: muestra cada mitad de la fuente. Dos personas que no están una en cada mitad salen con `fill`.
- Un cambio de escena a menos de 2 s de otro se ignora: ese tramo corto sale con el layout de la escena vecina.
- Una foto de una cara dentro de una diapositiva cuenta como cara.
- El plan no se guarda: cada render lo calcula de nuevo. Dos renders del mismo clip dan el mismo plan.
- Si el análisis falla (`layout.auto_failed`), el clip entero sale con `blurred`. El render no falla. Si el detector falla en una escena, esa escena cuenta 0 caras y queda `layout.auto_detector_failed start=<s> end=<s> frames=<n> error=<clase>`, una vez por escena. El límite de tiempo de la tarea (`SoftTimeLimitExceeded`, `TimeLimitExceeded`) nunca se traga: corta el render.

## Flujo: face tracking v2

1. **Detector compartido.** `get_face_detector(min_detection_confidence=0.5)` carga una sola vez por proceso (y por confianza, redondeada a 3 decimales) el `FaceDetector` de MediaPipe con `face_detector.tflite`. Lo envuelve en `_SharedDetector`, que serializa las llamadas con un lock (MediaPipe no es thread-safe) y cuyo `close()` no hace nada. Una carga fallida también se recuerda: se registra `face_tracker.detector_failed` una vez y no se reintenta en cada clip.
2. **Muestreo.** `FaceTracker.track_faces(clip, fps)` toma frames en `0, 1/fps, 2/fps...` y `detect` convierte cada detección con caja positiva en una `Detection(t, x, y, w, h, score)` en píxeles. Un frame que falla cuenta como sin caras (se loguean los 3 primeros con `face_tracker.frame_failed`).
3. **Asociación** (`IoUTracker`, voraz, mejor par primero). Una detección continúa un track si su caja se superpone con la última (IoU ≥ 0,2) o, ante un movimiento rápido, si su área está entre la mitad y el doble de la anterior y su centro se movió como máximo 0,75 tamaños de cara. Un track sobrevive `max_missed` muestras sin detección (`max(2, round(fps × 1,5))`, unos 1,5 s: una cabeza girada, una mano delante); después la cara recibe un id nuevo. Los tracks con menos de 2 detecciones (`min_hits`) son ruido y no se reportan.
4. **Cara principal.** `FaceTracks.primary()` es la de mayor `importance()` = cantidad de detecciones × √(área media); a igualdad, la de id menor.
5. **Camino.** `generate_path` devuelve `framing_path()` (o el centro del frame si no hay detector, no hay caras o algo falla). `framing_path` es `path_following` sin cara preferida; `ActiveSpeakerLayout` usa `path_following(speaker_at(timeline))`.
6. **Por frame.** Los layouts leen `path.get_at(t)`, que interpola linealmente entre los puntos del camino. `get_average_size()` devuelve la mediana de ancho y alto, que usan `FillLayout` y `GamingLayout` para el zoom y el tamaño del recorte.

```mermaid
flowchart TD
    A["Muestra t de sample_times"] --> B{"preferred(t) es un id y esa cara está en pantalla en t?"}
    B -- "sí" --> C["Elegir la cara preferida (hablante activo)"]
    B -- "no" --> D["Recorrer las caras por importance() de mayor a menor, a igualdad id menor"]
    D --> E{"Alguna tiene punto en t (su tramo, huecos interpolados)?"}
    E -- "sí" --> F["Elegir la primera: la principal gana siempre que esté"]
    E -- "no" --> G["La muestra queda sin punto"]
    C --> H["Agrupar muestras seguidas de la misma cara en tramos"]
    F --> H
    G --> H
    H --> I["Suavizar cada tramo por separado con EMASmoothing"]
    I --> J{"El tramo cambia de cara respecto del anterior?"}
    J -- "sí" --> K["Punto con la cara anterior 1 ms antes del tramo: corte, no paneo"]
    J -- "no" --> M["TrackingPath final"]
    K --> M
```

- "En pantalla" es el tramo de la cara entre su primera y su última detección, con los huecos cortos rellenados por `interpolate_gaps` (interpolación lineal en los tiempos muestreados, en lugar de quedarse quieto y saltar).
- Un cambio de plano o de persona mueve la cámara a la cara que está, en vez de dejar un encuadre vacío sobre la principal ausente.
- `EMASmoothing(alpha=0.35, bidirectional=True)` aplica una media móvil exponencial hacia adelante y otra hacia atrás, que cancela el retraso de una sola pasada (la cámara no queda detrás de la cara). Antes de suavizar refleja la serie de forma impar en ambos extremos (`ceil(3 / alpha)` puntos, como máximo la longitud − 1), así un paneo constante sigue recto en los bordes. Se aplica a x, y, ancho y alto; con menos de 3 puntos no suaviza.

### Muestreo adaptativo

Más muestras por segundo siguen mejor un corte rápido pero cuestan tiempo de detector por clip (`SAMPLING_FPS`):

| `editing_style` | Muestras por segundo |
|-----------------|----------------------|
| `dynamic`, `hormozi` | 3.0 |
| `vlog`, `custom` | 2.0 |
| `minimalist` | 1.5 |
| otro o vacío | `DEFAULT_SAMPLING_FPS` = 2.0 |

### Requisito de sistema: libEGL y libGLES

MediaPipe crea sus imágenes (`mp.Image`) con EGL/GLES aunque corra en CPU. El [Dockerfile](../../back/Dockerfile) instala `libegl1` y `libgles2` en la etapa `base` por eso (además de `libgl1`). Sin ellas, cada frame falla. `track_faces` lo distingue de un clip sin caras: si fallaron todas las muestras, registra el error `face_tracker.all_frames_failed samples=<n>`. El render no falla: el camino cae al centro del frame (`face_tracker.no_faces`) y el layout `active` al recorte centrado. Hay que buscar ese evento en los logs del worker para detectarlo.

## Flujo: quién habla

```mermaid
flowchart TD
    S["SpeakerTrackingEngine.timeline(clip, faces)"] --> A{"Cuántas caras hay?"}
    A -- "ninguna" --> Z0["Lista vacía: el layout usa el recorte centrado"]
    A -- "una" --> Z1["Un solo turno con la cara principal"]
    A -- "dos o más" --> B{"Hay audio y no tiene voz en ningún frame?"}
    B -- "sí" --> Z1
    B -- "no" --> C["activity() mide la boca de cada cara 4 veces por segundo"]
    C --> W["Ventanas de 1 s en orden, current empieza en la cara principal"]
    W --> D{"Alguna cara tiene muestras en la ventana?"}
    D -- "no" --> K["Mantener current"]
    D -- "sí" --> E{"current tiene muestras en la ventana?"}
    E -- "no, salió de cuadro" --> F{"Hay voz (min_speech) y el líder llega a min_activity?"}
    F -- "sí" --> G["current pasa al líder"]
    F -- "no" --> H["current pasa a la cara visible más importante"]
    E -- "sí" --> I{"Hay voz, el líder es otro, llega a min_activity y mueve la boca 1,5 veces más que current?"}
    I -- "sí" --> G
    I -- "no" --> K
    G --> M["Etiquetar la ventana con current"]
    H --> M
    K --> M
    M --> N["_merge_same y _merge_short: turnos de menos de 1,5 s se unen al vecino"]
```

1. **Voz** (`speech_activity`). Lee el audio del clip a 16 kHz en lecturas de 1 s (`buffersize=16000`): con lecturas más largas a una tasa remuestreada, el lector de MoviePy devolvía muestras erróneas (repetía una sola). Calcula el RMS cada 50 ms y marca voz cuando supera `piso + 0,25 × (pico − piso)`, con piso = percentil 20 y pico = percentil 95. Un clip en silencio da todo falso; un nivel que nunca cambia (música de fondo, un tono) da todo verdadero y la decisión queda en la boca. Sin audio, o si la lectura falla (`speaker.audio_failed`), devuelve `None` y no se filtra por voz.
2. **Boca** (`activity` y `mouth_activity`). Cada 0,25 s (`sample_rate` = 4) compara el frame en `t` con el de `t + 0,1 s` (`pair_gap`) dentro de la caja de cada cara en pantalla. El puntaje es el cambio medio en la zona de la boca (62–95 % del alto de la cara, 25–75 % del ancho) menos el cambio en la parte superior (10–45 %): mover la cabeza o un cambio de luz no cuentan como hablar. Solo convierte a gris los píxeles de la cara. Se saltean las muestras sin voz alrededor; una cara fuera de su tramo no tiene muestras.
3. **Decisión por ventana** (`_label_windows`, diagrama). El líder es la cara de mayor puntaje medio (a igualdad, id menor). Hay voz si al menos el 30 % de la ventana (`min_speech`) tiene voz, o si no hay audio. Si quien tiene la cámara sale de cuadro, la toma el líder si se mueve claramente y hay voz; si no, la cara visible más importante.
4. **Turnos cortos** (`_merge_short`). Un turno de menos de `min_segment` (1,5 s) se une a su vecino más largo. Los turnos del medio y los más cortos van primero, para que dos turnos cortos en un borde no se sumen en uno que pase el mínimo.
5. **Salida.** Una lista `[(inicio, fin, face_id)]`; `speaker_at(timeline)` la convierte en `t → face_id` (desde el final del último turno, la cara de ese turno; fuera del timeline, `None`). `path_following` la usa como cara preferida, con un corte en cada cambio. Registra `speaker.timeline faces=<n> segments=<n>`.

Parámetros del constructor de `SpeakerTrackingEngine` (sin settings, se ajustan con la revisión del piloto): `sample_rate=4.0`, `pair_gap=0.1`, `window=1.0`, `switch_margin=1.5`, `min_activity=1.0`, `min_speech=0.3`, `min_segment=1.5`.

## Flujo: zoom guiado por lo que se dice

Layout `guided_zoom` («Zoom guiado (IA)»), para charlas y tutoriales con diapositivas, código o diagramas: un clip 9:16 no muestra legible una pantalla 16:9 entera, así que el encuadre se mueve al texto en pantalla que el hablante nombra. Cuando dice «el balanceador de carga», el cuadro va a la caja que dice «Balanceador de carga / Load balancer».

**Es opt-in y está apagado por defecto.** Con `AI_GUIDED_ZOOM_ENABLED` en falso:

- la API rechaza el layout con un 400 (`GUIDED_ZOOM_DISABLED`) en la creación, en el alias `layout`, en el PATCH del proyecto y en `rerender` (`VideoProjectSerializer.validate_render_layout` y `_validate_layout_alias`), antes de reservar nada;
- `GET /api/v1/pricing/` devuelve `guided_zoom_enabled: false` y la web no muestra la opción;
- un proyecto que ya lo tenía se renderiza con el encuadre por defecto, sin leer la pantalla.

Nunca es el layout por defecto, y Prompt-to-Edit no lo puede elegir: no está en `LayoutValue`.

No llama a ningún LLM. Lee la pantalla con Tesseract en el worker y usa los tiempos por palabra que ya tiene `transcript_data`. Se cobra como cualquier layout, y `rendered_style` / `style_outdated` lo tratan como a cualquier valor de `render_layout`.

El código está en `services/guided_zoom/` y la estrategia en `layouts/guided_zoom.py`. `RenderEngine.compose_clip` le pasa las palabras del clip (`set_spoken_words`, con `_slice_segments`): es el único cambio en el motor de render.

1. **Lectura (`ocr.py`, `render.read_keyframes`).** Un keyframe por segundo del clip (`KEYFRAME_SECONDS`), con un tope de `MAX_KEYFRAMES`: en un clip más largo se espacian. `ocr.read_frame` llama a `tesseract stdin stdout -l spa+eng --psm 11 tsv` y se queda con las palabras con confianza de `MIN_CONFIDENCE` o más, con su caja. Un keyframe casi igual al anterior (la diapositiva sigue) reusa su lectura. Se comparan por zonas (`frame_difference`, una grilla de 8 x 8): una línea que se suma a la misma diapositiva cambia mucho su zona y se vuelve a leer. Cada lectura se guarda en el caché de Django por el hash del frame leído (`frame_key`, 24 horas): un rerender o un clip que se pisa con otro no vuelve a leer.
2. **Líneas y objetivos (`matching.build_lines`).** Las palabras de una misma fila y cercanas son una línea. El objetivo de una línea es su caja unida con la línea de arriba y la de abajo del mismo bloque: una etiqueta de dos líneas se encuadra entera, y de una lista larga entran tres líneas.
3. **Coincidencia (`matching.score_lines`).** Los tokens van en minúsculas y sin acentos, sin palabras vacías ni números sueltos; un plural coincide con su singular y dos palabras largas casi iguales también (una mala lectura del OCR). A cada momento cuentan las palabras dichas desde `LOOK_BEHIND_SECONDS` antes hasta `LOOK_AHEAD_SECONDS` después. Pesa más la palabra recién dicha, la que está en pocas líneas de la pantalla y dos palabras seguidas.
4. **Elección con histéresis (`matching.pick_targets`).** Un objetivo se toma con `MIN_SCORE`. Dura al menos `MIN_DWELL_SECONDS`. Otro lo reemplaza solo si puntúa `SWITCH_RATIO` veces más. Tras `IDLE_SECONDS` sin nombrarlo, o si ya no está en pantalla, vuelve el encuadre por defecto, salvo que otro objetivo llegue antes de `MIN_IDLE_GAP_SECONDS`.
5. **Cámara (`camera.py`).** `window_for` arma una ventana con el aspecto de salida que contiene el objetivo con margen (`MARGIN`). No acerca más de `MAX_UPSCALE` píxeles de salida por píxel de la fuente (el texto no se pixela) ni más de `MAX_ZOOM` veces el encuadre por defecto, y queda dentro del frame. `build_path` va de una ventana a la otra con un resorte amortiguado (sin rebote ni saltos) y con velocidad máxima (`MAX_PAN_SPEED`, `MAX_ZOOM_SPEED`). Un objetivo que ya entra en la ventana actual, con un zoom parecido, no mueve la cámara.
6. **Dibujo (`render.render_window`).** Cada frame sale con `cv2.warpAffine` al tamaño exacto del proyecto. Es subpíxel: un paneo lento no tiembla. Los subtítulos se queman después, como en cualquier layout.

**Encuadre por defecto.** Es la fuente entera ajustada al ancho, sobre su copia desenfocada y oscurecida (como `blurred`). Se usa cuando nada coincide, sin transcripción, en la vista previa (`static=True`, que no lee la pantalla), si falta el binario de Tesseract (`guided_zoom.ocr_unavailable`) o si una lectura falla o tarda más de `TIMEOUT_SECONDS` (`guided_zoom.ocr_failed`). El OCR nunca hace fallar un render. Si leer un clip pasa de `OCR_BUDGET_SECONDS`, se sigue con lo leído (`guided_zoom.ocr_budget_exceeded`). Cualquier otro error al armar el recorrido (leer, cruzar o calcular la cámara) también deja el encuadre por defecto, con `guided_zoom.plan_failed error=<clase>`. Lo único que no se traga es el límite de tiempo de la tarea (`reraise_time_limit`): ese corta el render. Con un plan armado queda `guided_zoom.planned keyframes=<n> targets=<n>`.

**Privacidad.** Los logs llevan solo cantidades y clases de error, nunca el texto leído. El caché guarda las palabras en pantalla de cada keyframe por 24 horas (`CACHE_SECONDS`): alcanza para los rerenders de una sesión de trabajo.

**Límites conocidos.**

- No traduce: si el hablante dice «balanceador de carga» y la pantalla solo dice «Load balancer», no coincide.
- Una palabra sola y poco común alcanza para mover el encuadre: una mención de pasada puede moverlo.
- Solo lee texto impreso y nítido. No lee manuscrita, texto muy chico ni logos.
- Una ventana 9:16 angosta sobre una fuente 16:9 muestra la columna entera: también entra lo que está arriba y abajo del objetivo.
- Mira el texto, no las caras: si hay una cámara del hablante, no la sigue.
- Leer suma tiempo de render: decodificar un keyframe por segundo (parecido al face tracking) y cerca de 1 s de Tesseract por diapositiva distinta.
- El paper edit (`render_video_segments`) arma el layout sin pasar por `compose_clip` y no le pasa las palabras: con `guided_zoom` sale con el encuadre por defecto.

### Requisito de sistema: Tesseract

El [Dockerfile](../../back/Dockerfile) instala `tesseract-ocr`, `tesseract-ocr-spa` y `tesseract-ocr-eng` en la etapa `worker` (unos 30 MB), y el CI también. Se usa el binario, sin paquete de Python. Los idiomas de `AI_GUIDED_ZOOM_OCR_LANGS` tienen que estar instalados.

## Flujo: resolución y formato de salida

`RenderEngine._get_target_resolution(aspect_ratio, resolution)` toma el alto de `RESOLUTION_HEIGHTS` según `metadata['render_resolution']` y calcula el ancho según el formato, forzando dimensiones pares para H.264 (`ensure_even`):

| `render_resolution` | 9:16 | 1:1 | 16:9 |
|---------------------|------|-----|------|
| `720p`, ausente o desconocido (`DEFAULT_HEIGHT`) | 406 × 720 | 720 × 720 | 1280 × 720 |
| `1080p` | 608 × 1080 | 1080 × 1080 | 1920 × 1080 |
| `4K` | 1216 × 2160 | 2160 × 2160 | 3840 × 2160 |

- `metadata['render_resolution']` lo escribe el pedido de creación (campo `render_resolution`, cobrado y comparado con el plan) o Prompt-to-Edit, cuyo `ConfigValidator` descarta un tier que el plan no permite o que sube el precio ([ver 04-prompt-to-edit](04-prompt-to-edit.md)). Sin la clave, el precio (`_pricing_resolution`, [ver 01-creacion-de-proyecto](01-creacion-de-proyecto.md)) y el render usan `720p`: nunca se entrega más de lo que se cobró.
- **Formato cuadrado.** Hasta la migración `0009_square_aspect_ratio` el cuadrado se guardaba como `'1:Post'`, pero el render solo conoce `'1:1'`: cualquier otro valor cae en 9:16, así que los proyectos cuadrados salían verticales. La migración convierte las filas a `'1:1'`. El serializer sigue aceptando `'1:Post'` y lo guarda como `'1:1'` (`validate_aspect_ratio` con `LEGACY_ASPECT_RATIOS`), y `ProjectConfig` hace lo mismo con lo que devuelve el parser de Prompt-to-Edit.
- `FillLayout` y `ActiveSpeakerLayout` terminan con `resized(new_size=(target_w, target_h))`: con ancho y alto por separado MoviePy 2 podía dar un ancho impar.

## Cuánto tarda un render

Un render son tres procesos: un FFmpeg que decodifica la fuente, Python (MoviePy) que arma cada cuadro, y otro FFmpeg que codifica con x264. Python usa un solo núcleo: lo que tarda por cuadro es el techo de todo el render.

**Qué se medía antes.** Con subtítulos o marca de agua, más de la mitad del tiempo de Python se iba en componer:

- `CompositeVideoClip` mezcla cada capa sobre el cuadro entero: pasa el fondo a RGBA y arma una imagen transparente del tamaño del cuadro por cada capa con máscara, aunque la capa sea un subtítulo de tres palabras o el logo de una esquina.
- Todo `CompositeVideoClip` tiene una máscara propia (la mezcla, en decimales, de las máscaras de sus capas). El compuesto de arriba la calcula en cada cuadro: la marca de agua, la de los subtítulos; los subtítulos, la de un layout con paneles. Siempre da 1 en todo el cuadro.
- Al escribir, MoviePy calcula además la máscara del clip final en cada cuadro y le manda a FFmpeg un canal alfa, que FFmpeg descarta: el archivo es `yuv420p`, sin transparencia.

**Qué hace ahora** `for_encoding` ([services/fast_composite.py](../../back/apps/videos/services/fast_composite.py)), que `RenderEngine.render_clip` llama justo antes de escribir:

1. `accelerate` le pone a cada `CompositeVideoClip` del clip (la marca de agua, los subtítulos, un layout con paneles) una función de cuadro que hace las mismas operaciones solo donde cambian algo. Una capa sin máscara, o con una máscara que vale 1 en todo su tamaño, se copia en su lugar. Una capa con máscara se mezcla con `Image.alpha_composite` de Pillow, como hace MoviePy, pero solo sobre su rectángulo.
2. Sabe que una máscara vale 1 sin calcularla: es la imagen constante de unos que MoviePy le da a un clip sin máscara, o la de un compuesto cuya primera capa cubre todo el cuadro y vale 1 (MoviePy mezcla las máscaras como `base + capa × (1 − base)` desde una base de ceros: después de esa capa la base es 1 exacto).
3. El clip va al encoder sin su máscara.
4. Un compuesto transformado después de armado (`image_transform`, `subclipped`, `with_opacity`, un efecto) no se toca: MoviePy devuelve una copia de la misma clase con la función de cuadro reemplazada por la transformación, y sus cuadros los sigue armando MoviePy. Para que lo de adentro salga rápido, quien lo transforma llama a `accelerate(clip)` antes de transformarlo.

Los píxeles son los mismos que calcula MoviePy, y el archivo también: `alpha_composite` trabaja píxel por píxel, y FFmpeg convierte los tres colores igual con canal alfa o sin él. Lo que el módulo no sabe hacer exacto (un cuadro que no es RGB, una máscara de otro tamaño que su imagen) lo resuelve la función de MoviePy. Nunca es el motivo de que un render falle: si algo falla al prepararlo, el clip se escribe como antes y queda `render.fast_composite_unavailable` con la clase del error; si falla al armar un cuadro, ese compuesto sigue con la función de MoviePy hasta el final y queda `render.fast_composite_failed`. `RENDER_FAST_COMPOSITE=False` lo apaga.

**El encode.** `render_encode_options` arma el preset y los parámetros de x264. Sin settings son los de siempre (`medium` y CRF 23). `RENDER_FFMPEG_PRESET` y `RENDER_FFMPEG_CRF` los cambian: no tocan la resolución, los cuadros por segundo, el formato de píxel ni lo que se cobra. El instalador de la demo en la nube deja `veryfast` y `20`.

**Medido** (2026-11-29, 2 CPU, clip de 30 s en 9:16 desde una fuente de 1080p con grano, layout `fill`, con subtítulos; segundos de CPU de los tres procesos sumados):

| Caso | Antes | Ahora, mismo archivo | Con `veryfast` y CRF 20 |
|------|-------|----------------------|-------------------------|
| 720p (406×720), sin marca de agua | 45 | 36 | 28 |
| 1080p (608×1080), sin marca de agua | 66 | 47 | 31 |
| 720p, con marca de agua | 57 | 36 | 28 |
| 1080p, con marca de agua | 96 | 47 | 31 |
| 1080p, con marca de agua y `use_facetracking` | 97 | 59 | sin medir |

- «Mismo archivo» es literal: el H.264 de antes y el de ahora tienen el mismo hash en los nueve renders comparados, y los cuadros compuestos son iguales valor por valor en los once layouts.
- En 1080p con marca de agua, Python pasó de 54 s a 7 s. Con dos renders a la vez en los mismos 2 CPU, cada uno bajó de 137 s a 48 s de reloj.
- `veryfast` con CRF 20 contra `medium` con CRF 23, comparados con un render sin pérdida de los mismos cuadros: en 1080p, SSIM 0,974 contra 0,971 y PSNR 40,8 dB contra 40,5 dB, con el archivo un 33 % más grande y x264 en 12,8 s de CPU en lugar de 29,4 s. En 720p: 0,973 contra 0,973, 39,7 dB contra 39,4 dB, un 29 % más grande, 5,5 s en lugar de 12,5 s. `veryfast` con el mismo CRF 23 pierde 1,5 dB y achica el archivo un 20 %: por eso el CRF baja con el preset.
- Los hilos de x264 no cambian nada en 2 CPU (2 o 4 hilos: el mismo tiempo de CPU), así que quedan en 4.

**Dónde está el tiempo ahora** (720p, `veryfast`): decodificar la fuente de 1080p, 11 s; el recorte y el cambio de tamaño del layout (`Resize` de MoviePy, Lanczos de Pillow), 9 s; x264, 5,5 s. No se tocó:

- `use_facetracking` y el layout `active` decodifican el clip una vez más para buscar las caras (10 s de CPU más cada 30 s de clip; el detector en sí tarda menos de 1 s).
- Una fuente 4K cuesta 2,5 veces una de 1080p para el mismo clip de 720p (38 s contra 15 s de CPU en un clip de 12 s): se decodifica entera y se achica después. Un link baja la mejor calidad que haya (`ytdlp_safe.download_video`).
- `render_video_segments` (el paper edit de antes) escribe sin pasar por `for_encoding`.

## Vista previa de un clip

Antes de pagar un render, el usuario puede mirar un clip con el layout y los subtítulos del proyecto: una vista previa gratis, chica y temporal (PTE-03). La pide `ClipPreviewView` ([views.py](../../back/apps/videos/views.py)) y la arma [services/clip_preview.py](../../back/apps/videos/services/clip_preview.py). No es el `preview_url` del clip ya renderizado ([más abajo](#ver-el-clip-en-la-app-preview_url-y-thumbnail_url)).

- **`POST clips/:id/preview/`** encola `render_clip_preview_task` (cola `celery`) y responde 202. Si el clip ya tiene una en curso, devuelve esa con 200: dos clics encolan un solo render (`request_preview`, con la fila del clip bloqueada). Nunca reserva tokens ni llama a un proveedor de IA (`cost_tokens: 0`).
- **`GET clips/:id/preview/`** devuelve la más nueva que no venció, con `status` (`pending`, `rendering`, `ready`, `failed`), `url` cuando está lista, `expires_at`, `error_code` y `simplified` (`height`, `face_tracking: false`, `silence_removal: false`). Sin ninguna vigente, 404.
- **Permiso:** `project.view` para los dos métodos. Cualquier rol la pide, también un Lector: es la forma de ver un clip antes de su render.
- **Rechazos:** 409 si el proyecto todavía no tiene el video fuente; 409 en un video completo («El video completo se renderiza entero: no tiene vista previa.»); 429 si el espacio ya tiene `PREVIEW_MAX_ACTIVE_PER_WORKSPACE` en curso.
- **Qué simplifica** (`render_preview`): alto `PREVIEW_HEIGHT` con la proporción del render final, 15 cuadros por segundo, preset `ultrafast`, la fuente decodificada ya a ese tamaño (`_decode_height`), sin seguimiento de caras ni de hablante (`static=True`) y sin quitar silencios. Los encuadres y los subtítulos son los del render.
- **Dónde queda:** `previews/<clip>/<preview>.mp4`, en R2 o en `MEDIA_ROOT`, separada de los renders finales. La `url` es temporal y nunca dura más que la vista previa (`preview_url`).
- **Vencimiento:** `PREVIEW_TTL_SECONDS` después de estar lista. La API deja de servirla en el momento; la fila y el archivo los borra `cleanup_expired_previews` (beat, cada 15 min) y también cada pedido nuevo, de a 50, para que el almacenamiento no crezca sin beat.
- **Fallos:** la tarea no se reintenta. Un error queda `failed` con la clase de la excepción en `error_code`, y el usuario pide otra. Eventos: `preview.requested`, `preview.ready`, `preview.failed`, `preview.cleanup` y `preview.cleanup_failed`.

## Descargas de clips

Un clip renderizado (`completed` o `published`, con `s3_object_key`) se baja con un link temporal; varios, en un .zip. Las dos vistas están en [views_project_data.py](../../back/apps/videos/views_project_data.py) y la lógica en [services/clip_download.py](../../back/apps/videos/services/clip_download.py). Las pueden pedir todos los roles, Lector incluido (`clip.download`), y un clip o proyecto de otro workspace da 404.

**Un clip: `GET /api/v1/clips/<id>/download/`** responde `url`, `filename` y `expires_at`.

- En R2 la URL firmada dura `CLIP_DOWNLOAD_URL_TTL_SECONDS` y pide `ResponseContentDisposition: attachment` con el nombre del archivo y `ResponseContentType: video/mp4`. Así el navegador guarda el archivo aunque venga de otro origen.
- En local (`USE_R2=False`) es la URL absoluta de `/media/`. La clave tiene que estar dentro de `MEDIA_ROOT` (`local_path`): una clave que apunta afuera, o a un archivo que no está, da 503.
- `filename` sale de `clip_filename`: el título en minúsculas, con un guion en lugar de cada tramo que no es letra ni número, y `.mp4` (`clip.mp4` si queda vacío). Es lo mismo que hace la web.
- 409 si el clip no está renderizado; 503 `storage_unavailable` si no se puede firmar.

**El proyecto: `POST /api/v1/projects/<id>/clips/download/`** con `clip_ids` opcional responde `url` y `expires_at` de un .zip. Se arma mientras espera el pedido (la web le da 180 s):

```mermaid
flowchart TD
    A["POST clips/download"] --> B{"¿Hay clips listos (de clip_ids si vino)?"}
    B -->|no| C["409 Ningún clip está listo todavía"]
    B -->|sí| D{"¿Otro .zip del workspace en curso?"}
    D -->|sí| E["429"]
    D -->|no| F["Borra los .zip vencidos de exports/zips/"]
    F --> G["Lee los tamaños: HEAD en R2, stat en local"]
    G --> H{"¿Más de CLIPS_ZIP_MAX_CLIPS o de CLIPS_ZIP_MAX_BYTES?"}
    H -->|sí| I["422 zip_too_many_clips o zip_too_large, sin bajar nada"]
    H -->|no| J["Copia cada clip al .zip en una carpeta temporal, de a CHUNK_BYTES"]
    J --> K{"¿Pasó CLIPS_ZIP_MAX_SECONDS o el tope de bytes?"}
    K -->|sí| L["503 zip_timeout o 422"]
    K -->|no| M["Guarda el .zip en exports/zips/hora/ y lo firma"]
    M --> N["200 url y expires_at"]
    J -->|error del almacenamiento| O["503 storage_unavailable"]
```

1. Entran los clips `completed` y `published` con archivo, por orden de creación. Los ids de `clip_ids` que no son de clips listos del proyecto (de otro proyecto u otro workspace, borradores) se ignoran; un `clip_ids` que no es una lista de ids, o que trae más de `CLIPS_ZIP_MAX_CLIPS`, da 400.
2. `workspace_zip_lock` deja un solo .zip a la vez por workspace, entre todos los workers web: cada uno ocupa un worker y su tamaño en disco. Es un lock de Redis con token de dueño (`Lock` de redis-py, como `project_lock`) en `lock:clips-zip:workspace:<id>`, con un TTL de `CLIPS_ZIP_MAX_SECONDS` + 60 s, más largo que el armado. Solo su dueño lo suelta, así que un pedido no puede borrar el lock de otro (`clips_zip.lock_not_owned`). El cliente de Redis espera a lo sumo 2 s para conectar y 2 s por respuesta. Sin Redis usa la caché `locks` (la que avisa sus errores, ver [07](07-capacidad-costos-y-operacion.md)) si los settings la definen, o `default`, también con un token (`clips_zip.lock_fallback`). Si esa caché tampoco responde, el .zip se arma sin lock (`clips_zip.lock_unavailable`): un almacén de locks caído no rechaza las descargas.
3. Antes de bajar nada se suman los tamaños. También se mira que la carpeta temporal tenga lugar para el .zip y 64 MB más.
4. Cada clip pasa del almacenamiento al .zip de a `CHUNK_BYTES` (1 MB): en R2 con `get_object` e `iter_chunks`, en local leyendo el archivo. Nada se carga entero en memoria. El .zip guarda los MP4 sin comprimir (`ZIP_STORED`, con ZIP64), con nombres como los de un clip suelto: un título repetido sale `-2`, `-3`.
5. Entre parte y parte se miran el tiempo y los bytes escritos: si se pasa de `CLIPS_ZIP_MAX_SECONDS` corta con 503 `zip_timeout`, y si los bytes superan el tope (un tamaño que mintió), con 422. El tope cubre también la subida a R2: se sube en el mismo hilo y cada parte que sale mira el reloj (`Callback`), así que una subida que se pasa se corta. El cliente de R2 de este módulo tiene timeouts cortos (5 s para conectar, 20 s de lectura) para que una lectura trabada no pase el tope.
6. El .zip se guarda en `exports/zips/<AAAAMMDDHH>/<proyecto>-<uuid>.zip` (en local, bajo `MEDIA_ROOT`) y se firma por `CLIPS_ZIP_URL_TTL_SECONDS`, con `Content-Disposition: attachment` y el título del proyecto (`clips.zip` si queda vacío). Si la firma falla, se borra lo que se subió.
7. La carpeta temporal se borra siempre. Cada pedido borra, antes de armar el suyo, hasta 50 .zip guardados cuyo link ya venció (la hora va primero en la clave, así que R2 los lista del más viejo al más nuevo). En R2 conviene además una regla de ciclo de vida que borre `exports/` después de un día, por si nadie pide otro .zip.

Logs: `clips_zip.built` (clips, bytes y duración), `clips_zip.lock_fallback`, `clips_zip.lock_unavailable`, `clips_zip.lock_not_owned`, `clips_zip.lock_release_failed`, `clips_zip.size_failed`, `clips_zip.read_failed`, `clips_zip.store_failed`, `clips_zip.client_failed`, `clips_zip.storage_failed`, `clips_zip.no_disk`, `clips_zip.timeout`, `clips_zip.delete_failed`, `clips_zip.cleanup_failed` y `clip_download.failed`, con ids, números y la clase del error.

## Ver el clip en la app: `preview_url` y `thumbnail_url`

`VideoClipSerializer` manda dos URLs temporales por clip. Las arma [services/clip_media.py](../../back/apps/videos/services/clip_media.py).

- **`preview_url`** reproduce el archivo renderizado. Solo la tiene un clip `completed` o `published` con `s3_object_key`; cualquier otro recibe `null`, también el que se renderiza de nuevo y conserva su archivo anterior.
- **`thumbnail_url`** es la miniatura del clip. Es `null` si el clip no tiene `thumbnail_object_key`.
- En R2 son GET prefirmados que duran `CLIP_DOWNLOAD_URL_TTL_SECONDS`, como el link de descarga, pero sin `Content-Disposition`: el navegador los reproduce en la página. Con archivos locales (`USE_R2=False`) son la URL absoluta de `/media/`, igual que `proxy_url`.
- Se firman en el proceso, sin consulta ni llamada de red por clip, con un solo cliente de R2 por respuesta. Si la firma falla, el campo va en `null` y el clip se manda igual (`clip_media.url_failed`).
- `VideoProjectSerializer` suma `thumbnail_url` del proyecto: la miniatura de su primer clip que tenga una, tomada de los clips ya serializados.
- `ScheduledPostSerializer` manda la misma miniatura en `clip.thumbnail_url`.

**La miniatura.** Al final de un render de clip que salió bien, `RenderEngine.render_clip` llama a `make_clip_thumbnail` con el archivo que todavía está en el disco del worker:

1. ffmpeg saca un cuadro al segundo 1, o a la mitad si el clip dura menos de 2 segundos, como JPEG de 360 px en el lado largo. Tiene un timeout de `CLIP_THUMBNAIL_TIMEOUT_SECONDS`.
2. El JPEG se guarda al lado del archivo del clip: la misma clave con `.jpg` (`thumbnail_key_for`). En R2 se sube con un cliente de timeouts cortos y un solo intento.
3. La clave queda en `VideoClip.thumbnail_object_key`, en el mismo `UPDATE` que deja el clip `COMPLETED`.

Es al mejor esfuerzo: si ffmpeg falla, tarda de más o la subida no sale, se registra `thumbnail.failed` con el id del clip y la clase del error, y el clip se entrega sin miniatura. Nunca falla ni reintenta el render.

La miniatura se va con el archivo que muestra:

- un render nuevo que se guarda borra la miniatura anterior junto con el archivo anterior (`render_clip_task`);
- una entrega que perdió el clip borra lo que subió, miniatura incluida (`_discard_unsaved_upload`);
- borrar el clip borra su archivo y su miniatura (`ClipDetailView.delete`).

Borrar un proyecto no borra los archivos de sus clips ni sus miniaturas: hoy solo borra las filas. Con archivos locales (`USE_R2=False`) sí borra el video original y el proxy del proyecto, después del commit (`signals.delete_project_local_files` → `storage_service.delete_project_local_files_on_commit`): `source_file`, `original_r2_key` y `proxy_r2_key`, que ahí son rutas bajo `MEDIA_ROOT`. Nunca borra una ruta fuera de `MEDIA_ROOT`, un link ni una carpeta, ni un archivo que otro proyecto todavía usa. Un archivo que no se puede borrar se loguea (`project.file_cleanup_failed`) y queda; el borrado no falla. También al borrar el workspace o desde el admin. Con R2 no cambia nada. El render del paper edit (`render_video_segments`) no hace miniatura.

`seed_demo --with-projects` arma la miniatura de sus clips listos con el mismo comando de ffmpeg.

## Errores, reintentos y casos borde

| Situación | Qué pasa | Dónde |
|-----------|----------|-------|
| Dos entregas del mismo clip | La que pierde el CAS termina con `already claimed` sin renderizar. | `_claim_clip_for_render` |
| Mensaje duplicado o tardío de un clip que ya falló | No lo reclama ni lo renderiza: el clip sigue `FAILED` y no se cobra. | `_claim_clip_for_render` |
| Render de un clip colgado o más largo que `RENDER_CLIP_SOFT_TIME_LIMIT` | `SoftTimeLimitExceeded`, sin reintento: el clip queda `FAILED` sin claim y el fan-out se cierra. Si el worker ignora el soft, el hard limit lo mata y `recover_stuck_renders` toma el clip. | `render_clip_task`, `ClipRenderTask` |
| No se puede registrar el inicio del render | `render.start_not_recorded`: no renderiza, devuelve el claim y reintenta. | `_record_clip_start`, `render_clip_task` |
| Re-entrega de un clip que su primera copia sigue renderizando | La re-entrega toma el clip con un token nuevo. La copia anterior no lo devuelve, no lo marca `FAILED` ni lo guarda, y borra lo que subió (`render.claim_lost`). | `_claim_clip_for_render`, `RenderEngine.render_clip`, `ClipRenderTask` |
| Worker muerto a mitad del render | El broker re-entrega el mensaje (`acks_late`, `reject_on_worker_lost`) y la re-entrega puede tomar el clip en `RENDERING`. Tarda lo que `CELERY_VISIBILITY_TIMEOUT`. | `render_clip_task` |
| Clip ya `COMPLETED` | No-op y `finalize_project_render`. | `render_clip_task` |
| Error transitorio en el render de un clip | El clip vuelve a `DRAFT` y la tarea reintenta con backoff (`render.retrying`), hasta `RENDER_CLIP_MAX_RETRIES`. El proyecto no se cierra mientras tanto. Si una re-entrega le tomó el clip, no lo devuelve ni reintenta. | `render_clip_task` |
| Error determinista, o el último intento | La excepción se propaga y `ClipRenderTask.on_failure` marca el clip `FAILED` si la entrega sigue siendo su dueña (sin claim, solo si está `DRAFT` sin dueño), y llama a `finalize_project_render` (el proyecto puede terminar `PARTIAL`). Un clip ya `COMPLETED` o `PUBLISHED` no se marca `FAILED`. | `render_clip_task`, `ClipRenderTask` |
| Clip cuyo worker murió `RENDER_CLIP_MAX_STARTS` veces | La entrega siguiente no renderiza: `render.worker_lost` y el clip queda `FAILED`. Un video completo se devuelve. | `render_clip_task` |
| No se puede devolver el claim antes de reintentar | `render.release_failed` y el clip falla en ese intento: el reintento no podría tomarlo. | `render_clip_task` |
| El reintento de un clip no se puede encolar | `render.retry_not_queued` y el error original: `on_failure` marca el clip `FAILED` y cierra el fan-out. | `render_clip_task` |
| `on_failure` no puede escribir en la base | Log `render.failure_not_recorded`. | `ClipRenderTask` |
| Último intento que falla antes de tomar el clip | `on_failure` marca el clip `FAILED` si está `DRAFT` sin dueño y cierra el fan-out (un video completo se devuelve). Un clip `RENDERING` de otra entrega no se toca, salvo que la entrega tenga el derecho a tomarlo sin usar y el clip siga con el dueño fijado. | `ClipRenderTask` |
| Re-entrega que falla antes del claim con intentos pendientes | El reintento lleva el header `render_takeover` con el dueño fijado y toma el clip si sigue con ese dueño. | `render_clip_task` |
| Clip `DRAFT` que ya tenía una clave y se renderiza con otra | Se borra el objeto anterior de R2; si falla, se loguea y sigue. | `render_clip_task` |
| Proyecto fuera de `RENDER_DISPATCHED` o transición en conflicto | `finalize_project_render` no hace nada. | `finalize_project_render` |
| MediaPipe no instalado, modelo ausente o carga fallida | Sin detector: camino al centro (`face_tracker.detector_unavailable`) y layout `active` centrado. | `get_face_detector`, `FaceTracker` |
| Fallan todos los frames (faltan libEGL/libGLES) | `face_tracker.all_frames_failed`; render centrado, sin error. | `FaceTracker.track_faces` |
| Clip sin caras | `face_tracker.no_faces`; camino al centro del frame. | `FaceTracker.generate_path` |
| Error en el tracking | `face_tracker.failed`; camino al centro. | `FaceTracker.generate_path` |
| Layout `active` con una sola cara, o con audio sin voz | Un único turno con la cara principal. | `SpeakerTrackingEngine.timeline` |
| Falla la lectura de frames para la boca | Se saltea la muestra; `speaker.frame_failed` (3 primeras) y, si fueron más de 3, `speaker.frames_failed` con el total. | `SpeakerTrackingEngine.activity` |
| Cualquier error del layout `active` | `layout.active_speaker_failed` y recorte centrado. | `ActiveSpeakerLayout.apply` |
| Subtítulos sin `transcript_data` | El clip sale sin subtítulos y se loguea `render.subtitles_skipped`. No se vuelve a transcribir: esa llamada iba al proveedor sin capacidad ni filas de uso. Todo proyecto del pipeline se transcribe antes de tener clips. | `RenderEngine.render_clip` |
| Mensaje de `render_video_segments` para un proyecto aprobado clip por clip | No renderiza, no lo falla ni liquida su reserva (`reason=per_clip`): lo deciden sus clips. | `_render_final_edit`, `_fail_render`, `_settle_render_reservation` |
| Mensaje de un clip que «Detener render» sacó de la cola | La parada lo dejó `FAILED` con su fila bloqueada: el claim no lo toma y la tarea termina sin renderizar ni cobrar. Si el worker lo reclamó antes, la parada lo deja terminar y se cobra. | `ProjectRenderStopView`, `_claim_clip_for_render` |
| Clip fuera de `render_clip_ids`, o reserva de la aprobación ya liquidada | No se renderiza: el clip queda `FAILED` (`render.skipped_unpaid`). | `render_clip_task`, `_whole_video_render_allowed` |
| Clip de una aprobación o un render automático que quedó `DRAFT` sin mensaje (también si su re-despacho se quedó sin reintentos, `pipeline.render_not_queued`), o `RENDERING` con un dueño muerto | Pasados `RENDER_STUCK_AFTER_SECONDS` sin que empiece un render del proyecto, `recover_stuck_renders` lo re-encola; uno `RENDERING`, con el header `render_takeover` fijado a su dueño. Uno que mata a su worker falla al pasar `RENDER_CLIP_MAX_STARTS`. Pasados 10 re-encolados sin que empiecen, los clips que nunca empezaron fallan, el proyecto cierra `partial` con `render_stuck` y la reserva se liquida por lo entregado. | `recover_stuck_renders_now`, `decide_clips` |
| Paper edit sin segmentos o con segmentos inválidos | Proyecto `FAILED`, `pipeline_error_code` `no_approved_segments` o `invalid_approved_segments`, sin reintento. | `render_video_segments` |
| Otro error del paper edit | `self.retry` a 60 s, hasta `max_retries=2`, con el proyecto todavía `RENDERING`. En el último intento, `FAILED` y se devuelve la reserva del render. Si el error llega después de guardar la exportación (por ejemplo, al cerrar MoviePy), el render cuenta como entregado: se cobra y no se reintenta. | `_handle_render_error` |
| El reintento del paper edit no se puede encolar | `render.retry_not_queued`: fallo final, `FAILED` y reserva devuelta. | `_handle_render_error` |
| Soft time limit del paper edit | `SoftTimeLimitExceeded`: `FAILED`, `pipeline_error_code` `SoftTimeLimitExceeded` y reserva devuelta, sin reintento. | `_handle_render_error` |
| Worker muerto a mitad del paper edit | El broker re-entrega el mensaje y el render empieza de nuevo. Si el lock del muerto sigue vivo, se re-encola hasta que vence. | `render_video_segments` |
| Paper edit cortado por el hard time limit, re-entrega perdida o mensaje que nunca se encoló | Queda `RENDERING` con la reserva tomada hasta que `recover_stuck_renders` lo re-encola. Con más de 2 inicios perdidos, `FAILED` con `render_stuck` y reserva devuelta. Si nunca empieza, se re-encola con una ventana que se duplica (tope 24 h) y nunca falla. Después de 10 re-encolados en total, solo se reporta (`requeue_total_cap`). | `recover_stuck_renders_now` |
| Paper edit entregado cuyo worker murió antes de cobrar | Queda `COMPLETED` con la reserva `RESERVED`: `recover_stuck_renders` la cobra. | `recover_stuck_renders_now` |
| El re-encolado por lock no se puede publicar | `render.requeue_not_published`, pausa de 5 s y `Reject(requeue=True)`: el mismo mensaje vuelve al broker. | `_publish_requeue` |
| Re-entrega de un paper edit que sigue corriendo | Encuentra el lock tomado, se re-encola hasta `PIPELINE_LOCK_MAX_RETRIES` veces y termina sin tocar el proyecto. Nunca hay dos renders a la vez. | `render_video_segments` |
| Copia de un paper edit que ya falló o cuya reserva ya se liquidó | No renderiza (`render.skipped`). | `_render_final_edit` |
| Re-entrega de un paper edit ya entregado | No renderiza ni cobra de nuevo; solo liquida la reserva si seguía `RESERVED`. | `_render_final_edit` |
| Copia que perdió el lock, o proyecto que dejó de estar `RENDERING`, antes de guardar | No guarda la exportación y borra lo que subió. Con el lock perdido reintenta; en el último intento, `FAILED` y reserva devuelta. | `_render_final_edit`, `_handle_render_error` |
| Paper edit cuyo worker murió más de `RENDER_SEGMENTS_MAX_REDELIVERIES` veces | Proyecto `FAILED` con `pipeline_error_code` `render_worker_lost` y reserva devuelta. | `_render_final_edit` |
| Paper edit entregado | Se cobra la reserva del render (`metadata['render_reservation_id']`, `render.charged`). Un fallo sin arreglo la devuelve (`render.refunded`). | `_settle_render_reservation` |
| `rerender` que solo trae un `brand_kit` que dibuja lo mismo (o el estilo como está, con ese kit) | 400 `brand_kit_not_rendered`: no liquida, no bloquea, no reserva ni guarda nada. El kit se guarda con el PATCH del proyecto, gratis. | `ProjectRerenderView` |
| `rerender` con un `brand_kit` de otra fuente, otros colores de subtítulos u otro logo | 202: un cambio de estilo. Una reserva, el precio de siempre, liquidada por lo entregado. | `ProjectRerenderView` |
| Fuente o logo del kit que seguro no se puede dibujar (archivo entero que no es una fuente o una imagen, logo de más de 4096 px de lado o 16 MP) | El clip se renderiza con los valores por defecto y el kit queda marcado (`font_unusable` / `logo_unusable`): ese archivo deja de ser parte del estilo, el clip no queda desactualizado y la web pide subirlo de nuevo. Nunca falla por el kit. | `brand_kit_render` |
| La fuente o el logo no se pudo leer o decodificar esta vez (storage caído, archivo que no está, lectura corta, sin disco, sin memoria) | El clip se renderiza sin eso, guarda `kit_font` o `kit_logo` vacío y queda con `style_outdated`; el kit no se marca. | `brand_kit_render` |
| Subtítulos arriba, layout `trending` con texto y logo | Los subtítulos empiezan debajo del logo. | `subtitles_top` |
| Subir una fuente que no abre, un logo de más de 4096 px de lado o 16 MP, o un color que no es `#RRGGBB` | 400 en su campo (`invalid_font`, `logo_too_large`, `invalid_color`). | `BrandKitSerializer` |
| Cambiar lo que dibuja un kit, o borrarlo, mientras un proyecto que lo usa renderiza | 409 `brand_kit_rendering`. | `BrandKitViewSet` |
| Editar o borrar un kit que usan proyectos con clips entregados (ninguno renderizando) | Nada se renderiza ni se cobra. Los clips renderizados con el kit quedan con `style_outdated` si cambió algo que se dibuja. | `keep_rendered_style_of_projects` |
| `PATCH` del proyecto que cambia lo que lee el render, con clips entregados | 200: guarda el estilo y no renderiza. El proyecto queda con `render_outdated: true` y esos clips con `style_outdated: true` hasta que se rendericen. | `VideoProjectSerializer.update` |

## Datos que escribe

- **`VideoClip`** (aprobación): un clip `DRAFT` por segmento aprobado, nuevo o actualizado (`start_time`, `end_time`, `title`), y los `DRAFT` no aprobados borrados, salvo uno con posts programados o capas, que queda como estaba ([02](02-pipeline-de-ingesta.md#aprobación-de-la-revisión-approve-paper-edit)).
- **`VideoClip`**: `status` (`DRAFT` → `RENDERING` → `COMPLETED`; de vuelta a `DRAFT` antes de un reintento; `FAILED` vía `on_failure` después del último intento, y de ahí solo sale con un render que pide y paga el usuario: vuelve a `DRAFT`), `s3_object_key`, `rendered_start_time` y `rendered_end_time` (el recorte de ese archivo, que el render escribe con él), `rendered_style` (el estilo de ese archivo; sale como `style_outdated`), `thumbnail_object_key` (la miniatura, o `NULL`), `render_claim_token` (la entrega dueña mientras está `RENDERING`) y `render_unfinished_starts` (renders que empezaron y no terminaron). Los cinco últimos no salen en la API (`VideoClipSerializer`): la miniatura sale como `thumbnail_url`.
- **`VideoProject`** (fan-out): `pipeline_stage` `RENDER_DISPATCHED` → `COMPLETED` o `PARTIAL`, y `status` igual.
- **`VideoProject`** (aprobación): `approved_segments`, `pipeline_stage` `RENDER_DISPATCHED`, `status` `RENDERING` y, en `metadata`, `render_reservation_id`, `render_clip_ids`, `render_seconds` y `final_duration` (y sin las claves de un render automático liquidado).
- **`VideoProject`** (render que pide el usuario): `pipeline_stage` de `COMPLETED`, `PARTIAL` o `FAILED` a `RENDER_DISPATCHED`, `status` `RENDERING`, el estilo en un `rerender` y, en `metadata`, `clip_render_reservation_id`, `clip_render_clip_ids`, `clip_render_seconds`, `clip_render_scope`, `clip_render_previous` (estado y archivo de los clips que ya estaban entregados) y `replaced_reservation_ids` (sin los contadores de re-encolados del render anterior). Un clip entregado cuyo render nuevo falla vuelve a `COMPLETED` o `PUBLISHED`.
- **`VideoProject`** (render detenido): `metadata['render_stops']`, una entrada por render detenido (`reservation`, `clips`, `by`, `at`), y `stopped` en su entrada de `render_outcomes` cuando cierra. Los clips que estaban en cola pasan a `FAILED` ([Detener un render](#detener-un-render)).
- **`VideoProject`** (render por clip): `metadata['render_clip_started_at']`, la hora del último claim de un clip (obligatoria: si no se puede escribir, el render no corre y reintenta), y los contadores de re-encolados de `recover_stuck_renders` (`render_recovery_requeues`, `render_recovery_requeues_total`, `render_recovery_requeued_at`).
- **`VideoProject`** (paper edit de antes): `final_export_r2_key`, `status` (`COMPLETED` o `FAILED`), `pipeline_error_code` y `pipeline_error_at` en el fallo final (código de segmentos, `render_worker_lost`, `render_stuck` o la clase del error), `metadata['render_unfinished_starts']` (renders que empezaron y no terminaron), `metadata['render_started_at']` (hora del último inicio), `metadata['render_recovery_requeues']` (seguidos sin empezar), `metadata['render_recovery_requeues_total']` y `metadata['render_recovery_requeued_at']` (re-encolados de `recover_stuck_renders`) y un `VideoClip` nuevo "VIDEO FINAL EDITADO".
- **R2**: el video de cada clip en `videos/<user_id>/<project_id>/`, el del paper edit en `videos/<user_id>/<project_id>/final/`. Con `USE_R2=False` se copian bajo `MEDIA_ROOT/videos/`.
- **`AIUsageRecord`**: ninguna fila. El render no reserva capacidad.
- **Logs**: `face_tracker.mediapipe_unavailable`, `face_tracker.detector_loaded`, `face_tracker.detector_failed`, `face_tracker.detector_unavailable`, `face_tracker.frame_failed`, `face_tracker.all_frames_failed`, `face_tracker.tracked` (muestras, caras, frames fallidos), `face_tracker.no_faces`, `face_tracker.failed`, `speaker.audio_failed`, `speaker.frame_failed`, `speaker.frames_failed`, `speaker.timeline`, `layout.active_speaker`, `layout.active_speaker_failed`, `layout.split_camera`, `render.retrying` (clip, intento y clase del error), `render.release_failed`, `render.retry_not_queued`, `render.failure_not_recorded`, `render.skipped_unpaid`, `render.claim_lost`, `render.restarted` y `render.worker_lost` (con los renders perdidos), `render.start_not_closed`, `render.start_not_recorded`, `render.orphan_not_deleted`, `pipeline.render_finalized`; de la aprobación, `render.approved` (clips, borrados y conservados), `render.approval_draft_kept`, `render.approval_reserve_failed`, `render.approval_failed`, `render.approval_after_commit_failed`, `render.dispatch_failed`, `render.redispatch_queued`, `render.redispatch_not_queued`, `render.charged` (con `whole`), `render.refunded`, `render.settle_skipped` y `render.settle_failed`, y `preview.cleanup_failed`; de los renders que pide el usuario, `render.clip_render_reserved` (clips y segundos), `render.clip_charged` (con `whole`), `render.clip_refunded`, `render.clip_settle_skipped`, `render.clip_settle_failed`, `render.clip_restored`, `clip.deleted` y `clip.file_not_deleted`; del paper edit, `render.already_delivered`, `render.restarted` (con los renders perdidos), `render.lock_busy_retrying`, `render.skipped` (`lock_busy`, `not_rendering`, `reservation_settled` o `per_clip`), `render.fail_skipped`, `render.not_persisted`, `render.lock_lost`, `render.retry_not_queued`, `render.orphan_not_deleted`, `render.start_not_closed`, `render.cleanup_failed`, `render.charged`, `render.refunded` y `render.settle_skipped`. Recuperación de paper edits trabados: `render.requeue_not_published`, `render.recovery_requeued`, `render.recovery_charged`, `render.recovery_failed`, `render.recovery_closed`, `render.recovery_not_started`, `render.recovery_reported`, `render.recovery_error` y `render.recovery_done` (con `reason`).

## Configuración

| Setting | Default | Efecto |
|---------|---------|--------|
| `CELERY_TASK_ROUTES` | `render_clip_task` y `render_video_segments` → cola `render` | Separa los renders de la ingesta. El worker tiene que consumir `-Q celery,render`. |
| `CELERY_VISIBILITY_TIMEOUT` | `14400` (4 h) | Cuándo Redis re-entrega un render sin ack (todo el host muerto). Un mensaje que esperó (countdown, prefetch) puede volver con su worker vivo: el lock del proyecto evita el segundo render. |
| `RENDER_CLIP_MAX_STARTS` | `3` | Renders de un clip que empezaron y no terminaron (su worker murió), contando el que va a empezar. Pasado este número el clip falla (`render_worker_lost`). Los reintentos transitorios no cuentan. Mínimo 2. |
| `CLIP_THUMBNAIL_TIMEOUT_SECONDS` | `8` | Cuánto puede tardar ffmpeg en sacar la miniatura de un clip. Pasado ese tiempo el clip se entrega sin miniatura. |
| `AI_GUIDED_ZOOM_ENABLED` | `False` | Habilita el layout `guided_zoom`. Apagado, la API lo rechaza y la web no lo ofrece. |
| `AI_GUIDED_ZOOM_OCR_LANGS` | `'spa+eng'` | Idiomas con los que Tesseract lee la pantalla. |
| `RENDER_CLIP_SOFT_TIME_LIMIT` | `7200` (2 h) | Soft time limit de `render_clip_task`: el clip falla del todo y suelta el claim. |
| `RENDER_FFMPEG_PRESET` | vacío (`medium`) | Preset de x264 del render de un clip. Uno más rápido usa menos CPU; con el mismo CRF pierde un poco de calidad y cambia el tamaño del archivo ([Cuánto tarda un render](#cuánto-tarda-un-render)). Un valor que x264 no conoce se ignora y se registra `render.unknown_preset`. |
| `RENDER_FFMPEG_CRF` | vacío (23, el de x264) | Calidad constante del render de un clip, de 16 a 30: menos es mejor y más pesado. Fuera de ese rango, o si no es un entero, se ignora y se registra `render.bad_setting`. |
| `RENDER_FAST_COMPOSITE` | `True` | `False` vuelve a la composición de MoviePy: los mismos cuadros, varias veces más lenta. |
| `PREVIEW_HEIGHT` | `360` | Alto de la [vista previa](#vista-previa-de-un-clip) de un clip. |
| `PREVIEW_TTL_SECONDS` | `3600` | Cuánto dura una vista previa después de estar lista. |
| `PREVIEW_MAX_ACTIVE_PER_WORKSPACE` | `3` | Vistas previas en curso a la vez por espacio; la siguiente recibe 429. |
| `RENDER_CLIP_SECONDS_PER_SECOND` | `4.0` | Peor caso de segundos de render por segundo de clip. La aprobación rechaza (400) un segmento más largo que `RENDER_CLIP_SOFT_TIME_LIMIT` dividido por esto: 1800 s por defecto. |
| `RENDER_CLIP_TIME_LIMIT` | soft + `300` | Hard time limit del render de un clip. Celery hace ack de ese mensaje: el clip lo toma `recover_stuck_renders`. Menor que `CELERY_VISIBILITY_TIMEOUT`. |
| `RENDER_SEGMENTS_SOFT_TIME_LIMIT` | `10800` (3 h) | Soft time limit del render del paper edit: fallo final con reembolso. |
| `RENDER_SEGMENTS_TIME_LIMIT` | soft + `300` | Hard time limit: mata al worker que ignoró el soft. Nada re-entrega ese mensaje: lo levanta `recover_stuck_renders`. Menor que `CELERY_VISIBILITY_TIMEOUT`. |
| `RENDER_STUCK_AFTER_SECONDS` | el hard limit mayor (`RENDER_SEGMENTS_TIME_LIMIT` o `RENDER_CLIP_TIME_LIMIT`) + `900` | Tiempo sin inicio, aprobación ni re-encolado tras el cual `recover_stuck_renders` da por trabado un paper edit o un render clip por clip. Nunca menos que eso: un valor menor del entorno se ignora. |
| `CELERY_BEAT_SCHEDULE` | `recover-stuck-renders` cada 15 min | Corre `recover_stuck_renders` si hay un proceso beat. Sin beat, el comando desde cron. |
| `PIPELINE_LOCK_TTL` | `300` | TTL del lock del proyecto que toma el paper edit, renovado por heartbeat: cuánto espera la re-entrega de un worker muerto. |
| `AI_AUTO_LAYOUT_ENABLED` | `False` | Habilita el layout `auto` (diseño automático por escena). Apagado, `/pricing/` devuelve `auto_layout_enabled: false`, la web no lo ofrece y la API lo rechaza (400 `auto_layout_disabled`). |
| `TRANSCRIPTION_BACKEND` | `'groq'` | Backend de esa transcripción cuando V2 está habilitado. |
| `FONTS_DIR` | `<BASE_DIR>/assets/fonts` | Fuente `Montserrat-Bold.ttf` de los subtítulos, cuando el brand kit del proyecto no trae la suya. |
| `MEDIA_ROOT` | `<BASE_DIR>/media` | Archivos temporales del render. |
| `USE_R2` | `False` | Sin R2, `upload_video` copia el archivo bajo `MEDIA_ROOT` y devuelve esa ruta como clave. |
| `MEDIA_PUBLIC_BASE_URL` | vacío | Solo sin R2. `generate_presigned_url` devuelve la URL `/media/` absoluta (`absolute_media_url`): con el pedido, usa su origen (`proxy_url`, la vista previa; con `https` solo si el pedido es seguro, ver `TRUST_X_FORWARDED_PROTO` en [07](07-capacidad-costos-y-operacion.md#otros-settings-de-la-plataforma)); sin pedido (una tarea de Celery), usa este origen. Vacío, esas quedan relativas, salvo la que el publicador le manda al proveedor, que usa el origen de `FRONTEND_URL` (`provider_media_url`, ver [05](05-seo-y-publicacion.md#flujo-publicación)). Tiene que ser un origen (`http(s)://host[:puerto]`, sin ruta), `https` en producción: si no, el backend no arranca. Con `DEBUG` y sin R2, Django sirve `/media/`. |
| `CLIP_DOWNLOAD_URL_TTL_SECONDS` | `3600` | Duración del link de descarga de un clip. Se lee con `getattr`: no está en `base.py`, igual que los cuatro siguientes. |
| `CLIPS_ZIP_MAX_BYTES` | `1073741824` (1 GB) | Tope de lo que entra en un .zip. Más, 422 `zip_too_large`. |
| `CLIPS_ZIP_MAX_CLIPS` | `50` | Tope de clips de un .zip. Más, 422 `zip_too_many_clips`; un `clip_ids` más largo, 400. |
| `CLIPS_ZIP_MAX_SECONDS` | `140` | Tope de todo el armado: leer los clips, el .zip y su subida. La web espera 180 s. El lock del workspace dura esto más 60 s. |
| `CLIPS_ZIP_URL_TTL_SECONDS` | `3600` | Duración del link del .zip, y edad desde la que se borra. |
| `CLIPS_ZIP_TMP_DIR` | la carpeta temporal del sistema | Dónde se arma el .zip. |

Constantes en código, sin setting: `RENDER_CLIP_MAX_RETRIES` y `RENDER_SEGMENTS_MAX_REDELIVERIES` (`tasks/render.py`); `RENDER_RECOVERY_MAX_BACKOFF_SECONDS` y `RENDER_RECOVERY_MAX_REQUEUES` (`tasks/render_recovery.py`); `PIPELINE_LOCK_RETRY_SECONDS`, `PIPELINE_LOCK_MAX_RETRIES` y `REQUEUE_NOT_PUBLISHED_PAUSE_SECONDS` (`tasks/shared.py`); `RENDER_FPS`, `RENDER_CODEC`, `RENDER_AUDIO_CODEC`, `RENDER_PRESET`, `RENDER_THREADS` y `FFMPEG_PARAMS` (`utils/moviepy_utils.py`; `RENDER_PRESET` es el valor por defecto de `RENDER_FFMPEG_PRESET`); `RESOLUTION_HEIGHTS` y `DEFAULT_HEIGHT` (`RenderEngine`); `SAMPLING_FPS` y los parámetros de `IoUTracker` (`face_tracking.py`); `EMASmoothing(alpha=0.35)`; los parámetros de `SpeakerTrackingEngine`. Los módulos de tracking fijan `MEDIAPIPE_DISABLE_GPU=1` al importarse.

## Referencias

- [ADR-014 — Detección de quién habla sin pyannote](../adrs/014-speaker-detection.md)
- [ADR-003 — Stack de rendering (MoviePy + FFmpeg)](../adrs/003-rendering-stack.md)
- PR #91, face tracking v2 (CORE-01): https://github.com/RomeKai/videoeditUTN/pull/91
- PR #93, el layout "Speaker dinámico" sigue a quien habla (CORE-02): https://github.com/RomeKai/videoeditUTN/pull/93
- PR #94, el formato cuadrado sale cuadrado y el render usa la resolución pedida: https://github.com/RomeKai/videoeditUTN/pull/94
- [Dockerfile](../../back/Dockerfile) (librerías de sistema de MediaPipe)
- Tests: [test_approve_per_clip.py](../../back/apps/videos/tests/test_approve_per_clip.py), [test_render_tasks.py](../../back/apps/videos/tests/test_render_tasks.py), [test_render_clip_claims.py](../../back/apps/videos/tests/test_render_clip_claims.py), [test_render_video_segments.py](../../back/apps/videos/tests/test_render_video_segments.py), [test_layouts.py](../../back/apps/videos/tests/test_layouts.py), [test_layout_camera.py](../../back/apps/videos/tests/test_layout_camera.py), [test_render_options.py](../../back/apps/videos/tests/test_render_options.py), [test_square_and_resolution.py](../../back/apps/videos/tests/test_square_and_resolution.py), [services/test_face_tracking.py](../../back/apps/videos/tests/services/test_face_tracking.py), [services/test_speaker_detection.py](../../back/apps/videos/tests/services/test_speaker_detection.py), [test_render_recovery.py](../../back/apps/videos/tests/test_render_recovery.py), [test_clip_actions.py](../../back/apps/videos/tests/test_clip_actions.py), [guided_zoom/](../../back/apps/videos/tests/guided_zoom/)
