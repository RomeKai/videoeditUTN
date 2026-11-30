# Transcripción, moderación y selección de clips

Las tres etapas de IA del [pipeline de ingesta](02-pipeline-de-ingesta.md) corren en este orden, una vez por proyecto: la transcripción convierte el audio en palabras con tiempos, la moderación revisa ese texto y el del usuario antes de pagar el LLM, y la selección le pide al LLM los clips y los valida contra la línea de tiempo real. Cada etapa guarda su resultado antes de avanzar, así que un reintento de la selección no vuelve a transcribir ni a moderar. Este documento explica qué pasa dentro de cada etapa, cuándo corre V2 o legacy y qué filas de uso deja. El lock, los reintentos y el fallo final están en [02](02-pipeline-de-ingesta.md).

## Componentes

| Componente | Archivo | Rol |
|------------|---------|-----|
| `_stage_transcribe`, `_stage_moderate`, `_moderation_payload`, `_stage_select_clips` | [tasks/ingestion.py](../../back/apps/videos/tasks/ingestion.py) | Las tres etapas: deciden el camino, reservan capacidad, llaman al servicio, persisten y escriben las filas de uso |
| `TranscriptionEngine` (`resolve_backend`, `transcribe_detailed`) | [services/transcription_engine.py](../../back/apps/videos/services/transcription_engine.py) | Fachada de transcripción: Groq (V2) o Whisper local (legacy). Sin fallback entre ellos |
| `AudioPreprocessor` | [services/ai/audio_preprocessor.py](../../back/apps/videos/services/ai/audio_preprocessor.py) | Extrae FLAC mono 16 kHz y lo corta en ventanas con solapamiento |
| `GroqTranscriptionProvider` | [services/ai/groq_transcription.py](../../back/apps/videos/services/ai/groq_transcription.py) | Llama a Groq por chunk, corrige offsets, deduplica las uniones y clasifica errores |
| `AI_Security_Shield` (`check_content_safety`, `isolate_user_input`), `ModerationError`, `UnsafeContentError` | [core/security.py](../../back/apps/core/security.py) | Moderación por bloques con la Moderation API de OpenAI y aislamiento del texto del usuario en los prompts |
| `ModerationOverride`, `ModerationOverrideAdmin` | [models.py](../../back/apps/videos/models.py), [admin.py](../../back/apps/videos/admin.py) | Liberación manual de un proyecto bloqueado y re-despacho |
| `SelectionEngine` (`select_viral_clips`, `select_viral_clips_detailed`, `_select_legacy`) | [services/selection_engine.py](../../back/apps/videos/services/selection_engine.py) | Fachada de selección: proveedor V2 o selector legacy de una llamada |
| `LiteLLMSelectionProvider`, `classify_llm_error` | [services/ai/litellm_selection.py](../../back/apps/videos/services/ai/litellm_selection.py) | Selección V2: prompt, llamada con salida estructurada, primario y fallback, uso de tokens |
| `reasoning_effort_setting`, `reasoning_kwargs`, `apply_litellm_defaults` | [services/ai/llm_options.py](../../back/apps/videos/services/ai/llm_options.py) | Tope de razonamiento del modelo, solo para modelos que razonan |
| `provider_for_model`, `resolve_api_key` | [services/ai/llm_credentials.py](../../back/apps/videos/services/ai/llm_credentials.py) | Proveedor y key por prefijo del modelo, pasada en cada llamada |
| `build_timestamped_transcript` | [services/ai/transcript_formatter.py](../../back/apps/videos/services/ai/transcript_formatter.py) | Transcript en líneas `[START-END] texto` |
| `sanitize_clips`, `ClipRules`, `word_timeline` | [services/ai/clip_validation.py](../../back/apps/videos/services/ai/clip_validation.py) | Validación de cada clip, bordes por palabra y duración objetivo |
| `TwoPassSelectionProvider`, `parse_rubric`, `choose_clips` | [services/ai/selection_v2.py](../../back/apps/videos/services/ai/selection_v2.py) | [Selección v2](#selección-v2-optativa-apagada-por-defecto), solo con `AI_SELECTION_V2_ENABLED` |
| `locate_quote`, `apply_hooks`, `reopen_clip` | [services/ai/selection_v2.py](../../back/apps/videos/services/ai/selection_v2.py) y [services/ai/clip_validation.py](../../back/apps/videos/services/ai/clip_validation.py) | [Gancho de la rúbrica](#gancho-de-la-rúbrica-optativo-apagado-por-defecto), solo con `AI_SELECTION_HOOK_ENABLED` |
| `rules_for`, `CLIP_LENGTH_RANGES` | [services/ai/clip_length.py](../../back/apps/videos/services/ai/clip_length.py) | La duración de los clips que eligió la persona, como `ClipRules` del proyecto |
| `normalize_selection_criteria` | [services/ai/selection_criteria.py](../../back/apps/videos/services/ai/selection_criteria.py) | Limpia el criterio de selección del usuario |
| `record_usages`, `usages_for_success`, `usages_for_failure` | [services/ai/usage_recorder.py](../../back/apps/videos/services/ai/usage_recorder.py) | Filas de `AIUsageRecord` |

## Flujo: transcripción

```mermaid
sequenceDiagram
    participant St as _stage_transcribe
    participant G as CapacityGate
    participant TE as TranscriptionEngine
    participant AP as AudioPreprocessor
    participant GP as GroqTranscriptionProvider
    participant API as Groq API
    participant DB as DB

    St->>St: v2_enabled_for(project) y resolve_backend
    opt backend groq con capacidad activa
        St->>G: reserve audio_seconds y un request por chunk
    end
    St->>TE: transcribe_detailed(source_file.path)
    TE->>AP: process(path)
    AP->>AP: extrae FLAC mono 16 kHz y lo corta si pesa 24 MB o más
    AP-->>TE: lista de AudioChunk
    TE->>GP: transcribe(chunks)
    loop cada chunk
        GP->>API: transcriptions.create verbose_json, palabras y segmentos, language solo si se conoce
        API-->>GP: texto, palabras y segmentos
        GP->>GP: suma el costo, aplica el offset y deduplica el solapamiento
    end
    GP-->>TE: AIExecutionResult con TranscriptionResult y ProviderUsage
    AP->>AP: borra los FLAC temporales al salir del with
    TE-->>St: resultado
    opt hubo reserva
        St->>G: settle con los audio_seconds facturados
    end
    St->>DB: full_text, transcription_usage, transcript_data y advance en una transacción
    St->>DB: record_usages stage transcription
```

1. `v2_enabled_for(project)` decide el camino del proyecto y `TranscriptionEngine.resolve_backend` lo traduce: sin V2 corre `local`; con V2 corre lo que diga `TRANSCRIPTION_BACKEND` (`groq` por defecto). Un valor inválido lanza `ImproperlyConfigured`. El `pipeline_version` de las filas sale del backend que corre: `v2` con Groq y `legacy` con Whisper local, aunque el proyecto tenga V2.
2. Con Groq y `AI_CAPACITY_ENABLED`, se reserva `metadata.duration` en `audio_seconds` y un request por ventana de 598 s (`WINDOW_DURATION_SECONDS - OVERLAP_SECONDS`) bajo la clave `groq/<modelo>`.
3. `GroqTranscriptionProvider` exige `GROQ_API_KEY`: sin key lanza `AIAuthenticationError`, que no se reintenta. No hay fallback a Whisper local (ADR-008): cargarlo en un worker que renderiza es la forma más rápida de un OOM.
4. Cada chunk va a Groq con el modelo `AI_DEFAULT_TRANSCRIPTION_MODEL`, `response_format="verbose_json"`, granularidad de palabra y de segmento. **No fuerza un idioma** (`configured_language`): Whisper lo detecta. Forzar `language="es"` hacía que tradujera, en vez de transcribir, lo dicho en otro idioma: en el ensayo 8, 70 de 364 palabras de un audio en inglés volvieron en español, faltaron unos 10 s de habla y una palabra quedó de 9 s. Solo se manda `language` cuando se conoce:
   - **Configurado.** Con `AI_TRANSCRIPTION_LANGUAGE` (vacío por defecto) todos los chunks van con ese idioma, igual que cuando `es` estaba fijo en el código. Acepta `es`, `es-AR`, `es_ES`, `Español`, `castellano` o `Spanish` (`language_code`). Un valor que no es un idioma conocido se loguea como error en cada transcripción (`transcription.language_setting_unknown`) y el idioma se detecta: nunca se le manda a Groq un código que rechazaría.
   - **Detectado.** Sin configurar, el idioma queda fijo para el resto del audio cuando hay buena evidencia: un chunk con al menos `LANGUAGE_LOCK_MIN_WORDS` (20) palabras, o dos chunks seguidos con habla que coinciden. Así un video largo no queda mitad en un idioma y mitad en otro, y una frase suelta sobre la música de la intro no decide el idioma de todo el video. Un chunk sin habla no fija nada.
   - Solo se manda un código de la tabla `_WHISPER_LANGUAGE_CODES`. El resultado lleva el idioma en `TranscriptionResult.language`. El cliente se crea con `timeout=httpx.Timeout(AI_TRANSCRIPTION_TIMEOUT_SECONDS, connect=5)` y `max_retries=0`. El SDK no reintenta por su cuenta: también reintentaría un timeout, volviendo a subir un chunk que Groq pudo haber cobrado, y sus intentos no se ven en las filas de uso ni en la capacidad. Un timeout llega como `APITimeoutError` y se clasifica `AITimeoutError` (reintentable por Celery, cobro incierto).
   - **Reintentos por chunk.** `_send_chunk` reintenta un mismo chunk hasta 2 veces más (`_CHUNK_EXTRA_ATTEMPTS`) ante un 429 (espera `retry_after`, como mucho 60 s), una respuesta 5xx o un error de conexión (espera 2 s y después 5 s), y registra `transcription.chunk_retry`. Un timeout al conectar o al esperar una conexión libre (`httpx.ConnectTimeout`, `httpx.PoolTimeout`), igual que una conexión rechazada (`httpx.ConnectError`), es `AIConnectionNotEstablishedError`: se reintenta en el chunk. Nunca ante un timeout de lectura, un rechazo 4xx o un error inesperado (`AIUnexpectedProviderError`, por ejemplo una respuesta que no se puede decodificar). Sin esto, un error pasajero en el chunk k hacía fallar toda la transcripción y el reintento de Celery volvía a mandar y a pagar los chunks 0 a k-1.
   - Un 429, un 5xx o una conexión que nunca se estableció no cobran, así que no cambian el uso. Un error de conexión reintentado después de mandar el pedido pudo haber cobrado: desde ahí el costo de la transcripción queda `None` (desconocido), como después de un timeout. Un error inesperado después de una respuesta también deja el costo en `None`: Groq pudo haber respondido y cobrado.
5. `_stage_transcribe` guarda en `transcript_data` las **palabras** (`start`, `end`, `text`); solo si no hay palabras guarda los segmentos. Esa lista es la que después usa la selección para anclar los clips.

### Chunks, uniones y segundos facturados

- **Corte.** `AudioPreprocessor.process` extrae el audio con `FFmpegManager.extract_flac_audio`. Si el FLAC pesa menos de 24 MB (`MAX_SINGLE_CHUNK_SIZE_BYTES`) va entero. Si no, `calculate_windows` lo corta en ventanas de 600 s que se solapan 2 s. Los archivos temporales se borran en el `finally`, también si Groq falla.
- **Offset.** Los tiempos de cada chunk se corren por su `start_time` (`_apply_offset`).
- **Uniones.** En el solapamiento los dos chunks transcriben lo mismo. El corte es el punto medio del solapamiento: del chunk anterior quedan las palabras que empiezan antes y del nuevo las que empiezan después. Si la última palabra que quedó del anterior termina dentro del solapamiento, el nuevo chunk retoma desde ese final (`resume_at`), para no perder una palabra que los dos timearon distinto. Los segmentos se cortan por su punto medio. Con más de un chunk, `full_text` es la unión de las palabras deduplicadas, no de los textos crudos.
- **Silencio.** Un chunk sin texto ni palabras se saltea (`transcription.chunk_without_speech`) y no se deduplica contra él. Si ningún chunk tiene habla, `AINoSpeechDetectedError` (no reintentable): nunca se seleccionan clips sobre un transcript vacío.
- **Facturación.** Un chunk cuenta como cobrado apenas Groq responde, antes de parsearlo. El costo es la suma de `estimate_asr_cost` por chunk, que aplica el mínimo facturable por request de la tabla de precios (ver [07](07-capacidad-costos-y-operacion.md)). `audio_seconds` es la suma de la duración de cada chunk enviado, así que los 2 s de cada solapamiento cuentan dos veces. Un chunk sin precio deja el costo en `None`.
- **Fallo a mitad.** Si algo falla después de cobrar al menos un chunk, el provider cuelga del error original un `usage_attempts` con lo cobrado y lo re-lanza sin cambiar su tipo. Si el fallo fue un timeout de lectura, un corte de conexión o un error inesperado, o si antes se reintentó un chunk después de un corte de conexión, el costo queda `None` (`is_billing_uncertain`). Una conexión que nunca se estableció no lo cambia.

| Error de Groq | Clase | ¿Reintenta? |
|---------------|-------|-------------|
| 401, 403 | `AIAuthenticationError` | No |
| 429 | `AIRateLimitError` (guarda `retry_after`: lo usa el reintento del chunk; el pipeline aplica su propio backoff) | Sí: hasta 2 veces el mismo chunk, después Celery |
| Otro 4xx salvo 408, 409, 425 | `AIInvalidRequestError`, `AIQuotaExceededError` (402) o `AIContentFilterError` | No |
| 5xx | `AIServerError` | Sí: hasta 2 veces el mismo chunk, después Celery |
| Error desconocido (por ejemplo, una respuesta 200 que no se puede decodificar) | `AIUnexpectedProviderError` (cobro incierto) | Sí, solo Celery |
| Timeout de lectura | `AITimeoutError` | Sí, solo Celery (el chunk pudo haberse cobrado) |
| Timeout al conectar o esperando el pool, conexión rechazada | `AIConnectionNotEstablishedError` (no cobra) | Sí: hasta 2 veces el mismo chunk, después Celery |
| Conexión u `OSError` | `AIConnectionError` | Sí: hasta 2 veces el mismo chunk, después Celery |
| Respuesta que no se puede parsear | `AIContractValidationError` | No |
| `SoftTimeLimitExceeded` | Se re-lanza sin envolver | No |

### Camino legacy: Whisper local

Con `backend=local`, `_stage_transcribe` usa el tamaño `base`. El modelo se carga recién en la primera llamada (`whisper.load_model`, en CUDA si hay, si no en CPU) y transcribe con `fp16=False` y tiempos por palabra. El resultado se arma con el mismo contrato (`TranscriptionResult`) y un `ProviderUsage` con `provider="local"`, `model="whisper-base"` y costo `0.0`: la inferencia local no tiene cargo. Un texto vacío también lanza `AINoSpeechDetectedError`.

## Flujo: moderación

```mermaid
sequenceDiagram
    participant St as _stage_moderate
    participant DB as DB
    participant SH as AI_Security_Shield
    participant OAI as OpenAI Moderation

    St->>DB: busca un ModerationOverride del proyecto
    alt hay override
        St->>St: outcome overridden sin llamar a la API
    else sin override
        St->>SH: check_content_safety(_moderation_payload)
        SH->>SH: split_into_blocks de MODERATION_BLOCK_CHARS
        loop cada bloque, en orden
            SH->>OAI: moderations.create con MODERATION_MODEL
            OAI-->>SH: flagged y categorías
            SH->>SH: categorías marcadas menos las no bloqueantes
            opt queda alguna
                SH-->>St: UnsafeContentError y corta
            end
        end
        SH-->>St: pasa
    end
    alt pasó o tiene override
        St->>DB: metadata.moderation y advance a moderated en una transacción
    else excepción
        St->>DB: metadata.moderation con la clase del error
        St-->>St: re-lanza al handler del pipeline
    end
```

1. `_moderation_payload` junta, separados por salto de línea, todo lo que llega al LLM de selección y no es nuestro: `title`, `metadata.selection_criteria` y el transcript (`metadata.full_text`, o los textos de `transcript_data`). El texto crudo de `metadata.pte_prompt` no entra; sí entra el `selection_criteria` que el parser haya aplicado.
2. `check_content_safety` falla cerrado. Sin `OPENAI_API_KEY` lanza `ModerationBlockedError` antes de llamar. El cliente se crea con `timeout=MODERATION_TIMEOUT_SECONDS` y `max_retries=0`: el SDK no reintenta; la espera ante un 429 es del propio chequeo (punto 5) y el resto de los reintentos son de Celery. Un payload vacío pasa sin llamar.
3. El texto se corta en bloques de hasta `MODERATION_BLOCK_CHARS` caracteres, en espacios, y se revisan en orden. El veredicto es por categoría: las de `MODERATION_NON_BLOCKING_CATEGORIES` (`harassment`, `violence`, `self-harm`, `illicit`) solo se miden; cualquier otra marcada bloquea, incluidas las que la API agregue. Un `flagged` sin categorías cuenta como `unclassified` y bloquea. Los nombres se normalizan (`self-harm/intent` y `self_harm_intent` son iguales).
4. Si no hay veredicto, `_classify_moderation_failure` mira el status HTTP. Una respuesta con forma inesperada (por ejemplo, `flagged` que no es bool) se trata como falta de veredicto, nunca como "seguro".
5. **Límite de pedidos del proveedor.** Una key del plan gratis de OpenAI permite 3 pedidos de moderación por minuto, y un video de 23 minutos ya son 3 bloques. Un 429 que no es `insufficient_quota` no corta el chequeo: `check_content_safety` espera y reintenta **el mismo bloque**.
   - La espera sale de los headers de la respuesta (`retry-after-ms`, `retry-after` o `x-ratelimit-reset-requests`); sin ellos, 20 s. Cada espera va de 1 s a 60 s.
   - Hay dos topes: 3 esperas por bloque y `MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS` (120 s) de espera total por chequeo. Una espera que no entra en lo que queda no se duerme: el chequeo lanza `ModerationUnavailableError`, como antes, y la tarea reintenta. Con `0` no espera nunca.
   - `MODERATION_MAX_RPM` es opcional y espacia los pedidos antes de mandarlos: como mucho esa cantidad por minuto entre todos los workers (`_pace_requests` cuenta en el cache, clave `moderation:rpm_window`). No es atómico: si dos workers se pisan, el 429 que resulte se espera igual. Esa espera sale del mismo tope total. Para una key del plan gratis, `MODERATION_MAX_RPM=3`.
   - Cada espera se loguea como `moderation.rate_limit_wait` con el motivo (`429` o `max_rpm`), el bloque y los segundos, sin texto.
6. **Un reintento no empieza de cero.** Cada bloque que pasa se recuerda en el cache (`moderation:passed:<hash>`) durante `MODERATION_PASSED_BLOCK_TTL_SECONDS` (1 h). El hash es un HMAC-SHA256 con `SECRET_KEY` del texto del bloque, el modelo y las categorías que no bloquean; el valor es la lista de categorías no bloqueantes que tenía marcadas. Nunca se guarda texto. Un reintento, de Celery o un re-despacho, manda solo los bloques que faltan. Si cambia el texto de un bloque, el modelo o la lista de categorías, el hash es otro y ese bloque se revisa de nuevo. Un bloque bloqueado no se recuerda nunca. Un valor del cache que no es una lista de categorías que pasan con la política actual se ignora y el bloque se revisa. Si el cache no responde, se revisa todo: el cache solo ahorra llamadas, no decide un veredicto que la API no dio.
7. `_stage_moderate` guarda solo el resultado y la latencia (`metadata.moderation`), nunca texto. Si la moderación falla, guarda la clase del error en `outcome` y re-lanza: el pipeline decide reintentar o fallar con reembolso ([02](02-pipeline-de-ingesta.md#flujo-fallo-reintentos-y-reembolso)). La moderación no escribe filas de `AIUsageRecord`.

| Resultado | Excepción (`code`) | ¿Reintenta? | `moderation.outcome` y `pipeline_error_code` | Reembolso |
|-----------|--------------------|-------------|-----------------------------------------------|-----------|
| Ninguna categoría bloqueante | — | — | `passed` | — |
| Hay `ModerationOverride` | — | — | `overridden` | — |
| Contenido bloqueado | `UnsafeContentError` | No | `UnsafeContentError` | Sí, el proyecto no tiene clips |
| Sin veredicto transitorio: timeout, conexión, 5xx, 408, 409, respuesta inválida, o un 429 sin `insufficient_quota` que sigue después de las esperas | `ModerationUnavailableError` (`moderation_unavailable`) | Sí, con el backoff del pipeline | `ModerationUnavailableError` | Solo si se agotan los reintentos |
| Sin key u otro 4xx | `ModerationBlockedError` (`moderation_misconfigured`) | No | `ModerationBlockedError` | Sí |
| 429 con `insufficient_quota` | `ModerationBlockedError` (`moderation_quota`) | No | `ModerationBlockedError` | Sí |

### Override de moderación

`ModerationOverride` es un registro de auditoría: proyecto, `created_by` y `reason` obligatorio. En el admin se crea pero no se edita ni se borra. `ModerationOverrideAdmin.save_model` guarda al admin que lo crea y, si el proyecto está en `failed`, guarda una cadena nueva en `metadata['ingestion_chain']` y encola `process_initial_ingestion` con esa cadena, con `transaction.on_commit`: solo ese mensaje reabre el proyecto ([02](02-pipeline-de-ingesta.md#cadenas-de-mensajes)). La cadena se guarda solo si el proyecto sigue `failed`: si un re-despacho lo reabrió mientras tanto, no se encola nada y el admin avisa que ya no está en FAILED. Uno que falló con `IngestionStuck` también se re-encola, y el admin avisa que corre sin volver a cobrar: su reserva se había devuelto. La corrida reabre el proyecto en `transcribed` (la última etapa completa), `_stage_moderate` encuentra el override, guarda `outcome=overridden`, loguea `pipeline.moderation_overridden` y avanza sin llamar a la API. Si el proyecto no está `failed`, el override queda registrado y no se re-encola nada. Tampoco con `pipeline_error_code=IngestionNotQueued`: la creación lo devolvió porque no pudo encolar su ingesta y el pipeline no lo reabre nunca, así que el admin avisa que no se re-encola y que el usuario tiene que crearlo de nuevo ([01](01-creacion-de-proyecto.md)).

## Flujo: selección de clips

Un proyecto `single_edit` no pasa por esta etapa: `_stage_whole_video` crea un solo clip con el video entero (ver [02](02-pipeline-de-ingesta.md)).

```mermaid
sequenceDiagram
    participant St as _stage_select_clips
    participant G as CapacityGate
    participant SE as SelectionEngine
    participant LP as LiteLLMSelectionProvider
    participant LL as litellm
    participant CV as clip_validation
    participant DB as DB

    St->>G: reserve tokens en el primario y en el fallback con key
    St->>SE: select_viral_clips_detailed(transcripción, duración, max_clips, criterio)
    SE->>SE: _resolve_duration y _target_clip_count
    SE->>LP: select_clips(transcript, duration, target, style, segments, criteria)
    LP->>LP: build_timestamped_transcript y _build_messages
    LP->>LL: completion con el primario (response_format, timeout, num_retries 0)
    LL-->>LP: contenido y usage
    LP->>CV: _parse_response y sanitize_clips
    alt el primario dio clips válidos
        LP-->>SE: resultado con un intento
    else falla el primario (error, JSON inválido o sin clips)
        alt _has_fallback
            LP->>LL: completion con el fallback y los mismos mensajes
            LL-->>LP: contenido y usage
            LP->>CV: _parse_response y sanitize_clips
            LP-->>SE: resultado o error clasificado, con los dos intentos
        else sin fallback
            LP-->>SE: error clasificado del primario
        end
    end
    SE-->>St: AIExecutionResult o excepción
    St->>G: settle con los tokens reales de cada intento
    St->>DB: VideoClip draft, ai_rationale_log, selection_usage y advance
    St->>DB: record_usages stage selection, una fila por intento
```

1. `_stage_select_clips` arma los datos: `full_text`, `duration` (si falta en `metadata`, la mide con `_probe_video`), `resolution`, los `segments` de `transcript_data`, el título, el `editing_style`, `metadata.max_clips` y `metadata.selection_criteria`. Llama a `v2_enabled_for(project)` y guarda en `selection_effort` el nivel de razonamiento que de verdad se envía al primario (`default` si no se envía ninguno).
2. **V2.** `_reserve_selection` reserva en el primario y, si es otro modelo con key, en el fallback. Después de la llamada, `settle` ajusta con los tokens reales de cada intento y devuelve lo del modelo que no se usó; un intento con cobro incierto (timeout o corte de conexión) conserva su reserva. `SelectionEngine.select_viral_clips_detailed` resuelve la duración (la del video; si falta, el final del transcript; si tampoco hay, `ValueError`) y la cantidad objetivo: 1 clip bajo 2 min, 2 bajo 5, 4 bajo 15, 8 bajo 30 y 12 desde ahí (3 sin duración), bajada a `max_clips` si el usuario pidió menos.
3. `LiteLLMSelectionProvider` toma el primario de `AI_DEFAULT_LLM_MODEL` y el fallback de `AI_FALLBACK_LLM_MODEL`. Valida `AI_LLM_REASONING_EFFORT` al construirse (un valor inválido lanza `ImproperlyConfigured` antes de pagar), apaga el caché de respuestas de LiteLLM (`litellm.cache = None`) y no pide resúmenes de razonamiento a Gemini (`apply_litellm_defaults`).
4. **Llamada.** `_call_llm` resuelve la key del proveedor por el prefijo del modelo (`gemini/`, `openai/`, `groq/`, `xai/`; sin prefijo es OpenAI) y la pasa en la llamada: nunca toca `litellm.api_key`. Llama con temperatura 0.1 (`temperature_kwargs`, en `llm_options.py`). LiteLLM avisa en cada llamada a un modelo Gemini 3 que una temperatura menor a 1.0 «can cause infinite loops, degraded reasoning performance»: con `AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE=True` no se les manda temperatura y usan su default. Está apagado por defecto, porque todos los ensayos corrieron con 0.1 y ninguno sin temperatura: hay que probarlo en un ensayo antes de prenderlo. Usa el timeout de `_timeout_for(model)` y `num_retries=0`. El timeout es `AI_LLM_TIMEOUT_SECONDS`, salvo en el intento del modelo primario cuando hay un fallback que puede contestar (`_has_fallback`): ahí es `AI_LLM_PRIMARY_TIMEOUT_SECONDS` (20 s). En el ensayo 8 el primario colgado hacía esperar los 60 s enteros antes del fallback en cada paso con IA. Vale también para el parser de prompts y el texto de las publicaciones, que usan el mismo `_call_llm`. Los nombres de modelo se comparan sin mayúsculas ni espacios (`_same_model`). Además manda, si el modelo razona según LiteLLM, `reasoning_effort`. La salida estructurada depende del proveedor: `json_schema` no estricto para OpenAI, `json_object` con `response_schema` para Gemini y `json_object` para el resto, con el esquema generado de `ClipSelectionResult`. Si el proveedor rechaza el pedido por el esquema, repite una vez con `json_object`.
5. **Fallback.** Cualquier fallo del primario, salvo `SoftTimeLimitExceeded`, prueba el fallback una vez si `_has_fallback`: tiene que ser otro modelo y tener key. El error que sale es el clasificado del **último** intento, así que si el primario dio `AIEmptySelectionError` y el fallback un 429, la etapa se reintenta. Cada intento queda en `attempts` (o en `usage_attempts` del error) con su `role`.
6. **Persistencia.** Con la fila bloqueada: si el proyecto no tiene clips, crea un `VideoClip` en `draft` por sugerencia (`title`, `start_time`, `end_time`, `virality_score` entero, `ai_reasoning`); si ya los tiene (intento anterior), no duplica. Una lista vacía lanza `AIEmptySelectionError`. Escribe `ai_rationale_log`, `metadata.selection_usage` y `metadata.selection_reasoning_effort` y avanza a `clips_selected`. `hook_text` y `hashtags` del modelo no se guardan.

### Prompt y aislamiento

- El transcript va como líneas `[START-END] texto` con dos decimales (`build_timestamped_transcript`). Una línea dura hasta 10 s y se corta antes si hay un silencio de más de 1,5 s o si termina una oración y ya lleva 3 s. Los `[` y `]` del texto pasan a paréntesis y los saltos de línea a espacios, para que el audio no pueda falsificar una línea. El total se corta en `AI_LLM_MAX_TRANSCRIPT_CHARS` (`transcript_formatter.truncated`).
- Todo lo que no es nuestro va entre `<user_input>` con `isolate_user_input`, que antes lo escapa con `html.escape`. El system prompt dice que ese contenido es dato y que no se siguen instrucciones que aparezcan ahí.
- Con líneas, el prompt exige que `start` sea el inicio de una línea y `end` el final de la misma u otra posterior. Sin líneas (transcript sin tiempos) se avisa `selection.ungrounded_transcript` y el modelo estima.
- Reglas del prompt: la cantidad objetivo, la duración de `AI_CLIP_MIN_SECONDS` a `AI_CLIP_MAX_SECONDS`, tiempos dentro de `[0, duración]`, sin superposición y el estilo de edición. El estilo solo pasa si es un slug de una palabra (`_safe_editing_style`); si no, va `dynamic`.
- **Criterio de selección (PTE-02).** `normalize_selection_criteria` lo deja en una línea de hasta 300 caracteres imprimibles. Va en su propio bloque `<user_input>` después del transcript, descripto como preferencia: elige qué momentos preferir, pero no cambia reglas, formato, cantidad ni límites. Sin criterio, el prompt es idéntico al anterior.
- El título del proyecto solo lo usa el selector legacy; el prompt V2 no lo incluye.
- **Idioma de los textos.** El prompt está en inglés, así que dice en qué idioma se escriben `title`, `reasoning`, `hook_text` y `hashtags`: «Write … in the language of the video: Spanish (es). Never translate them into English or any other language…». Sin esa regla, el mismo video en castellano daba títulos y «Por qué» a veces en castellano y a veces en inglés, según el modelo. El idioma lo elige `selection_language`, en este orden: el que detectó la transcripción (`metadata.transcript_language`, que escribe `_stage_transcribe`), si no hay `AI_TRANSCRIPTION_LANGUAGE`, y si tampoco, castellano. Siempre pasa por `language_code`, que solo devuelve códigos de una lista cerrada: un valor raro nunca llega al prompt. Los proyectos transcriptos antes de este cambio no tienen `transcript_language` y usan el setting o castellano. La regla es la misma en la pasada 1 de la selección v2 (y en su pedido de más candidatos) y en el selector legacy, que solo nombra `title` y `reasoning`. La rúbrica no cambia: ya pide sus motivos en castellano.

### Respuesta y uso de tokens

`_parse_response` saca los cercos de código, parsea JSON y acepta una lista suelta o las claves `viral_clips`, `moments`, `data`, `results` o `items`. Sin lista de clips lanza `AIContractValidationError`; si ningún clip sobrevive a la validación, `AIEmptySelectionError`. Los dos son no reintentables y los dos disparan el fallback.

`_extract_usage` arma el `ProviderUsage`:

- `prompt_tokens` y `completion_tokens` del `usage` de LiteLLM.
- `reasoning_tokens`: lo que el total del proveedor supera a prompt + completion (Gemini factura el razonamiento como salida, fuera de `completion_tokens`). Si esa diferencia es 0 y `completion_tokens_details.reasoning_tokens` trae un valor, se lo separa de `completion_tokens`. El total no cambia.
- `cache_read_tokens` de `cache_read_input_tokens` o de `prompt_tokens_details.cached_tokens`, y `cached=True` si es mayor que 0.
- `resolved_model`: el modelo que el proveedor dice haber usado. El costo lo calcula `estimate_llm_cost` ([07](07-capacidad-costos-y-operacion.md)).

### Validación de clips

`sanitize_clips` lo comparten V2 y legacy. Primero revisa cada candidato por separado; después los ordena por `virality_score` y decide superposición, cantidad y duración.

```mermaid
flowchart TD
    A["Candidato del modelo"] --> B{"¿Es un ViralClip válido?"}
    B -->|no| X1["invalid"]
    B -->|sí| C{"¿Empieza en o después del final del video?"}
    C -->|sí| X2["out_of_range"]
    C -->|no| D["Si termina después del final, se recorta (clamped)"]
    D --> E{"¿Hay timeline de palabras?"}
    E -->|sí| F["Snap de inicio y fin a bordes de palabra (snapped)"]
    E -->|no| G{"¿Dura menos de MIN_CLIP_SECONDS?"}
    G -->|sí| X3["too_short"]
    G -->|no| H["Segunda pasada, de mayor a menor virality_score"]
    F --> H
    H --> I{"¿Se superpone con uno aceptado?"}
    I -->|sí| X4["overlapping"]
    I -->|no| J{"¿Ya hay target_count aceptados?"}
    J -->|sí| X5["excess"]
    J -->|no| K{"¿Modo anclado?"}
    K -->|no| OK["Aceptado"]
    K -->|sí| L{"¿_fit_duration lo deja entre el mínimo y el máximo?"}
    L -->|sí| OK
    L -->|no| X6["duration_unmet"]
    OK --> Z["Los aceptados vuelven al orden en que los devolvió el modelo"]
```

1. **Válido** es un `ViralClip`: números, título de 1 a 250 caracteres, `reasoning` no vacío, `virality_score` entre 0 y 100, `end > start` y un `start` finito.
2. **Modo anclado.** `word_timeline` arma la línea de tiempo solo si al menos el 90 % de los ítems de `transcript_data` no tienen espacios (son palabras). Un borde natural es la última palabra, un final de oración (`.`, `!`, `?`, `…`) o un silencio de al menos `AI_CLIP_PAUSE_SECONDS`. Sin palabras (segmentos o sin transcript) el único mínimo es `MIN_CLIP_SECONDS` = 1 s: el rango de 15 a 60 s queda solo como pedido en el prompt.
3. **Snap.** El inicio va al inicio de palabra más cercano y el fin al final de palabra más cercano si están a `AI_CLIP_SNAP_TOLERANCE_SECONDS` o menos. Si el borde cae dentro de una palabra, va al borde de esa palabra: nunca se corta una palabra.
4. **Duración** (`_fit_duration`), con mínimo `AI_CLIP_MIN_SECONDS` (o el tramo que cubren las palabras, si es menor: un video corto igual da un clip) y máximo `AI_CLIP_MAX_SECONDS`. Si es muy largo, el fin retrocede al último borde natural que respete el mínimo y el máximo (`trimmed`). Si es muy corto, el fin avanza al primer borde natural que alcance el mínimo o, si no, el inicio retrocede al inicio natural más cercano, siempre que no pise un clip de mayor puntaje (`extended`). Si nada sirve, se descarta (`duration_unmet`).
5. Solo se loguean conteos (`selection.clips_sanitized`), nunca títulos ni razonamientos.

### Camino legacy

Con V2 apagado para el proyecto, `_stage_select_clips` llama a `SelectionEngine.select_viral_clips(..., v2_enabled=False)` sin volver a leer el switch. `_select_legacy` usa `GeminiFlashStrategy` (el mismo `AI_DEFAULT_LLM_MODEL`) en una sola llamada `json_object`, sin fallback, con las mismas reglas de aislamiento, criterio, `reasoning_effort` y validación (`sanitize_clips`). Agrega el título aislado al prompt y completa `virality_score=0` y `reasoning="-"` si faltan. Los errores del proveedor pasan por `classify_llm_error`, así que reintenta lo mismo que V2. Una key ausente o una respuesta vacía lanzan `ValueError` (no reintentable). La reserva de capacidad es solo del primario y nunca se ajusta: la llamada legacy no informa tokens.

## Selección v2 (optativa, apagada por defecto)

Con `AI_SELECTION_V2_ENABLED=True` y el proyecto en V2 (`v2_enabled_for`), la selección la hace `TwoPassSelectionProvider` ([services/ai/selection_v2.py](../../back/apps/videos/services/ai/selection_v2.py)) en vez de `LiteLLMSelectionProvider`. **Con el setting en `False` (el default) nada de esta sección corre:** el prompt, la llamada, la reserva de capacidad, las filas de uso y los clips son los de [Flujo: selección de clips](#flujo-selección-de-clips). Lo prueban `FlagOffTests` (la misma llamada y los mismos clips que el código anterior, guardados en `tests/services/golden/selection_flag_off.json`) y `StageOffTests`. El selector legacy no cambia con ningún valor del setting.

```mermaid
sequenceDiagram
    participant St as _stage_select_clips
    participant G as CapacityGate
    participant V2 as TwoPassSelectionProvider
    participant LL as litellm
    participant CV as clip_validation

    St->>G: reserve con _selection_v2_demand (3 requests)
    St->>V2: select_clips(..., rules=rules_for(clip_length))
    V2->>LL: pasada 1, candidatos: el doble de clips (primario y, si falla, fallback)
    LL-->>V2: candidatos
    V2->>CV: sanitize_clips con cortes refinados
    opt menos candidatos válidos que clips pedidos y hay lugar en el video
        V2->>LL: una llamada más por los que faltan, fuera de los rangos tomados
        opt sigue faltando y hay fallback
            V2->>LL: una llamada al modelo de fallback
        end
    end
    V2->>LL: pasada 2, rúbrica de cada candidato (primario y, si falla, fallback)
    LL-->>V2: puntajes y motivos
    V2->>V2: choose_clips: los mejores, sin solaparse y variados
    V2-->>St: clips, rubrics, attempts con todas las llamadas
    St->>G: settle con los tokens reales de cada llamada
```

### Duración que elige la persona

`clip_length` se guarda en `metadata` y lo lee `rules_for` ([services/ai/clip_length.py](../../back/apps/videos/services/ai/clip_length.py)):

| `clip_length` | Rango | Nota |
|---------------|-------|------|
| `auto` o ausente | `AI_CLIP_MIN_SECONDS` a `AI_CLIP_MAX_SECONDS` (15 a 60 s) | Lo de siempre |
| `short` | 15 a 30 s | |
| `medium` | 30 a 60 s | |
| `long` | 60 a 90 s | |

- El rango va al prompt («Each clip should be 60-90 seconds long») y a `ClipRules` del proyecto, así que `sanitize_clips` lo hace cumplir en modo anclado.
- **Tope del render.** El máximo nunca pasa `max_render_segment_seconds()` (`RENDER_CLIP_SOFT_TIME_LIMIT / RENDER_CLIP_SECONDS_PER_SECOND`, 1800 s por defecto), el mismo tope que revisa la aprobación. Si ese tope queda bajo el mínimo del rango, el mínimo baja con él.
- **De dónde sale.** Del campo `clip_length` de la creación ([01](01-creacion-de-proyecto.md)) o del prompt ([04](04-prompt-to-edit.md#duración-de-los-clips-con-selección-v2)). No se puede cambiar después: la selección corre una vez.
- **Candidatos.** La pasada 1 pide el doble de clips hasta lo que el video aguanta (`duración // mínimo`) y hasta 24. Un video de 5 minutos con `long` aguanta 5 clips de 60 s.
- Con el setting apagado, `rules_for` devuelve los settings aunque el proyecto tenga `clip_length`.

### Cortes: gancho al inicio e idea completa al final

`ClipRules.refined()` prende dos pasos más de `sanitize_clips` en modo anclado, después de `_fit_duration` (`_refine_boundaries`):

1. **Inicio.** Si el clip abre en medio de una oración, el inicio va al inicio de oración más cercano dentro de `AI_CLIP_SENTENCE_SNAP_SECONDS` (3 s). Después se sacan las muletillas del principio (`_FILLERS`: «bueno», «eh», «entonces», «o sea», «a ver», «como les decía»...) mientras el inicio no se mueva más que `AI_CLIP_SNAP_TOLERANCE_SECONDS` (1 s). Una muletilla de varias palabras se saca entera o se deja. **Solo se saca si está separada de lo que sigue**: su última palabra lleva puntuación (`,`, `;`, `:`, `.`, `…`, `!`, `?`) o después viene una pausa de al menos `AI_CLIP_PAUSE_SECONDS`. «Bueno, hoy vamos a…» pierde «Bueno,»; «Bueno es el que ayuda», «Como decía mi abuela, …», «A ver si entendemos», «Entonces fue cuando…» y «O sea que perdimos» quedan enteros, porque ahí esas palabras son la oración. Palabras que casi siempre son contenido («este», «nada», «y») no están en la lista.
2. **Fin.** Si el clip termina en medio de una oración, el fin va a un borde natural que el rango permita: primero un final de oración (puntuación) dentro de `AI_CLIP_SENTENCE_SNAP_SECONDS`, después una pausa dentro de ese margen. Si no hay ninguno tan cerca, el fin queda donde estaba y se cuenta (`open_end`). Nunca salta más lejos: cambiaría la duración del clip, y con ella lo que cuesta el render, y podría tragarse otro clip.
3. **Lo que no cambia.** Todo borde es el borde de una palabra (sigue el anclaje de #68), la duración queda en el rango y un clip nunca crece sobre otro de mayor puntaje ni sobre un rango ya tomado. Si ninguna variante cumple eso, el clip queda como lo dejó `_fit_duration`.
4. El prompt de la pasada 1 pide lo mismo al modelo (`_extra_selection_rules`). Se loguean conteos: `selection.clips_refined kept filler_trimmed sentence_snapped open_end`.

### Dos pasadas y rúbrica

1. **Pasada 1.** `LiteLLMSelectionProvider.select_clips` sin cambios (primario y un fallback), con las reglas de corte en el prompt y `target_count` = candidatos.
2. **Pasada 2.** Una llamada con el texto de cada candidato (`clip_text`, aislado en `<user_input>`) y el schema `_RubricAnswer`. Cinco criterios, cada uno de 0 a 3 con un motivo de una línea en español: `hook` (gancho en los primeros 3 s), `context` (se entiende sin el resto), `payoff` (cierre), `emotion` (emoción o novedad) y `shareability` (se compartiría). También un `topic` de 1 a 3 palabras y, si hay criterio de selección, `matches_preference`.
3. **`parse_rubric`** lee cada candidato por separado: un puntaje fuera de rango se ajusta, un candidato mal formado se deja afuera, los motivos quedan en una línea de hasta 160 caracteres. Si no se pudo leer ninguno es `AIContractValidationError` y prueba el fallback.
4. **`choose_clips`** se queda con los mejores `target_count` por total (0 a 15), nunca dos que se solapen. El total de la rúbrica y el puntaje de la pasada 1 son dos escalas y no se comparan, así que el orden va por grupos: primero los que la rúbrica puntuó con `RUBRIC_FLOOR_TOTAL` (5 de 15) o más, después los que no puntuó (una respuesta parcial; entre ellos manda el puntaje de la pasada 1) y al final los que puntuó por debajo de ese piso: un clip leído y encontrado flojo no pasa adelante de uno que nadie leyó. Un candidato sobre lo mismo que uno ya elegido (mismo `topic` o 60 % de las palabras en común) pierde 2 puntos; uno que coincide con el criterio del usuario gana 2. Los elegidos vuelven en el orden del video.
5. **Qué guarda.** `VideoClip.selection_rubric` = `{version, total, max, criteria: {<criterio>: {score, reason}}, topic}` (más `hook_moved_from` y `hook_before` si el [gancho](#gancho-de-la-rúbrica-optativo-apagado-por-defecto) movió el inicio). **`virality_score` sigue siendo el de la pasada 1** en todos los clips, puntuados o no: así ese número está siempre en una sola escala (la del modelo, 0 a 100) y el total de la rúbrica se lee en la rúbrica. `ai_rationale_log.raw_ai_output` lleva la misma `rubric`. Las rúbricas viajan en `AIExecutionResult.clip_rubrics`, un campo que solo escribe `selection_v2`; la etapa lo lee solo con el setting prendido y nunca lee `data.metadata`, que es parte del schema de respuesta del modelo y puede traer cualquier cosa. El serializer de clips la devuelve como `selection_rubric` (`null` en todo clip elegido sin selección v2).
6. **Si la rúbrica falla** en los dos modelos, los clips conservan el puntaje de la pasada 1 y quedan sin rúbrica: una selección ya pagada no se pierde. Un transcript sin tiempos no pasa por la rúbrica.

### Gancho de la rúbrica (optativo, apagado por defecto)

La v2 mejoró el contexto y el cierre de los clips, pero no el arranque: en una corrida real, la mitad de los clips sacó 1 en `hook` («Comienza en medio de una frase», «Empieza con una referencia personal poco atrapante»). Con `AI_SELECTION_HOOK_ENABLED=True` la selección usa la misma rúbrica para mover el inicio del clip a la frase que mejor engancha.

**Con el setting en `False` (el default) nada de esto corre:** la v2 manda los mismos prompts y el mismo schema, hace las mismas llamadas y guarda los mismos clips y la misma rúbrica. Lo prueba `HookOffTests` contra `tests/services/golden/selection_v2_hook_off.json`, capturado con el código anterior. El setting solo se lee con la v2 prendida: sin `AI_SELECTION_V2_ENABLED` no hace nada.

No suma llamadas, proveedores, dependencias ni migraciones. Para mover un inicio necesita tiempos por palabra: con un transcript por segmentos la llamada de la rúbrica es la de siempre y ningún inicio se mueve. **El punto 5 (gancho bajo, al final) no depende de eso:** con el setting prendido aplica siempre que haya rúbrica, también con un transcript sin tiempos por palabra. Ahí no se mueve nada, pero el orden en que se eligen los clips sí cambia respecto de la v2 sin el gancho.

1. **Qué se le pide al modelo.** La llamada de la rúbrica (la pasada 2, la misma) pide además, por candidato, un `opening`: `quote` (las primeras 5 a 12 palabras de la frase con la que debería abrir el clip, **copiadas textual** de la transcripción), `score` (el gancho de 0 a 3 si el clip arrancara ahí) y `reason` (una línea en español). Es una cita y no un tiempo, para que el modelo no pueda inventar un timestamp. El prompt le dice el límite: la frase tiene que estar en los primeros `AI_SELECTION_HOOK_INSIDE_SECONDS` segundos del candidato o en su línea `BEFORE`. Para que pueda citar la provocación que dispara la escena, el prompt muestra arriba de cada candidato una línea `BEFORE <id>:` con lo que se dice justo antes (no es parte del clip y no se puntúa). El schema es `_HookRubricAnswer`.
2. **Dónde se busca la cita** (`locate_quote`). Entre las palabras con tiempo. Solo sirve si empieza en una ventana alrededor del inicio del candidato: hasta `AI_SELECTION_HOOK_BEFORE_SECONDS` (15 s) antes y hasta `AI_SELECTION_HOOK_INSIDE_SECONDS` (15 s) adentro del clip, sin pasar su fin. Cada uno vale 30 s como máximo: un valor más grande se lee como 30 (`HOOK_WINDOW_MAX_SECONDS`), y uno negativo o que no es un número, como el default.
   - **Se busca en todo lo que el modelo leyó del candidato** (su línea `BEFORE` y el clip entero), no solo en la ventana. Si el mejor lugar está fuera de la ventana, la cita era de más adentro: se cuenta `out_of_window` y el inicio no se mueve. Así una cita del segundo 45 no se confunde con una frase parecida del segundo 1.
   - No cuentan mayúsculas, acentos ni puntuación.
   - La cita se encuentra en una palabra igual a su primera palabra cuando, desde ahí, aparece en orden al menos el 80 % de sus palabras (`HOOK_MATCH_MIN`: 4 de 5, 10 de 12). La transcripción puede tener hasta 2 palabras que la cita se salteó.
   - Dos palabras son la misma si son iguales, o si son casi iguales (un plural, un error de tipeo en una palabra larga): misma primera letra, 5 letras o más cada una, sin números y un parecido de 0,88 o más. «pero» y «perro», «nunca» y «nuca», «antes» y «entes», «siempre» y «siembre» son palabras distintas. Un número distinto es otra palabra.
   - Una cita de menos de 3 palabras no se busca. De una de más de 16 se leen las primeras 16.
   - Si no aparece (`not_found`) o aparece igual de bien en dos lugares (`ambiguous`), aunque uno de los dos esté fuera de la ventana, el inicio queda como estaba.
3. **Cuándo se mueve el inicio** (`apply_hooks` y `clip_validation.reopen_clip`). Solo si se cumple todo esto:
   - El gancho nuevo puntúa **más** que el actual. Con el mismo puntaje no se mueve.
   - El inicio cae en el inicio de la oración de la cita: en esa palabra o en el inicio de oración inmediatamente anterior, a no más de `AI_CLIP_SENTENCE_SNAP_SECONDS` (3 s). Nunca salta a la oración siguiente, porque la cita quedaría afuera del clip. Se sacan las muletillas del principio con la misma regla de los cortes. Todo borde es el borde de una palabra.
   - **Sigue siendo el clip que se puntuó.** Al menos la mitad del tramo original tiene que quedar adentro del clip movido (`REOPEN_MIN_KEPT_SHARE = 0.5`). Si queda menos, no se mueve y se cuenta `rejected_coverage`: la rúbrica (cierre, contexto, total) estaría describiendo otro clip. Un inicio que se mueve hacia atrás conserva todo.
   - La duración queda en el rango del proyecto (`rules_for(clip_length)`). **El fin nunca se mueve hacia atrás:** si el clip queda más largo que el máximo, no se mueve. Si queda más corto que el mínimo, el fin va al próximo borde natural que alcance el mínimo sin pasar el máximo, y solo si está a no más de `AI_CLIP_SENTENCE_SNAP_SECONDS` (3 s) del fin actual, el mismo margen de los cortes. Si no hay, no se mueve (`rejected_duration`).
   - No toca a **ningún otro candidato** (elegido o no) y queda dentro del video. Así lo que se elija después no se puede solapar. Los candidatos con mejor total se mueven primero.
4. **Rúbrica coherente con el clip.** En un clip movido, `criteria.hook` pasa a ser el puntaje y el motivo del arranque nuevo y `total` se vuelve a sumar. Se agregan `hook_moved_from` (el segundo donde empezaba) y `hook_before` (el `{score, reason}` que tenía). Un clip que no se movió no lleva ninguno de los dos. La cita no se guarda ni se loguea. `virality_score` sigue siendo el de la pasada 1.
5. **Gancho bajo, al final.** Después de mover, `choose_clips` deja para el final a los candidatos con `hook` de 1 o menos (`HOOK_LOW_SCORE`), junto con los que están bajo `RUBRIC_FLOOR_TOTAL`. Se usan solo si hacen falta para llegar a la cantidad pedida: la cantidad de clips nunca baja por esto.
6. **Logs.** Solo conteos: `selection_v2.hook_applied candidates openings moved unchanged no_opening not_better not_found ambiguous out_of_window rejected_boundary rejected_coverage rejected_duration rejected_overlap`. Los mismos conteos van en `selection_stats["hook"]`. Si mover falla por un error inesperado, se loguea `selection_v2.hook_failed` con la clase del error y los clips quedan como estaban: una selección ya pagada no se pierde.
7. **La web.** En Revisión, dentro de «Puntaje por criterio», un clip movido suma la línea «Inicio movido al gancho (antes 01:52)».

**Costo.** Es una estimación. La llamada de la rúbrica lee unos 60 tokens más por candidato (la línea `BEFORE`) y escribe unos 40 más (el `opening`). Con 16 candidatos son cerca de 0,003 USD más por video con `gemini/gemini-3.8-flash`. La reserva de capacidad es la misma de la v2; `settle` ajusta con los tokens reales.

**Límites conocidos.**

- Los demás criterios (`context`, `payoff`...) son los que el modelo le dio al clip como era. Si el inicio se movió o el fin se extendió, no se vuelven a puntuar. Por eso el movimiento está acotado: queda al menos la mitad del clip puntuado y el fin se extiende 3 s como mucho.
- El puntaje nuevo es el que el modelo le dio a la cita. Si la cita estaba en medio de una oración, el clip abre hasta 3 s antes, en el inicio de esa oración.
- Un inicio de oración es lo mismo que en los cortes: la palabra que sigue a una puntuación de cierre o a una pausa de `AI_CLIP_PAUSE_SECONDS`. Si las palabras del transcript vienen sin puntuación, solo cuentan las pausas, y una cita sin una pausa cerca no mueve el inicio (`rejected_boundary`).
- La ventana y la regla de la mitad limitan cuánto se puede mover: una frase a más de 15 s del inicio, o pasada la mitad del clip, no se usa aunque sea mejor. En clips cortos (15 a 30 s) casi no hay lugar para mover el inicio hacia adelante.
- Un candidato no puede crecer sobre un vecino aunque ese vecino después no se elija.
- Si el modelo parafrasea en vez de copiar, la cita no se encuentra y el inicio no se mueve. Falta medir cuántas veces pasa con el modelo real.

### Cantidad garantizada, sin bucles

Si la pasada 1 dio menos candidatos válidos que clips pedidos y el video tiene lugar fuera de lo ya elegido (`room_for_more`), `_top_up` hace **una** llamada más al primario por los que faltan, con los rangos tomados en el prompt («ALREADY TAKEN») y descartando lo que los pise (`sanitize_clips(taken=...)`). Si sigue faltando y hay fallback, **una** llamada al modelo de fallback. Ahí termina, falte lo que falte. Si la pasada 1 ya tuvo que usar el fallback, solo se le pregunta al fallback. Un top-up que falla no hace fallar la selección: queda su intento con el error.

En total son 2 llamadas en el caso normal y 5 como máximo: la pasada 1 es una o dos, el top-up una por cada modelo que todavía no falló (dos solo si la pasada 1 fue una) y la rúbrica una o dos.

### Capacidad, uso y costo

- **Capacidad.** `_reserve_selection(..., two_pass=True)` reserva `_selection_v2_demand`: 3 requests y `2 × tokens del transcript + 3 × (AI_CAPACITY_LLM_PROMPT_TOKENS + AI_CAPACITY_LLM_OUTPUT_TOKENS)`, en el primario y en el fallback con key. `settle` ajusta con `_llm_usage_by_model` sobre todas las llamadas hechas, igual que antes.
- **Uso.** Cada llamada es un `ProviderUsage` en `attempts` (o en `usage_attempts` del error) y una fila `AIUsageRecord` de etapa `selection`. `metadata.selection_usage` es la suma de todas (`total_usage`); el costo queda `None` si el de alguna llamada es desconocido.
- **Soft time limit.** Corta sin más llamadas y el error lleva todo lo gastado hasta ahí.
- **Costo esperado.** Es una estimación con los precios de `pricing.py`, no una medición. Un video de 20 minutos (unos 9.800 tokens de entrada) que pide 8 clips con `gemini/gemini-3.8-flash` (0,75 / 3,75 USD por millón hasta 2026-12-31):

| | Entrada | Salida | USD |
|--|---------|--------|-----|
| Hoy, una llamada | ~9.800 | ~720 | ~0,010 |
| v2, pasada 1 (16 candidatos) | ~10.000 | ~1.450 | ~0,013 |
| v2, pasada 2 (rúbrica de 16) | ~5.200 | ~2.250 | ~0,012 |
| **v2, total** | | | **~0,025** (2,5 veces) |
| Top-up, cuando hace falta | ~10.000 | ~500 | +0,009 por llamada |

  Son cerca de 1,5 centavos de dólar más por video; con los precios de lista de 2027 (el doble), unos 3. Con `long` la pasada 2 lee más texto (unos 0,003 USD más). El razonamiento del modelo (`AI_LLM_REASONING_EFFORT`) se cobra como salida y no está en la tabla. El costo real de cada corrida lo imprime `compare_selection`.

### Comparar antes de prenderlo: `compare_selection`

`python manage.py compare_selection <id_de_proyecto> [...]` ([management/commands/compare_selection.py](../../back/apps/videos/management/commands/compare_selection.py)) corre la selección de antes y la v2 sobre el transcript guardado de proyectos que ya existen, con las keys de la máquina, y las imprime lado a lado: inicio, fin, duración, puntaje, título y primeras palabras de cada clip, más la rúbrica de la v2 y, por lado, los segundos totales, los tokens de render que costarían y el costo de las llamadas.

- No necesita `AI_SELECTION_V2_ENABLED`: corre la v2 a propósito.
- Sin la key del modelo de `AI_DEFAULT_LLM_MODEL` termina con un error antes de empezar: no llama a nadie ni deja filas de uso.
- **No escribe nada en el proyecto y no cobra nada:** ni clips, ni `metadata`, ni etapa, ni billetera.
- Las llamadas son reales. Pasan por los buckets de capacidad si están prendidos y cada una deja una fila `AIUsageRecord` con etapa `selection_eval`, que el export por proyecto no suma al costo del proyecto ([07](07-capacidad-costos-y-operacion.md#operación-comparar-la-selección-v2)).
- Opciones: `--clip-length auto|short|medium|long` (por defecto, la del proyecto), `--max-clips N`, `--stored-as-old` (usa los clips guardados como «antes» y no llama a la selección de antes), `--stacked` (una tabla debajo de la otra) y `--words N`.
- `--hook` corre la v2 con el [gancho de la rúbrica](#gancho-de-la-rúbrica-optativo-apagado-por-defecto) prendido aunque `AI_SELECTION_HOOK_ENABLED` esté apagado (sin la opción, decide el setting). Imprime los conteos de la corrida y, por clip, si el inicio se movió, de dónde a dónde, y el gancho de antes y de ahora con sus motivos.
- Un fallo de un lado se informa con la clase del error y el otro lado sigue.

## Errores, reintentos y casos borde

| Situación | Qué pasa | Dónde |
|-----------|----------|-------|
| Audio sin habla | `AINoSpeechDetectedError`, sin reintento. Los chunks cobrados se registran igual. En un video completo no falla: sigue sin transcript ni subtítulos (ver [02](02-pipeline-de-ingesta.md)) | `GroqTranscriptionProvider.transcribe`, `_local_to_execution_result`, `_stage_transcribe` |
| Falta `GROQ_API_KEY` o el paquete `groq` | `AIAuthenticationError`, sin reintento ni fallback a local | `GroqTranscriptionProvider.__init__` |
| `TRANSCRIPTION_BACKEND` inválido | `ImproperlyConfigured`, sin reintento | `resolve_backend` |
| El archivo fuente no existe | `FileNotFoundError`, sin reintento | `TranscriptionEngine._ensure_exists`, `AudioPreprocessor.process` |
| Falla al persistir después de una llamada cobrada | Las filas de uso se escriben igual y el error sigue | `_persist_then_record_usage` |
| Moderación sin veredicto | Ver la tabla de resultados de moderación | `check_content_safety` |
| Falla guardar el resultado de la moderación fallida | `pipeline.moderation_outcome_not_recorded`; nunca tapa el error de moderación | `_stage_moderate` |
| Reintento después de una selección fallida | No se vuelve a transcribir ni a moderar: `moderated` ya está completa | `_run_ingestion` |
| `AI_LLM_REASONING_EFFORT` inválido | `ImproperlyConfigured` antes de cualquier llamada paga | `reasoning_effort_setting` |
| Modelo que no razona | No se envía `reasoning_effort` (`llm.reasoning_effort_skipped`) | `reasoning_kwargs` |
| Proveedor sin soporte de esquema | Una segunda llamada con `json_object` (`selection.schema_unsupported`) | `_call_llm` |
| Fallback sin key, igual al primario o vacío | No hay segundo intento (`selection.no_fallback`) | `_has_fallback` |
| Ningún clip válido en los dos modelos | `AIEmptySelectionError`, sin reintento; el proyecto falla y se reembolsa | `_parse_response`, `_stage_select_clips` |
| Error 401/403, 4xx o filtro de contenido del LLM | No reintentable. Con fallback, decide el error del último intento | `classify_llm_error` |
| 429, 5xx, timeout o conexión del LLM | Reintentable | `classify_llm_error` |
| `SoftTimeLimitExceeded` durante la llamada | Se re-lanza sin fallback ni reintento; el intento queda con costo `None` | `_attempt`, `select_clips` |
| Duración desconocida | Se usa el final del transcript; si tampoco hay, `ValueError` | `_resolve_duration` |
| Transcript más largo que el tope | Se corta y se loguea `transcript_formatter.truncated` | `build_timestamped_transcript` |
| Clips de un intento anterior | Se reusan, no se duplican | `_stage_select_clips` |

## Datos que escribe

**`VideoProject`**: `transcript_data` (palabras o segmentos con `start`, `end`, `text`), `ai_rationale_log` (`suggestions_count` y `raw_ai_output` con las sugerencias) y las claves de `metadata` `full_text`, `transcription_usage`, `moderation` (`outcome`, `latency_s`, `checked_at`), `selection_usage` y `selection_reasoning_effort`. Si faltaba, también `duration` y `resolution`.

**`VideoClip`**: una fila por sugerencia, en `draft`. Con selección v2, `selection_rubric` (si no, `null`).

**`AIUsageRecord`**: una fila por intento ejecutado, solo de inserción. `attempt` es el `pipeline_attempts` del proyecto al escribirla; `success` es `error_code is None`; `error_code` es la clase del error, nunca su mensaje. Precios y export en [07](07-capacidad-costos-y-operacion.md).

| Etapa | `stage` | `pipeline_version` | Filas en éxito | Filas en fallo |
|-------|---------|--------------------|----------------|----------------|
| Transcripción con Groq | `transcription` | `v2` | 1, con el uso sumado de todos los chunks (`role=primary`) | Lo cobrado que trae el error, o una fila de 0 tokens con la latencia medida |
| Transcripción local | `transcription` | `legacy` | 1, `provider=local`, `model=whisper-base`, costo 0 | Una fila de 0 tokens |
| Moderación | — | — | Ninguna | Ninguna |
| Selección V2 | `selection` | `v2` | Una por intento: el primario fallido (`success=False`) y el que respondió, cada uno con su `role` (`primary` o `fallback`) | Una por intento, con `error_code` |
| Selección legacy | `selection` | `legacy` | 1, con costo `None`: la llamada se pagó pero no informa tokens | 1: costo `None` si respondió y la salida no se pudo usar (JSON inválido o sin clips); en otro caso, una fila de 0 tokens |
| Parser del prompt | `prompt_parse` | — | Ver [04](04-prompt-to-edit.md) | — |

Una fila de 0 tokens tiene costo 0, salvo con `AITimeoutError`, `AIConnectionError` (menos `AIConnectionNotEstablishedError`), `AIUnexpectedProviderError` o `SoftTimeLimitExceeded`: ahí el cobro es incierto (`is_billing_uncertain`) y el costo queda `None`. Una ejecución repetida (re-entrega o pérdida del proyecto) deja dos filas con el mismo `attempt`: son dos cobros reales.

**Logs** (sin texto del usuario): `transcription.started`, `transcription.completed`, `transcription.chunk_without_speech`, `transcription.chunk_retry`, `transcription.usage_not_attached`, `transcription.local_model_loading`; `moderation.passed`, `moderation.blocked` (con las categorías), `moderation.failed`, `moderation.rate_limit_wait`, `moderation.pass_not_remembered`, `pipeline.moderation_overridden`, `pipeline.moderation_outcome_not_recorded`; `selection.started`, `selection.completed`, `selection.primary_failed`, `selection.fallback_failed`, `selection.no_fallback`, `selection.schema_unsupported`, `selection.ungrounded_transcript`, `selection.duration_inferred_from_transcript`, `selection.clips_sanitized`, `selection.clips_refined`, `selection_v2.completed`, `selection_v2.topped_up`, `selection_v2.top_up_failed`, `selection_v2.rubric_failed`, `selection.legacy_call`, `selection.legacy_failed`, `llm.reasoning_effort_skipped` y `transcript_formatter.truncated`.

## Configuración

| Setting | Default | Efecto |
|---------|---------|--------|
| `AI_CORE_V2_ENABLED`, `AI_CORE_V2_ALLOWLIST` | `False`, `[]` | Camino V2 o legacy por proyecto ([02](02-pipeline-de-ingesta.md)) |
| `TRANSCRIPTION_BACKEND` | `groq` | Backend con V2: `groq` o `local` |
| `AI_DEFAULT_TRANSCRIPTION_MODEL` | `whisper-large-v3-turbo` | Modelo de Groq |
| `AI_TRANSCRIPTION_TIMEOUT_SECONDS` | 120.0 | Timeout de cada request a Groq (un chunk): subida y espera de la respuesta. Conectar tiene su propio timeout de 5 s. Sin reintentos del SDK; el provider reintenta el chunk ante 429, 5xx o conexión |
| `GROQ_API_KEY` | — | Key de Groq; sin ella la transcripción V2 falla sin reintento |
| `OPENAI_API_KEY` | — | Key de la Moderation API (y del LLM si un modelo es de OpenAI) |
| `MODERATION_MODEL` | `omni-moderation-latest` | Modelo fijado de moderación |
| `MODERATION_BLOCK_CHARS` | 10000 | Tamaño de cada bloque moderado |
| `MODERATION_NON_BLOCKING_CATEGORIES` | `harassment`, `violence`, `self-harm`, `illicit` | Categorías que se miden pero no bloquean |
| `MODERATION_TIMEOUT_SECONDS` | 10.0 | Timeout de cada llamada de moderación |
| `MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS` | 120.0 | Espera total por chequeo ante 429 del proveedor (y por `MODERATION_MAX_RPM`). `0` = no esperar |
| `MODERATION_MAX_RPM` | vacío | Tope de pedidos de moderación por minuto entre los workers. Vacío o `0` = sin tope. Con una key del plan gratis de OpenAI, `3` |
| `MODERATION_PASSED_BLOCK_TTL_SECONDS` | 3600 | Cuánto se recuerda un bloque que pasó (hash, sin texto). `0` = no recordar |
| `AI_DEFAULT_LLM_MODEL` | `gemini/gemini-3.8-flash` | Modelo primario de selección (y del selector legacy) |
| `AI_FALLBACK_LLM_MODEL` | `gemini/gemini-3.5-flash-lite` | Fallback; se usa solo si es otro modelo y su proveedor tiene key |
| `GEMINI_API_KEY`, `XAI_API_KEY` | — | Keys por prefijo de modelo |
| `AI_LLM_TIMEOUT_SECONDS` | 60.0 | Timeout por llamada al LLM (el fallback, y el primario si no hay fallback) |
| `AI_LLM_PRIMARY_TIMEOUT_SECONDS` | 20.0 | Timeout del intento del modelo primario cuando hay fallback. Nunca supera el anterior; 0 lo apaga. Una llamada cortada puede haberse cobrado: subilo si el primario se corta en videos muy largos |
| `AI_LLM_GEMINI_3_DEFAULT_TEMPERATURE` | `False` | `True`: no se manda temperatura a los modelos Gemini 3 (el aviso de LiteLLM). `False`: las temperaturas de siempre |
| `AI_TRANSCRIPTION_LANGUAGE` | vacío | Idioma (ISO-639-1) de todas las transcripciones. Vacío: Whisper lo detecta por video. Con `es` se comporta como antes del ensayo 8 |
| `AI_LLM_REASONING_EFFORT` | vacío | `minimal`, `low`, `medium` o `high`; vacío deja el default del proveedor |
| `AI_LLM_MAX_TRANSCRIPT_CHARS` | 400000 | Tope del transcript en el prompt V2 |
| `AI_CLIP_MIN_SECONDS`, `AI_CLIP_MAX_SECONDS` | 15.0, 60.0 | Duración objetivo (prompt y modo anclado) |
| `AI_CLIP_SNAP_TOLERANCE_SECONDS` | 1.0 | Distancia máxima para mover un borde a una palabra |
| `AI_CLIP_PAUSE_SECONDS` | 0.5 | Silencio que cuenta como borde natural |
| `AI_SELECTION_V2_ENABLED` | `False` | [Selección v2](#selección-v2-optativa-apagada-por-defecto): dos pasadas con rúbrica, cortes refinados, `clip_length` y cantidad garantizada. Apagado, todo queda como antes |
| `AI_CLIP_SENTENCE_SNAP_SECONDS` | 3.0 | Solo con selección v2: cuánto puede moverse un borde para caer en un borde de oración |
| `AI_SELECTION_HOOK_ENABLED` | `False` | [Gancho de la rúbrica](#gancho-de-la-rúbrica-optativo-apagado-por-defecto), solo con selección v2: mueve el inicio del clip a la frase que mejor engancha. Apagado, la v2 queda como antes |
| `AI_SELECTION_HOOK_BEFORE_SECONDS`, `AI_SELECTION_HOOK_INSIDE_SECONDS` | 15.0, 15.0 | Solo con el gancho: hasta cuántos segundos antes del inicio del clip y hasta cuántos adentro se busca la frase. Máximo 30 cada uno |

## Referencias

- [ADR-001: Selección de proveedor LLM](../adrs/001-llm-provider-selection.md): LiteLLM, cadena de fallback y aislamiento con `AI_Security_Shield`.
- [ADR-008: Transcripción remota con Groq Whisper](../adrs/008-groq-whisper-migration.md): Groq como backend y sin fallback a Whisper local.
- [ADR-011: Moderación de contenido](../adrs/011-content-moderation.md): D-M1 (bloques), D-M2 (etapa en la ingesta), D-M4 (fail-closed), D-M5 (categorías, reembolso y override), D-M6 (modelo fijado), D-M7 (métricas sin texto).
- [ADR-012: Perfiles de modelos y capacidad](../adrs/012-model-profiles-and-capacity.md): tope de razonamiento.
- [Runbook del piloto](../runbooks/ai-core-pilot-runbook.md): §6.2 (códigos deterministas) y §11.3 (medición del nivel de razonamiento).
- PR [#52](https://github.com/RomeKai/videoeditUTN/pull/52) (moderación fail-closed) y [#56](https://github.com/RomeKai/videoeditUTN/pull/56) (privacidad de logs).
- Issues: [#64](https://github.com/RomeKai/videoeditUTN/issues/64) (moderación por bloques), [#65](https://github.com/RomeKai/videoeditUTN/issues/65) (etapa de moderación y override), [#66](https://github.com/RomeKai/videoeditUTN/issues/66) (AICORE-14, razonamiento), [#68](https://github.com/RomeKai/videoeditUTN/issues/68) (AICORE-16, bordes por palabra), [#71](https://github.com/RomeKai/videoeditUTN/issues/71) (PTE-02, criterio de selección).
