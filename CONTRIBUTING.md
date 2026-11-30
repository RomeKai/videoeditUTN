# ⚖️ Guía de Contribución — OneCreator

> **Lectura obligatoria antes de contribuir.**
> Al enviar código a este repositorio, aceptás los términos del **Acuerdo de Contribución (CLA)** que se detalla al final de este documento. Si no estás de acuerdo, no abras Pull Requests.

- [Contexto académico](#contexto-académico)
- [Primeros pasos](#primeros-pasos)
- [Ramas](#ramas)
- [Commits](#commits)
- [Pull requests](#pull-requests)
- [Los checks del CI, en tu máquina](#los-checks-del-ci-en-tu-máquina)
- [Convenciones de código](#convenciones-de-código)
- [Extender el pipeline del CI](#extender-el-pipeline-del-ci)
- [Acuerdo de Contribución (CLA)](#-acuerdo-de-contribución-cla)

## Contexto académico

Este repositorio es un entorno de desarrollo creado como trabajo práctico para la **Universidad Tecnológica Nacional (UTN)**. La participación como contribuyente es voluntaria y se enmarca exclusivamente dentro de los objetivos de la cátedra correspondiente.

La arquitectura base, el modelo de negocio y la propiedad intelectual del proyecto son de **Romeo Lorenzo Monfroglio** (ver [LICENSE](./LICENSE)).

## Primeros pasos

```bash
git clone https://github.com/RomeKai/videoeditUTN.git
cd videoeditUTN
git checkout dev
```

Cómo levantar cada parte está en un solo lugar, para no repetirlo acá:

| Qué | Dónde |
|---|---|
| El backend (Docker o sin Docker), sus settings, sus tests y los comandos de `manage.py` | [`back/README.md`](back/README.md) |
| La web, sus modos (mocks, real, híbrido) y sus tests | [`front/README.md`](front/README.md) |
| Todo junto en `http://localhost:8080`, con una cuenta sembrada | [`documents/runbooks/demo.md`](documents/runbooks/demo.md) |
| Las variables de entorno | [`back/.env.example`](back/.env.example) |
| El índice de la documentación | [`documents/README.md`](documents/README.md) |

Lo mínimo para tener la API andando:

```bash
cp back/.env.example back/.env        # completá las keys y cambiá SECRET_KEY
docker compose up -d --build
docker compose ps                     # db, redis, web, worker y beat, todos "Up"
docker compose exec web python manage.py migrate
```

> **Nunca subas `back/.env` ni el `.env` de la raíz.** Tienen secretos. Los dos están en `.gitignore`.

## Ramas

- `dev` es la rama de integración: **todo PR va contra `dev`**.
- Nadie trabaja directo sobre `dev` ni sobre `main`.
- Cada cambio va en una rama propia, que sale de `dev` al día:

```bash
git checkout dev && git pull origin dev
git checkout -b fix/moderacion-limite-openai
```

El nombre es `<tipo>/<descripción-corta>`, en minúsculas y con guiones, sin el nombre de la persona. El tipo es el mismo del commit principal:

| Tipo | Para qué | Ejemplos del historial |
|---|---|---|
| `feat/` | Algo nuevo | `feat/detener-render`, `feat/instalador-tiktok-publico` |
| `fix/` | Un arreglo | `fix/moderacion-limite-openai`, `fix/tiles-menus-recortados` |
| `docs/` | Solo documentación | `docs/readme-al-dia`, `docs/mapa-pantallas` |
| `perf/` | Lo mismo, más rápido | `perf/render-mas-rapido` |
| `ci/`, `chore/`, `refactor/`, `test/` | El CI, mantenimiento, reordenar código, solo tests | `ci/quality-timeout` |

Si el cambio es de una tarjeta del backlog, su id puede ir en el nombre (`feat/AICORE-11-capacity`).

## Commits

[Conventional Commits](https://www.conventionalcommits.org/), **en castellano**:

```
<tipo>(<alcance>): <qué cambia, en una línea>

<por qué, si no es obvio>
```

- **Tipos:** `feat`, `fix`, `docs`, `test`, `perf`, `refactor`, `ci`, `chore`.
- **Alcance:** la parte del sistema, como se viene usando: `front`, `render`, `publicar`, `publicaciones`, `redes`, `proyectos`, `ia`, `demo`, `demo-nube`…
- **La línea:** dice qué pasa ahora, en presente, sin punto final. Mejor el comportamiento que el nombre de la función.
- **El cuerpo:** el porqué, y lo que quien revisa no puede ver en el diff.

Ejemplos, tomados de `git log origin/dev`:

```
feat(demo-nube): el instalador elige los procesos del worker y el encode rápido
fix(render): el primer render de un video completo no se detiene
fix(front): «Detener render» solo cuando puede detener algo
perf(render): componer solo donde cambia el cuadro y encode configurable
docs(ia): el primer render de un video completo no se detiene
```

Un commit por cambio que se entienda solo. Si un cambio de código cambia cómo funciona un flujo, la página de [`documents/ia/`](documents/ia/README.md) que lo describe se actualiza en el mismo PR.

## Pull requests

1. Antes de pushear, traé `dev` y resolvé los conflictos en tu rama. Se une con un merge, sin reescribir lo que ya pusheaste:

   ```bash
   git fetch origin dev && git merge origin/dev
   ```

2. Corré [los checks del CI](#los-checks-del-ci-en-tu-máquina) de la parte que tocaste.
3. Abrí el PR **contra `dev`**. El título va como un commit (`fix(render): …`). El cuerpo, en castellano:
   - **qué cambia** y **por qué**;
   - **cómo se probó**: qué tests se sumaron y qué se corrió;
   - **qué no se probó** o queda afuera.
4. Tiene que quedar **el CI en verde**: el check `Required CI`, que junta los jobs `Quality`, `Docker build (web)`, `Docker build (worker)` y `Frontend`. Corre en cada PR contra `dev` o `main`.
5. Tiene que tener **una revisión aprobada**. Los comentarios de la revisión se arreglan con commits nuevos en la misma rama (no con force-push), y se vuelve a pedir la revisión.
6. Se une con un **merge commit** («Merge pull request #N…»), que conserva los commits de la rama. El autor del proyecto ([@RomeKai](https://github.com/RomeKai)) tiene la decisión final.

Lista corta antes de abrirlo:

- [ ] Sale de `dev` al día y va contra `dev`.
- [ ] Los checks de la parte que tocaste pasan en tu máquina.
- [ ] Cada comportamiento que cambia tiene un test que falla sin el cambio.
- [ ] Si hay un modelo nuevo o cambiado, la migración está en el PR (`makemigrations --check --dry-run` no pide ninguna).
- [ ] Si cambió un contrato de la web, `npm run contract:doc` no deja diferencias en `front/src/api/CONTRACT.md`.
- [ ] La documentación que describe lo que cambió está al día.
- [ ] Ningún secreto, key ni ruta de tu máquina en el diff.

## Los checks del CI, en tu máquina

El CI es [`.github/workflows/ci.yml`](.github/workflows/ci.yml). Tiene tres jobs y un cuarto, `Required CI`, que falla si alguno de los tres no pasó.

### `Quality`: el backend

Python 3.11, PostgreSQL 15 y Valkey 8 de verdad. No usa SQLite: los tests de la billetera prueban transacciones, concurrencia y `select_for_update`.

```bash
# Una base y un Valkey para los tests (se borran al cortarlos)
docker run --rm -d --name onecreator-ci-postgres \
  -e POSTGRES_DB=onecreator_ci -e POSTGRES_USER=postgres -e POSTGRES_PASSWORD=ci-password \
  -p 5432:5432 postgres:15-alpine
docker run --rm -d --name onecreator-ci-valkey -p 6379:6379 valkey/valkey:8-alpine
```

```bash
# Desde back/, una sola vez: las mismas versiones que el CI (PyTorch de CPU primero)
python3.11 -m venv venv && . venv/bin/activate
python -m pip install --upgrade -c requirements/constraints-ci.txt pip setuptools wheel
python -m pip install -c requirements/constraints-ci.txt \
  torch torchaudio torchvision --index-url https://download.pytorch.org/whl/cpu
python -m pip install -c requirements/constraints-ci.txt -r requirements/dev.txt -r requirements/ia.txt
python -m pip check
```

Además hacen falta FFmpeg y las librerías del sistema que instala el job (`ffmpeg libgl1 libegl1 libgles2 libglib2.0-0 libmagic1`).

```bash
# Desde back/: lo que corre el job, en el mismo orden
export DJANGO_SETTINGS_MODULE=backend.settings.ci
export DATABASE_URL=postgres://postgres:ci-password@127.0.0.1:5432/onecreator_ci
export CAPACITY_TEST_REDIS_URL=redis://127.0.0.1:6379/15
export SECRET_KEY=ci-only-not-a-secret USE_R2=False AWS_EC2_METADATA_DISABLED=true
export OPENAI_API_KEY=test-key-not-valid GEMINI_API_KEY=test-key-not-valid AYRSHARE_API_KEY=test-key-not-valid

python manage.py check
DJANGO_SETTINGS_MODULE=backend.settings.prod \
  SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(50))')" \
  ALLOWED_HOSTS=localhost CORS_ALLOWED_ORIGINS=https://example.invalid NUM_PROXIES=0 \
  FRONTEND_URL=https://example.invalid DEFAULT_FROM_EMAIL=no-reply@example.invalid \
  EMAIL_HOST=smtp.example.invalid \
  python manage.py check --deploy
python manage.py makemigrations --check --dry-run
python -m pytest --cov=apps --cov-report=term-missing --cov-report=xml:coverage.xml --junitxml=test-results.xml
```

- Mientras trabajás alcanza con el archivo que tocaste: `python -m pytest apps/videos/tests/test_media_urls.py`.
- Sin `CAPACITY_TEST_REDIS_URL`, los tests de los buckets de capacidad se saltean. El CI los corre.
- `pytest.ini` limita la suite a `back/apps/`. Un test que tarda más de 5 minutos corta la corrida y muestra dónde quedó.
- **El CI corta la red** antes de los checks: ningún test puede llamar a OpenAI, Gemini, Groq, R2, Ayrshare ni a otro proveedor. Usá datos sintéticos y mocks en el borde.
- Los reportes quedan en `back/coverage.xml` y `back/test-results.xml`. No se suben al repo.

### `Docker build`: las imágenes

Construye los dos targets de `back/Dockerfile`, sin publicarlos:

```bash
docker build --target web back
docker build --target worker back
```

Tarda y pesa varios GB (PyTorch): corrélo si tocaste `back/Dockerfile` o `back/requirements/`.

### `Frontend`: la web

Node 22. Desde `front/`:

```bash
npm ci
npm run lint
npm run typecheck
npm test
npm run build
npx playwright install --with-deps chromium   # una sola vez
npm run test:e2e
```

Qué hace cada uno está en [`front/README.md`](front/README.md#comandos).

## Convenciones de código

### Python y Django

- PEP 8. Imports agrupados: biblioteca estándar, terceros, propios.
- Nombres de variables, funciones y clases en inglés. Los textos que ve el usuario, en castellano.
- Vistas de DRF; permisos con los roles de `apps/core`. `TextChoices` para los enums y UUID como clave primaria.
- Toda variable de configuración se lee en `backend/settings/` con `django-environ` y se documenta en [`back/.env.example`](back/.env.example), con el mismo valor por defecto que el código.
- Las migraciones van siempre en el PR. Nunca `--fake`.
- **Los logs llevan ids, números y nombres de clases de error.** Nunca texto del usuario, prompts, transcripciones ni el mensaje de error de un proveedor.

### Web

Las reglas del front (contratos zod, mocks, componentes) están en [`front/README.md`](front/README.md).

### Documentación

En castellano, frases cortas, nombres exactos (comprobados con `grep`) y sin números de línea. Un runbook dice qué se probó y qué no.

## Extender el pipeline del CI

- Los checks de Django, las migraciones y pytest van en el job `quality`.
- Las validaciones de imágenes van en `docker-build` o en otro job que no publique nada.
- Todo job bloqueante nuevo se agrega a `needs` **y** a la comprobación explícita de `Required CI`.
- Sin filtros `paths` en este workflow: pueden dejar un check obligatorio pendiente para siempre.
- Sin `continue-on-error` en controles bloqueantes, sin llamadas a APIs reales, sin secretos de producción, sin login a registries y sin pasos de deploy.

---

## ⚖️ Acuerdo de Contribución (CLA)

Para participar en el desarrollo de este repositorio académico, todos los contribuyentes aceptan las siguientes condiciones:

### 1. Reconocimiento Académico
El código aportado será utilizado para la evaluación y calificación de la cátedra correspondiente en la UTN. Todos los contribuyentes serán mencionados en la sección de créditos del proyecto con su nombre y rol.

### 2. Cesión de Derechos Patrimoniales
Al abrir un Pull Request (PR) hacia cualquier rama de este repositorio, el contribuyente **cede voluntaria y gratuitamente** los derechos de explotación, uso comercial y modificación del código aportado a favor del autor original del proyecto (**Romeo Lorenzo Monfroglio**). El contribuyente conserva el derecho moral de ser reconocido como co-autor de las porciones de código que haya escrito.

### 3. Ausencia de Relación Comercial
La participación en este repositorio **no constituye** una relación laboral, comercial, societaria ni de ningún otro tipo entre los contribuyentes y el autor original. No se generan expectativas de compensación económica, participación en ganancias ni derechos patrimoniales futuros sobre el producto derivado de este código.

### 4. Uso del Código Aportado
El autor original se reserva el derecho exclusivo de:
- Utilizar el código aportado con fines comerciales.
- Modificar, adaptar, integrar o descartar cualquier contribución.
- Sublicenciar el código resultante bajo los términos que considere convenientes.

### 5. Alcance de la Contribución
Las contribuciones se aceptan "tal cual" (*as-is*). El autor original no está obligado a mantener, integrar ni dar soporte a ninguna contribución recibida.

### 6. Aceptación Implícita
**Al abrir un Pull Request o enviar código de cualquier forma a este repositorio, el contribuyente declara haber leído, comprendido y aceptado todos los términos de este acuerdo.**

---

> 📩 **Preguntas o consultas:** Contactar a Romeo Lorenzo Monfroglio a través de los canales de la cátedra o vía GitHub.
