# OneCreator · backend

API de OneCreator: Django 5 con Django REST Framework, Celery para el trabajo pesado (IA y render), PostgreSQL y Valkey (compatible con Redis).

- **Cómo funciona cada flujo:** [`documents/ia/`](../documents/ia/README.md).
- **Todas las variables de entorno:** [`.env.example`](.env.example), y qué hace cada una en [`documents/ia/07`](../documents/ia/07-capacidad-costos-y-operacion.md#configuración).
- **El contrato con la web:** [`front/src/api/CONTRACT.md`](../front/src/api/CONTRACT.md).
- **La demo de punta a punta:** [`documents/runbooks/demo.md`](../documents/runbooks/demo.md) en tu máquina, y [`demo-en-la-nube.md`](../documents/runbooks/demo-en-la-nube.md) en una de AWS.
- **Cómo se trabaja en el repo y qué corre el CI:** [`CONTRIBUTING.md`](../CONTRIBUTING.md).
- **El índice de toda la documentación:** [`documents/README.md`](../documents/README.md).

## Cómo correrlo

### Con Docker (lo normal)

Desde la raíz del repo:

```bash
cp back/.env.example back/.env        # completá las keys y cambiá SECRET_KEY
docker compose up -d --build
docker compose exec web python manage.py migrate
```

Levanta cinco servicios, con `backend.settings.dev`:

| Servicio | Qué es |
|---|---|
| `db` | PostgreSQL 15. Sin puerto publicado |
| `redis` | Valkey 8: el broker de Celery, los locks y la cache. Sin puerto publicado |
| `web` | La API, con `runserver`, en `http://localhost:8001` |
| `worker` | Celery, en las colas `celery` y `render` |
| `beat` | Celery Beat: las tareas periódicas. Uno solo |

`docker-compose.yml` no corre las migraciones: por eso el `migrate` de arriba. `docker-compose.demo.yml` sí las corre cada vez que arranca `web`.

- La API documentada: `http://localhost:8001/api/docs/` (Swagger) y `/api/redoc/`.
- El admin: `http://localhost:8001/admin/`, con un usuario de `docker compose exec web python manage.py createsuperuser`.
- Una cuenta con datos de ejemplo: `docker compose exec web python manage.py seed_demo --with-projects`. Imprime el usuario y la contraseña. Solo corre con `DEBUG=True`.

Para la demo completa (con la web y un proxy en `http://localhost:8080`) se suma `docker-compose.demo.yml`: ver el [runbook](../documents/runbooks/demo.md).

### Sin Docker

Hace falta Python 3.11, FFmpeg, PostgreSQL y un Redis o Valkey.

```bash
cd back
python -m venv venv && source venv/bin/activate
pip install -r requirements/dev.txt -r requirements/ia.txt
cp .env.example .env                  # DATABASE_URL con localhost, y REDIS_URL y CACHE_REDIS_URL a tu Redis

export DJANGO_SETTINGS_MODULE=backend.settings.dev
python manage.py migrate
python manage.py runserver 8000
celery -A backend worker -l info -Q celery,render -c 2     # en otra terminal
celery -A backend beat -l info --schedule=/tmp/celerybeat-schedule   # en otra; uno solo
```

- El worker escucha dos colas: `celery` y `render` ([abajo](#celery-colas-y-tareas-periódicas)). Sin `-Q celery,render`, los renders no corren.
- `CACHE_REDIS_URL` va a otra base de Redis que `REDIS_URL` (por ejemplo `/1` y `/0`): limpiar la cache vacía la base entera.
- En Windows, el worker necesita `-P solo`.
- `requirements/ia.txt` trae PyTorch y pesa varios GB. El CI instala primero la versión de CPU (ver `.github/workflows/`).

## Settings

| Módulo | Para qué |
|---|---|
| `backend.settings.dev` | Desarrollo y la demo. `DEBUG=True`, CORS abierto, los emails salen por consola y los pagos usan el proveedor simulado |
| `backend.settings.ci` | Los tests. No lee `back/.env` |
| `backend.settings.prod` | Producción. No arranca sin un `SECRET_KEY` propio (50 caracteres o más; ni el default de `base.py` ni el de `.env.example`; mejor sin `$`, que compose interpola si el valor no va entre comillas simples, y nunca empezando con `$`; cambiarlo cierra todas las sesiones), sin `NUM_PROXIES`, `FRONTEND_URL`, `DEFAULT_FROM_EMAIL` y, con SMTP, `EMAIL_HOST`. Tampoco con `PAYMENTS_PROVIDER=simulated` sin `PAYMENTS_ALLOW_SIMULATED=True`, ni con un `AYRSHARE_BASE_URL`, un `UPLOAD_POST_BASE_URL` o un `MEDIA_PUBLIC_BASE_URL` que no sea `https` |

Lo que más se toca:

| Variable | Qué hace |
|---|---|
| `OPENAI_API_KEY` | Moderación del texto. Falla cerrado: sin la key, un proyecto nuevo termina en error |
| `GEMINI_API_KEY` | Elegir los clips, Prompt-to-Edit y el texto de las publicaciones |
| `GROQ_API_KEY` y `AI_CORE_V2_ENABLED` | Con `True`, transcribe Groq. Con `False` (como viene), Whisper local |
| `USE_R2` | `False`: los archivos van a `back/media`. `True`: a Cloudflare R2 |
| `MAINTENANCE_MODE` | `True`: la API responde 503 y la web muestra la página de mantenimiento |
| `AYRSHARE_API_KEY` | Conectar redes y publicar. Sin ella, conectar responde 502 y nada se publica |
| `PAYMENTS_PROVIDER` | Vacío: no se puede pagar (501). `simulated`: el checkout de prueba de la web, que no cobra |
| `MODERATION_MAX_RPM` | Tope de pedidos de moderación por minuto entre todos los workers. Vacío o `0` (como viene): sin tope. Con una key del plan gratis de OpenAI, `3` |
| `RENDER_FFMPEG_PRESET` y `RENDER_FFMPEG_CRF` | El encode final del render. Vacíos (como vienen): x264 `medium` y CRF 23. La demo en la nube usa `veryfast` y `20` |
| `RENDER_FAST_COMPOSITE` | `True` (como viene): los subtítulos, la marca de agua y los paneles se componen solo donde cambian el cuadro. `False` vuelve al camino de MoviePy, más lento |
| `SOCIAL_TIKTOK_PRIVACY_LEVELS` | Las privacidades de TikTok que se pueden publicar, por coma. Vacío: todas. Un valor mal escrito no deja arrancar |

Un valor mal escrito en una variable numérica, en un JSON (`AI_CAPACITY_LIMITS`, `AI_SEO_CAPTION_MAX_CHARS`) o en un límite (`THROTTLE_*`, `LOGIN_FAILURES_*`) corta el arranque: `manage.py check` muestra el error, casi siempre con el nombre de la variable.

## Celery: colas y tareas periódicas

| Cola | Qué corre | De dónde sale |
|---|---|---|
| `render` | El render de cada clip (`render_clip_task`) y el del paper edit de antes (`render_video_segments`) | `CELERY_TASK_ROUTES` |
| `celery` | Todo lo demás: la ingesta (transcripción, moderación, selección), las publicaciones, los emails y las tareas de beat | La cola por defecto |

Cada proceso del worker toma una tarea a la vez (`CELERY_WORKER_PREFETCH_MULTIPLIER=1`) y se recicla cada 50 tareas (`CELERY_WORKER_MAX_TASKS_PER_CHILD`). Una tarea que quedó sin confirmar porque murió su worker vuelve a la cola a las 4 horas (`CELERY_VISIBILITY_TIMEOUT`).

Lo que corre `beat` (`CELERY_BEAT_SCHEDULE`, fijo en el código):

| Cada | Tarea | Qué hace |
|---|---|---|
| 5 min | `dispatch_scheduled_posts_batch` | Encola las publicaciones programadas que vencen en la próxima hora |
| 5 min | `fill_post_links` | Pide el link de lo que se publicó sin link |
| 15 min | `cleanup_expired_previews` | Borra las vistas previas vencidas |
| 15 min | `recover_stuck_renders` | Re-encola, cobra, cierra o falla los renders y las ingestas trabados. Una ingesta cuenta como trabada a los 30 min sin novedades; un render, a las 3 h 20 min (`RENDER_STUCK_AFTER_SECONDS`) |
| 15 min | `apply_due_plan_changes` | Aplica los cambios de plan cuyo período terminó |
| Todos los días, 04:30 UTC | `flush_expired_tokens` | Borra los tokens de sesión vencidos |
| Todos los días, 05:10 UTC | `clean_social_profiles` | Borra en el proveedor los perfiles de workspaces borrados o sin ninguna red |

El detalle de cada una está en [`documents/ia/07`](../documents/ia/07-capacidad-costos-y-operacion.md#operación-renders-trabados).

## Tests

Corren contra un PostgreSQL de verdad, con `backend.settings.ci` (lo fija `pytest.ini`). Las keys son de mentira: ningún test llama a un proveedor.

```bash
cd back
export DATABASE_URL=postgres://postgres:<contraseña>@127.0.0.1:5432/onecreator_ci \
       SECRET_KEY=ci-only-not-a-secret USE_R2=False AWS_EC2_METADATA_DISABLED=true \
       OPENAI_API_KEY=test-key-not-valid GEMINI_API_KEY=test-key-not-valid AYRSHARE_API_KEY=test-key-not-valid
# Opcional: los tests de los buckets de capacidad piden un Valkey o Redis de verdad; sin esto se saltean.
export CAPACITY_TEST_REDIS_URL=redis://127.0.0.1:6379/15

python -m pytest -q                                   # todo
python -m pytest apps/videos/tests/test_media_urls.py # un archivo
python manage.py check
python manage.py makemigrations --check --dry-run     # ninguna migración sin escribir
```

El job `Quality` del CI corre lo mismo, más `check --deploy` con los settings de producción: los comandos exactos están en [`CONTRIBUTING.md`](../CONTRIBUTING.md#los-checks-del-ci-en-tu-máquina). La imagen de Docker no trae pytest (instala `base.txt` e `ia.txt`, no `dev.txt`): los tests se corren fuera del contenedor.

## Comandos de `manage.py`

Todos aceptan `--help`. Con Docker: `docker compose exec web python manage.py <comando>`. Los que cambian datos solo informan si no llevan `--apply`.

| Comando | Qué hace |
|---|---|
| `seed_demo` | Crea o repone la cuenta de la demo. Con `--with-projects`, dos proyectos de ejemplo; `--reset-projects` los borra y los crea de nuevo; `--clear-examples` los borra, con las notificaciones de ejemplo, y no crea ninguno. Solo con `DEBUG=True`, salvo `--force` |
| `social_smoke` | Prueba el proveedor de publicación de un workspace con una key real: el perfil, el link para conectar una red y las cuentas ([runbook](../documents/runbooks/redes-sociales-prueba.md)) |
| `recover_stuck_renders` | Informa los renders y las ingestas trabados y, con `--apply`, los re-encola, cobra, cierra o falla. Es lo mismo que `beat` corre cada 15 min |
| `settle_stale_reservations` | Informa las reservas de tokens que quedaron sin cerrar y, con `--apply`, las liquida |
| `assign_default_plan` | Lista los workspaces sin plan y, con `--apply`, les pone el de `DEFAULT_PLAN_NAME` |
| `check_email_domains` | Lista las cuentas con el dominio del email sin normalizar |
| `pipeline_metrics` | Duración por etapa, estados y fallas del pipeline |
| `export_ai_pilot_metrics`, `evaluate_ai_transcription` | Métricas del piloto de AI Core V2 ([runbook](../documents/runbooks/ai-core-pilot-runbook.md)) |
| `render_layout_samples` | Renderiza unos segundos con cada layout, para mirarlos |
| `export_role_matrix` | Escribe la tabla de roles en `front/src/lib/role-matrix.json` (`--check` solo compara) |

## Carpetas

```
back/
├── apps/
│   ├── core/            Permisos y roles, workspace activo, mantenimiento, cache, logs
│   ├── users/           Cuentas, sesión, workspaces, miembros e invitaciones
│   ├── videos/          Proyectos, clips, brand kits, el pipeline de IA, el render y las publicaciones
│   ├── payments/        Planes, billetera, precios y compras
│   ├── notifications/   La campana y sus emails
│   └── integrations/    Proveedores de redes sociales (Ayrshare y Upload-Post)
├── backend/             Settings (base, dev, ci, prod), urls y Celery
├── assets/              Fuentes de los subtítulos y la marca de agua
├── requirements/        base, dev, ia y las versiones fijas del CI
├── scripts/             Utilidades sueltas, fuera de la app
├── tests/unit/          Scripts visuales y manuales: no son parte de la suite (pytest solo corre `apps/`)
└── docker/              `entrypoint.sh`, `nginx.conf` y `supervisor.conf`: ni el `Dockerfile` ni los compose los usan hoy
```
