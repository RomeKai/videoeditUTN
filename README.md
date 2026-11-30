# OneCreator

[![CI](https://github.com/RomeKai/videoeditUTN/actions/workflows/ci.yml/badge.svg?branch=dev)](https://github.com/RomeKai/videoeditUTN/actions/workflows/ci.yml)

**OneCreator convierte un video largo en clips verticales listos para publicar.** Subís un archivo o pegás un link, la IA transcribe y elige los mejores momentos, vos revisás y ajustás cada clip, y el render los deja en vertical con subtítulos y siguiendo las caras. Desde la misma web los publicás o los programás en TikTok, Instagram Reels y YouTube Shorts.

Qué tiene hoy la app:

- **Workspaces y roles.** Dueño, admin, editor y lector, con invitaciones por email.
- **Billetera de tokens y planes.** Cada proyecto reserva tokens y devuelve lo que no usa. Los pagos son simulados: todavía no hay pasarela.
- **Brand kits.** La fuente, los colores y el logo de cada marca. El render los aplica a los clips: los subtítulos salen con la fuente y los colores del kit (texto y contorno) y el logo va en una esquina. Los archivos se validan al subirlos. La intro y el outro todavía no se aplican.
- **Revisión de clips.** Aprobar, descartar y recortar sobre la transcripción antes de renderizar.
- **Detener un render** en curso.
- **Cambiar el formato y el estilo** al volver a renderizar: proporción, layout, caras y subtítulos.
- **Ver un clip en grande** sin pedir otro render.
- **Publicar y programar**, con el texto sugerido por IA y un calendario de publicaciones.
- **Notificaciones** en la campana y por email.

## Arquitectura

```mermaid
flowchart LR
    NAV["Navegador"] --> WEB["Web: Next.js"]
    WEB -->|"HTTP con JWT"| API["API: Django + DRF"]
    API --> PG[("PostgreSQL")]
    API -->|"encola tareas"| VK[("Valkey")]
    VK --> WK["Worker de Celery: colas celery y render"]
    BEAT["Beat de Celery"] --> VK
    WK --> PG
    WK --> GQ["Groq: transcripción"]
    WK --> OA["OpenAI: moderación"]
    WK --> GM["Gemini vía LiteLLM: selección y textos"]
    WK --> AY["Ayrshare: publicación"]
    WK --> R2["Cloudflare R2 o disco local"]
```

- La API responde rápido y deja el trabajo pesado (IA y render) en tareas de Celery. API, worker y beat son el mismo código de Django.
- El worker escucha dos colas, `celery` y `render`: sin `-Q celery,render` los renders no corren. El beat despacha las publicaciones programadas y las limpiezas periódicas; va uno solo.
- Valkey (compatible con Redis) es el broker de Celery, y también guarda los locks y la cache.
- El render (MoviePy y FFmpeg) y la detección de caras (MediaPipe) corren en el worker, sin proveedor externo. La composición de cada cuadro está acelerada (`RENDER_FAST_COMPOSITE`).
- La transcripción va a Groq con `AI_CORE_V2_ENABLED=True`. Con `False`, como viene en `back/.env.example`, la hace Whisper local en CPU, mucho más lento.
- Cloudflare R2 es opcional: con `USE_R2=False` los archivos quedan en `back/media`.
- El proveedor de publicación es Ayrshare por defecto; `SOCIAL_PROVIDER=upload_post` usa Upload-Post.

El detalle de cada flujo está en [`documents/ia/`](documents/ia/README.md).

## Stack

| Capa | Tecnología |
|---|---|
| Backend | Python 3.11, Django 5.2, Django REST Framework 3.18, SimpleJWT, drf-spectacular |
| Tareas | Celery 5.6 sobre Valkey 8 |
| Base de datos | PostgreSQL 15 |
| IA | LiteLLM 1.108 (Gemini), Groq Whisper (`whisper-large-v3-turbo`), OpenAI Moderation (`omni-moderation-latest`) |
| Video | FFmpeg, MoviePy 2.2, MediaPipe, OpenCV |
| Web | Node 22, Next.js 15.5 (App Router), React 19, TypeScript 5.9, TanStack Query 5, zod 3, MSW 2 |
| Tests | pytest 9 con pytest-xdist; Vitest 3 y Playwright 1.65 |
| Infraestructura | Docker Compose; nginx 1.27 en la demo y Caddy 2.11 en la demo en la nube |

Las versiones de Python salen de [`back/requirements/constraints-ci.txt`](back/requirements/constraints-ci.txt), que usan el CI y la imagen de Docker. Las de la web, de [`front/package-lock.json`](front/package-lock.json).

## Cómo correrlo

Hace falta Docker con **Compose 2.24 o más nuevo** (`docker compose version`), 8 GB de RAM libres y unos 10 GB de disco: la imagen del backend trae PyTorch.

### La demo completa (recomendado)

Backend real, la web en modo híbrido y un proxy, todo en **http://localhost:8080**.

```bash
git clone https://github.com/RomeKai/videoeditUTN.git
cd videoeditUTN
cp back/.env.example back/.env        # completá las keys y cambiá SECRET_KEY
alias demo='docker compose -f docker-compose.yml -f docker-compose.demo.yml'

demo up -d --build                    # la primera vez tarda
demo ps                               # web tiene que quedar "healthy"
demo exec web python manage.py seed_demo --with-projects
```

- Las migraciones corren solas cada vez que arranca `web`.
- `seed_demo` crea la cuenta de la demo con dos proyectos de ejemplo, e imprime el usuario y la contraseña.
- Abrí siempre `http://localhost:8080`, en Chrome: los mocks de la web son un service worker y solo arrancan en `localhost` o con HTTPS.
- Redes y Publicar son simulados en la demo local: nada sale a ninguna red.
- `demo down` apaga y conserva los datos; `demo down -v` borra la base.

Qué es real y qué es mock, el recorrido y qué hacer si algo falla: [`documents/runbooks/demo.md`](documents/runbooks/demo.md).

### Variables de entorno

Todo va en `back/.env`, que nunca se sube al repo. Para empezar alcanza con estas:

| Variable | Para qué |
|---|---|
| `SECRET_KEY` | Cambiala: la del ejemplo es pública |
| `OPENAI_API_KEY` | Moderación del texto. Sin ella, todo proyecto nuevo termina en error |
| `GEMINI_API_KEY` | Elegir los clips, «Crear con IA» y el texto de las publicaciones |
| `GROQ_API_KEY` y `AI_CORE_V2_ENABLED=True` | Transcripción con Groq, en segundos |
| `AYRSHARE_API_KEY` | Solo para conectar redes y publicar de verdad |

**Sin ninguna key** igual se puede recorrer todo menos el análisis en vivo: los proyectos de ejemplo y el render no llaman a ningún proveedor. El archivo completo, con cada variable comentada, es [`back/.env.example`](back/.env.example); qué hace cada una está en [`documents/ia/07`](documents/ia/07-capacidad-costos-y-operacion.md#configuración).

### Solo el backend

```bash
cp back/.env.example back/.env
docker compose up -d --build
docker compose exec web python manage.py migrate
docker compose exec web python manage.py seed_demo --with-projects   # opcional
```

Levanta `db`, `redis`, `web`, `worker` y `beat`. La API queda en `http://localhost:8001`: Swagger en `/api/docs/`, ReDoc en `/api/redoc/` y el admin en `/admin/` (con un usuario de `docker compose exec web python manage.py createsuperuser`). Sin Docker: [`back/README.md`](back/README.md).

### Solo la web, con datos de prueba

```bash
cd front
npm ci
npm run dev                           # http://localhost:3000
```

Arranca en modo `mock`: la API entera se simula en el navegador y no hace falta levantar nada más. Los modos `real` e `hybrid` están en [`front/README.md`](front/README.md).

### La demo en la nube

La misma demo en una máquina de AWS, con HTTPS y contraseña, para que entren otras personas. En una máquina Ubuntu con Docker, un comando la instala:

```bash
bash docker/cloud/instalar.sh <dominio> <email>
```

Opciones: `--sin-redes`, `--sin-ejemplos` o `--con-ejemplos`, `--tiktok-publico` o `--tiktok-privado`, y `--workers=N` o `--workers=auto`. Con una `AYRSHARE_API_KEY`, Redes y Publicar pasan a ser reales y **publican de verdad**. El paso a paso está en [`documents/runbooks/demo-en-la-nube.md`](documents/runbooks/demo-en-la-nube.md).

Ninguna de las dos demos es producción: corren con `runserver`, `DEBUG=True` y una cuenta de contraseña conocida. El compose de producción es [`docker-compose.prod.yml`](docker-compose.prod.yml).

## Tests y CI

**Backend.** Los tests corren fuera de Docker (la imagen no trae pytest), contra un PostgreSQL de verdad y con `backend.settings.ci`, que fija `pytest.ini`. Las keys son de mentira: ningún test llama a un proveedor.

```bash
cd back
pip install -r requirements/dev.txt -r requirements/ia.txt
export DATABASE_URL=postgres://postgres:<contraseña>@127.0.0.1:5432/onecreator_ci \
       SECRET_KEY=ci-only-not-a-secret USE_R2=False AWS_EC2_METADATA_DISABLED=true \
       OPENAI_API_KEY=test-key-not-valid GEMINI_API_KEY=test-key-not-valid AYRSHARE_API_KEY=test-key-not-valid

python -m pytest -q -n 2                              # todo, en dos procesos
python -m pytest apps/videos/tests/test_media_urls.py # un archivo
python manage.py check
python manage.py makemigrations --check --dry-run
```

**Web.**

```bash
cd front
npm run lint          # ESLint, sin warnings
npm run typecheck     # tsc --noEmit
npm test              # Vitest
npm run build
npm run test:e2e      # Playwright; la primera vez: npx playwright install chromium
```

**CI** ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)). Corre en cada PR a `dev` o a `main`:

| Job | Qué corre |
|---|---|
| `Quality` | `manage.py check`, `check --deploy` con los settings de producción, migraciones sin escribir y pytest con cobertura, contra PostgreSQL 15 y Valkey 8 y con la red externa bloqueada |
| `Docker build` | Construye las imágenes `web` y `worker` |
| `Frontend` | `lint`, `typecheck`, Vitest, `build` y Playwright |
| `Required CI` | Falla si alguno de los tres no pasó |

## Documentación

| Documento | Qué responde |
|---|---|
| [`documents/README.md`](documents/README.md) | El índice: qué hay y dónde está cada tema |
| [`documents/ia/`](documents/ia/README.md) | Cómo funciona el backend, flujo por flujo: crear un proyecto, ingesta, transcripción y selección, Prompt-to-Edit, publicación, render, y capacidad y costos |
| [`documents/producto/mapa-de-pantallas.md`](documents/producto/mapa-de-pantallas.md) | Qué es cada pantalla, los roles, los planes y los mensajes de error |
| [`documents/runbooks/`](documents/runbooks/) | Pasos para operar: [la demo](documents/runbooks/demo.md), [la demo en la nube](documents/runbooks/demo-en-la-nube.md), [las redes](documents/runbooks/redes-sociales-prueba.md) y el [piloto de IA](documents/runbooks/ai-core-pilot-runbook.md) |
| [`documents/adrs/`](documents/adrs/README.md) | Las decisiones de arquitectura y su porqué |
| [`front/src/api/CONTRACT.md`](front/src/api/CONTRACT.md) | El contrato de la API, endpoint por endpoint (generado) |
| [`documents/cloud/arquitectura-cloud.md`](documents/cloud/arquitectura-cloud.md) | La arquitectura en la nube |
| [`documents/integracion/guia-conexion.md`](documents/integracion/guia-conexion.md) | Cómo se conecta la web con el backend |
| [`back/README.md`](back/README.md) y [`front/README.md`](front/README.md) | Correr cada parte, sus tests y sus comandos |

## Estructura del repo

```
videoeditUTN/
├── back/                     Backend: Django, DRF y Celery
│   ├── apps/                 core, users, videos, payments, notifications, integrations
│   ├── backend/              Settings (base, dev, ci, prod), urls y Celery
│   └── requirements/         base, dev, ia y las versiones fijas del CI
├── front/                    Web: Next.js
│   ├── src/                  Pantallas, componentes y el contrato de la API con sus mocks
│   └── e2e/                  Tests de Playwright
├── documents/                Documentación: ia, producto, runbooks, adrs, integracion
├── docker/                   demo/ (nginx) y cloud/ (Caddy y el instalador)
├── docker-compose.yml        Backend en desarrollo: db, redis, web, worker y beat
├── docker-compose.demo.yml   Suma la web y el proxy: la demo local
├── docker-compose.cloud.yml  Suma Caddy con HTTPS y contraseña: la demo en la nube
├── docker-compose.prod.yml   Producción en un VPS
└── .github/workflows/        El CI
```

## Cómo contribuir

- Cada cambio va en su rama, que sale de `dev` y vuelve a `dev` por Pull Request. Nadie trabaja directo sobre `dev` ni `main`.
- Un PR se une con una revisión aprobada y el CI en verde.
- Los commits siguen [Conventional Commits](https://www.conventionalcommits.org/), en castellano: `fix(render): el primer render de un video completo no se detiene`, `docs(ia): …`, `feat(front): …`.
- Nunca subas `back/.env`, keys ni secretos.

La guía completa y el Acuerdo de Contribución (CLA) están en [`CONTRIBUTING.md`](CONTRIBUTING.md): leelo antes de mandar código.

## Licencia

**All Rights Reserved.** Este software es propiedad exclusiva de Romeo Lorenzo Monfroglio. No se permite la copia, modificación, distribución ni uso comercial sin autorización expresa por escrito. Los términos completos están en [`LICENSE`](LICENSE).

> **Contexto académico.** Este repositorio se creó como trabajo práctico para la **Universidad Tecnológica Nacional (UTN)**. La arquitectura base, el modelo de negocio y el núcleo del motor de video son propiedad intelectual de **Romeo Lorenzo Monfroglio**. Las contribuciones del equipo durante este ciclo académico se rigen por [`CONTRIBUTING.md`](CONTRIBUTING.md).

<div align="center">
  <sub>Desarrollado por <strong>Romeo Lorenzo Monfroglio</strong> — UTN 2026</sub>
</div>
