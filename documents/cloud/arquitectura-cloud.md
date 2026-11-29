# Arquitectura cloud de OneCreator

> **Para:** la materia Desarrollo Cloud, y para quien opere o haga crecer el despliegue.
> **Estado:** describe lo que corre hoy (la demo en AWS) y el camino a producción. Lo que es plan y no código está marcado como **plan**.
> **Fuentes:** cada afirmación sobre el código apunta a un archivo del repo. Los datos de la cuenta de AWS (región, VPC, security group, Elastic IP) salen de la consola del equipo y están marcados como **dato del despliegue**: el repo no los puede probar.

## Índice

1. [Resumen](#1-resumen)
2. [Diagramas](#2-diagramas)
3. [Modelos de servicio](#3-modelos-de-servicio-iaas-paas-y-saas)
4. [Twelve-Factor App](#4-twelve-factor-app-factor-por-factor)
5. [AWS Well-Architected](#5-aws-well-architected-pilar-por-pilar)
6. [Escalabilidad](#6-escalabilidad-de-hoy-a-producción)
7. [Seguridad en profundidad](#7-seguridad-en-profundidad)
8. [Operación](#8-operación-resumen-del-runbook)
9. [CI/CD](#9-cicd)
10. [Costos](#10-costos)
11. [Lecciones del despliegue](#11-lecciones-de-este-despliegue)
12. [Diferencias entre los documentos y el código](#12-diferencias-entre-los-documentos-y-el-código)

## 1. Resumen

- **Dónde corre.** Una sola máquina virtual de AWS: EC2 **m7i-flex.large** (2 vCPU, 8 GiB), Ubuntu 24.04, disco EBS gp3 de 30 GiB, una Elastic IP y un subdominio de DuckDNS que apunta a ella ([runbook, pasos 1 y 2](../runbooks/demo-en-la-nube.md#1-la-máquina-en-aws)).
- **Qué corre adentro.** Ocho contenedores con Docker Compose, de tres archivos que se suman: [`docker-compose.yml`](../../docker-compose.yml), [`docker-compose.demo.yml`](../../docker-compose.demo.yml) y [`docker-compose.cloud.yml`](../../docker-compose.cloud.yml). Son `db`, `redis`, `web`, `worker`, `beat`, `front`, `proxy` y `caddy`.
- **Cómo se entra.** Solo Caddy publica puertos (80 y 443). Termina el HTTPS con un certificado de Let's Encrypt, pide usuario y contraseña, y le pasa todo al nginx, que reparte entre la web (Next.js), la API (Django) y los archivos de `/media` ([`Caddyfile`](../../docker/cloud/Caddyfile), [`nginx.conf`](../../docker/demo/nginx.conf)).
- **Cómo trabaja.** La API responde rápido y encola; los workers de Celery hacen lo pesado (transcribir, moderar, elegir clips, renderizar, publicar) y llaman a servicios externos: Groq, OpenAI, Gemini y Ayrshare ([`settings/base.py`](../../back/backend/settings/base.py)).
- **Qué no es.** No es producción: corre con `runserver`, `DEBUG=True` y una cuenta de contraseña conocida. Por eso tiene una contraseña adelante y la máquina se apaga después de la demo. El camino a producción está en la [sección 6](#6-escalabilidad-de-hoy-a-producción).

| Servicio | Imagen o build | Rol | Puerto publicado |
|---|---|---|---|
| `db` | `postgres:15-alpine` | Base de datos. Volumen `postgres_data` | Ninguno |
| `redis` | `valkey/valkey:8-alpine` | Broker de Celery, cache, locks y buckets de capacidad | Ninguno |
| `web` | `back/Dockerfile`, target `web` | Django + DRF. Migra y arranca `runserver` | `127.0.0.1:8001` |
| `worker` | `back/Dockerfile`, target `worker` | Celery, `-Q celery,render -c ${DEMO_WORKER_CONCURRENCY:-2}` | Ninguno |
| `beat` | `back/Dockerfile`, target `worker` | Celery Beat: las tareas periódicas. Uno solo | Ninguno |
| `front` | `front/Dockerfile` | Next.js (`next start`, puerto 3000) | Ninguno |
| `proxy` | `nginx:1.27-alpine` | Un solo origen: `/api`, `/admin`, `/static`, `/media` y la web | `127.0.0.1:8080` |
| `caddy` | `caddy:2.11.8` | HTTPS (ACME), usuario y contraseña, cookie de pase | `0.0.0.0:80` y `0.0.0.0:443` |

## 2. Diagramas

### a. La red en AWS

```mermaid
flowchart TB
    U["Navegador o proveedor de redes"] -->|"1. resuelve el nombre"| DNS["DuckDNS: registro A del subdominio"]
    U -->|"2. HTTPS al puerto 443"| EIP["Elastic IP"]
    DNS -.->|"apunta a"| EIP
    subgraph AWS["AWS, región us-east-2"]
        subgraph VPC["VPC por defecto 172.31.0.0/16"]
            subgraph SUB["Subnet pública"]
                SG{"Security group: 80 y 443 abiertos, 22 solo desde la IP del equipo"}
                subgraph EC2["EC2 m7i-flex.large, Ubuntu 24.04"]
                    subgraph NET["Red de Docker Compose"]
                        CADDY["caddy :80 :443"]
                        PROXY["proxy nginx"]
                        FRONT["front Next.js"]
                        WEB["web Django"]
                        WORKER["worker Celery"]
                        BEAT["beat"]
                        DB[("db Postgres 15")]
                        REDIS[("redis Valkey 8")]
                    end
                end
                EBS[("EBS gp3 30 GiB: imágenes, base, media, certificado, .env")]
            end
        end
    end
    EIP --> SG --> CADDY
    CADDY --> PROXY
    PROXY --> FRONT
    PROXY --> WEB
    WEB --> DB
    WEB --> REDIS
    WORKER --> DB
    WORKER --> REDIS
    BEAT --> REDIS
    EC2 --- EBS
    WORKER -->|"salida a internet"| EXT["Groq, OpenAI, Gemini, Ayrshare"]
```

**Dato del despliegue** (consola de AWS, no del repo): la región us-east-2, la VPC por defecto y su subnet pública. El runbook pide el security group con SSH desde «My IP» y HTTP y HTTPS desde internet, 30 GiB gp3 y la Elastic IP. La máquina no tiene subnets privadas ni NAT: el aislamiento entre servicios lo da la red de Docker, donde solo Caddy publica puertos hacia afuera.

### b. El camino de un pedido

```mermaid
sequenceDiagram
    autonumber
    participant B as Navegador
    participant C as Caddy
    participant N as nginx (proxy)
    participant F as Next.js (front)
    participant D as Django (web)
    participant P as Postgres
    participant V as Valkey

    B->>C: GET https://dominio/ (TLS)
    C->>C: rechaza rutas con .. o torcidas
    C-->>B: 401 pide usuario y contraseña (basic auth)
    B->>C: GET / con Authorization Basic
    C->>N: proxy a proxy:80, X-Forwarded-Proto https
    N->>F: location / va a front:3000
    F-->>B: página + cookie oc_demo_pase (la pone Caddy)
    B->>C: GET /api/v1/projects/ con Bearer JWT y la cookie
    C->>C: sin la cookie responde 401
    C->>N: proxy
    N->>D: location /api va a web:8000
    D->>P: consulta
    D->>V: cache y límites por IP
    D-->>B: JSON con URLs https
    B->>C: GET /media/... con la cookie
    C->>N: proxy
    N-->>B: archivo desde back/media (pedidos por rango)
```

Django arma URLs con `https://` porque confía en `X-Forwarded-Proto` solo con `TRUST_X_FORWARDED_PROTO=True`, y toma la IP del cliente dos saltos antes del final de `X-Forwarded-For` con `NUM_PROXIES=2` (Caddy y nginx). Las dos variables están en [`docker-compose.cloud.yml`](../../docker-compose.cloud.yml) y se leen en [`settings/base.py`](../../back/backend/settings/base.py). Las dos están apagadas por defecto: cualquier cliente puede mandar esas cabeceras.

### c. El camino asincrónico de un video

```mermaid
flowchart LR
    UP["Subida: POST /api/v1/projects/"] --> API["web: valida con ffprobe y reserva tokens"]
    API -->|"encola al confirmar la transacción"| Q1[["cola celery (Valkey)"]]
    Q1 --> W1["worker: process_initial_ingestion"]
    W1 -->|"transcripción"| GROQ["Groq Whisper"]
    W1 -->|"moderación"| OAI["OpenAI Moderation"]
    W1 -->|"selección de clips"| GEM["Gemini vía LiteLLM, con modelo de respaldo"]
    W1 --> REV["Revisión: la persona aprueba los clips"]
    REV -->|"un render_clip_task por clip"| Q2[["cola render (Valkey)"]]
    Q2 --> W2["worker: MoviePy + FFmpeg"]
    W2 --> ST[("Almacenamiento: disco local o R2 (USE_R2)")]
    W2 -->|"cobra o devuelve la reserva"| PG[("Postgres: billetera")]
    ST --> PUB["worker: upload_to_social_network"]
    PUB -->|"le pasa la URL del clip"| AYR["Ayrshare o Upload-Post"]
    AYR -->|"baja el clip por HTTPS"| ST
    BEAT["beat"] -->|"cada 15 min: recover_stuck_renders"| Q1
    BEAT -->|"cada 5 min: publicaciones programadas"| Q1
```

| Pieza | Qué hace | Dónde está |
|---|---|---|
| La API encola | La vista valida, reserva tokens y encola con `transaction.on_commit`: la tarea nunca corre contra una fila que no existe | [`views.py`](../../back/apps/videos/views.py) |
| Cola `render` aparte | `CELERY_TASK_ROUTES` manda `render_clip_task` y `render_video_segments` a `render`. Un render pesado no frena la ingesta de otro video | [`settings/base.py`](../../back/backend/settings/base.py) |
| Un mensaje por vez | `CELERY_WORKER_PREFETCH_MULTIPLIER = 1` y `acks_late`: si un worker muere, el broker vuelve a entregar el mensaje | [`settings/base.py`](../../back/backend/settings/base.py), [`tasks/render.py`](../../back/apps/videos/tasks/render.py) |
| Buckets de capacidad | `CapacityGate.reserve` y `settle`: token buckets atómicos (Lua) en Valkey, por modelo y por ventana, para no pasar los límites del proveedor. Sin lugar, la tarea espera y se re-encola | [`capacity.py`](../../back/apps/videos/services/ai/capacity.py), [ia/07](../ia/07-capacidad-costos-y-operacion.md#flujo-reserva-y-ajuste-de-capacidad) |
| Espera de moderación | Un 429 de OpenAI se espera adentro del chequeo (hasta `MODERATION_RATE_LIMIT_MAX_WAIT_SECONDS`, 120 s). `MODERATION_MAX_RPM` espacia los pedidos | [`core/security.py`](../../back/apps/core/security.py), [ia/03](../ia/03-transcripcion-moderacion-seleccion.md) |
| Modelo de respaldo | Si el modelo principal falla, un intento con `AI_FALLBACK_LLM_MODEL` | [`litellm_selection.py`](../../back/apps/videos/services/ai/litellm_selection.py) |
| Reservas de plata | `reserve_funds` bloquea tokens antes de empezar; `commit_reservation` cobra al entregar y `rollback_reservation` devuelve si falla | [`wallet_service.py`](../../back/apps/payments/services/wallet_service.py) |
| Recuperación | `recover_stuck_renders` cada 15 min: re-encola, cobra lo entregado o falla con reembolso lo que quedó trabado | [`render_recovery.py`](../../back/apps/videos/tasks/render_recovery.py), `CELERY_BEAT_SCHEDULE` en [`settings/base.py`](../../back/backend/settings/base.py) |

En la demo, `AI_CAPACITY_ENABLED` queda en `False` (el valor de [`back/.env.example`](../../back/.env.example); el instalador no lo cambia): los buckets están en el código y probados en el CI contra un Valkey real, pero no corren en esta máquina.

### d. El despliegue con el instalador

```mermaid
flowchart TD
    A["SSH a la máquina"] --> B["curl de instalar.sh y bash instalar.sh dominio email"]
    B --> C{"El dominio apunta a esta IP"}
    C -->|"no"| C1["Avisa y sigue: Caddy reintenta el certificado"]
    C -->|"sí"| D["Clona o actualiza el repo en dev"]
    C1 --> D
    D --> E["back/.env: configuración y keys de IA, probadas contra cada proveedor"]
    E --> F["Calcula los procesos del worker: min(vCPU, GiB / 4), entre 1 y 6"]
    F --> G[".env de la raíz: dominio, hash de la contraseña, cookie, contraseña de la base"]
    G --> H["docker compose config: sin avisos"]
    H --> I["up -d --build"]
    I --> J["Vuelve a crear caddy y proxy"]
    J --> K{"web healthy"}
    K -->|"no"| K1["Corta y dice qué log mirar"]
    K -->|"sí"| L["seed_demo"]
    L --> M["Comprueba HTTPS: 401 en /, 404 en /Admin/x, 401 en /media sin cookie"]
    M --> N["Muestra la URL y la contraseña"]
```

El detalle de cada paso está en [la sección 8](#8-operación-resumen-del-runbook) y en [`instalar.sh`](../../docker/cloud/instalar.sh).

## 3. Modelos de servicio: IaaS, PaaS y SaaS

### Qué usamos de cada modelo

| Modelo | Qué | Para qué | Qué administramos nosotros |
|---|---|---|---|
| **IaaS** | EC2 | El cómputo: una máquina virtual | El sistema operativo, Docker, la app, los parches |
| **IaaS** | EBS gp3 | El disco: imágenes, base, media, certificado | El espacio, los snapshots |
| **IaaS** | Elastic IP, VPC, security group | La IP fija y el firewall | Las reglas de entrada |
| **SaaS** | Groq | Transcripción (Whisper) | La key y el límite de uso |
| **SaaS** | OpenAI | Moderación de contenido | La key |
| **SaaS** | Gemini, vía LiteLLM | Elegir clips, leer prompts, textos de publicación | La key, el modelo principal y el de respaldo |
| **SaaS** | Ayrshare o Upload-Post | Publicar en redes (`SOCIAL_PROVIDER`) | La key y los perfiles |
| **SaaS** | DuckDNS | El nombre de dominio | El registro A |
| **SaaS** | Let's Encrypt (ZeroSSL de respaldo) | El certificado, por ACME | Nada: Caddy lo saca y lo renueva |
| **SaaS** | GitHub y GitHub Actions | El repo y el CI | El workflow |
| **Almacenamiento como servicio** | Cloudflare R2, opcional (`USE_R2`) | Objetos compatibles con S3. En la demo está apagado: los archivos van al disco | El bucket y las keys |

LiteLLM es una librería, no un servicio: corre adentro del worker y unifica las llamadas a los modelos ([ADR-001](../adrs/001-llm-provider-selection.md)).

### Lo administrado que no usamos, y por qué

| Servicio | Qué reemplazaría | Por qué no hoy | Cuándo sí |
|---|---|---|---|
| RDS (Postgres) | El contenedor `db` | Una demo de un día: una base administrada suma costo fijo y una red más compleja | Producción: backups, Multi-AZ y parches sin trabajo nuestro |
| ElastiCache (Valkey) | El contenedor `redis` | Igual: un contenedor alcanza para una máquina | Cuando haya más de una máquina de workers |
| ECS o Fargate | Docker Compose | Compose es el mismo archivo en la laptop y en la nube; ECS pide registro de imágenes, task definitions y roles | Cuando haya que escalar servicios por separado |
| Lambda | El worker | Un render dura minutos, usa hasta 3,5 GiB y necesita FFmpeg: no entra bien en una función de 15 minutos como máximo | Tareas cortas: webhooks, miniaturas |
| S3 | El disco local o R2 | La [ADR-004](../adrs/004-cloudflare-r2-storage.md) eligió R2 porque no cobra la salida de datos, y el video sale mucho | Si todo queda dentro de AWS con CloudFront |
| Route 53 y ACM | DuckDNS y Let's Encrypt | Son gratis y alcanzan sin dominio propio | Con dominio propio y un balanceador |

La decisión de fondo está en la [ADR-006](../adrs/006-deployment-strategy.md): una máquina con Docker Compose, por costo fijo y por tener el mismo entorno en todos lados.

### El modelo de responsabilidad compartida

En IaaS, AWS responde por la seguridad **de** la nube y nosotros por la seguridad **en** la nube.

| Capa | Quién | Cómo lo cubrimos acá |
|---|---|---|
| Centros de datos, hardware, hipervisor, red física | AWS | — |
| Durabilidad del volumen EBS dentro de su zona | AWS | — |
| Firewall de red (security group) | Nosotros, con la herramienta de AWS | 80 y 443 abiertos; 22 solo desde la IP del equipo |
| Acceso a la máquina | Nosotros | Par de claves ED25519; la privada no sale de la computadora de quien opera ([runbook, paso 1](../runbooks/demo-en-la-nube.md#1-la-máquina-en-aws)) |
| Sistema operativo y Docker | Nosotros | Ubuntu 24.04 LTS. **Sin automatizar**: los parches son manuales |
| Cifrado en tránsito | Nosotros | TLS en Caddy, con renovación automática |
| Identidad y acceso de la app | Nosotros | Basic auth, cookie de pase, JWT, límites por IP |
| Datos y backups | Nosotros | **Hueco**: no hay backup automático (ver [sección 8](#8-operación-resumen-del-runbook)) |
| Secretos | Nosotros | Archivos `.env` con permisos 600, fuera de git |
| Seguridad de los modelos y de las redes sociales | El proveedor SaaS | Nosotros cuidamos la key y qué datos mandamos |

## 4. Twelve-Factor App, factor por factor

| # | Factor | Dónde lo cumple el repo | Dónde se aparta la demo |
|---|---|---|---|
| I | **Código base**: un repo, muchos despliegues | Un repo; la laptop, el CI y la nube salen de la misma rama `dev` | — |
| II | **Dependencias** declaradas y aisladas | `back/requirements/` con `constraints-ci.txt`, `front/package-lock.json`, y todo adentro de imágenes ([`back/Dockerfile`](../../back/Dockerfile), [`front/Dockerfile`](../../front/Dockerfile)) | — |
| III | **Configuración** en el entorno | Todo sale de variables (`django-environ` en [`settings/base.py`](../../back/backend/settings/base.py)); [`back/.env.example`](../../back/.env.example) las documenta. Los compose fallan si falta una obligatoria (`${VAR:?mensaje}`) | El `.env` es un archivo en el disco, no un gestor de secretos |
| IV | **Servicios de respaldo** como recursos conectables | `DATABASE_URL`, `REDIS_URL`, `CACHE_REDIS_URL`: cambiar el contenedor por RDS o ElastiCache es cambiar una URL. `USE_R2` cambia disco por R2 sin tocar código ([`storage_service.py`](../../back/apps/videos/services/storage_service.py)) | — |
| V | **Construir, publicar, ejecutar** separados | Imágenes con targets `web` y `worker`; el CI las construye en cada PR | Se construye **en la misma máquina** que ejecuta, y `docker-compose.yml` monta el código (`./back:/app`). La web lleva la configuración fija en el build (`NEXT_PUBLIC_*`). El plan (PR #156) publica imágenes con el tag del commit |
| VI | **Procesos** sin estado | La sesión es un JWT; el estado va a Postgres y Valkey; los locks y la cache son compartidos entre procesos ([ia/07](../ia/07-capacidad-costos-y-operacion.md#cache-compartida)) | Con `USE_R2=False` los videos viven en `back/media`, en el disco: `web`, `worker` y `proxy` comparten esa carpeta y no se pueden separar en dos máquinas. Con R2 el proceso vuelve a no tener estado |
| VII | **Asignación de puertos** | Cada servicio expone su puerto: Django 8000, Next.js 3000, nginx 80. Nada depende de un servidor web instalado en el host | — |
| VIII | **Concurrencia** por procesos | Tipos de proceso separados (`web`, `worker`, `beat`) y dos colas. El worker escala con `-c`: `DEMO_WORKER_CONCURRENCY`, calculada por el instalador | `web` es un solo `runserver`. El compose de producción usa gunicorn con varios workers ([`docker-compose.prod.yml`](../../docker-compose.prod.yml)) |
| IX | **Desechabilidad**: arranque rápido y cierre prolijo | `acks_late`: una tarea de un worker que muere vuelve a la cola. Topes de tiempo por tarea. El worker recicla procesos (`CELERY_WORKER_MAX_TASKS_PER_CHILD`). Un reinicio de Docker deja `web` healthy en 12 s ([runbook](../runbooks/demo-en-la-nube.md#qué-se-verificó-y-qué-no)) | Un render cortado se hace de nuevo desde el principio |
| X | **Paridad** entre desarrollo y producción | Los mismos compose: la nube es la demo local más un archivo. Postgres 15 y Valkey 8 también en el CI ([`ci.yml`](../../.github/workflows/ci.yml)) | La demo usa `settings.dev`; producción, `settings.prod`. El CI corre `check --deploy` con `settings.prod` para que esa diferencia no se rompa |
| XI | **Logs** como flujo de eventos | Todo va a la salida estándar. `LOG_FORMAT=json` escribe un objeto por línea y `LOG_SERVICE` marca el servicio ([`structured_logging.py`](../../back/apps/core/structured_logging.py)). Los logs llevan ids y clases de error, nunca texto de la persona | Nadie los junta: se leen con `docker compose logs`. Con `DEBUG`, el formato es texto |
| XII | **Procesos de administración** | Comandos de `manage.py` que corren en el mismo entorno: `migrate`, `seed_demo`, `recover_stuck_renders`, `settle_stale_reservations`, `assign_default_plan`, `export_ai_pilot_metrics` ([`management/commands/`](../../back/apps/videos/management/commands/)) | `migrate` corre al arrancar `web`: sirve con una réplica, no con varias |

## 5. AWS Well-Architected, pilar por pilar

### Excelencia operativa

| Evidencia | Dónde |
|---|---|
| Un comando que se puede repetir despliega y actualiza | [`instalar.sh`](../../docker/cloud/instalar.sh) |
| Runbooks con lo probado y lo no probado, y una tabla de síntomas | [`demo-en-la-nube.md`](../runbooks/demo-en-la-nube.md#9-si-algo-falla) |
| Infraestructura de la app como código (compose, Caddyfile, nginx) y cambios por PR con CI | [`ci.yml`](../../.github/workflows/ci.yml), [ADR-007](../adrs/007-ci-github-actions.md) |
| Eventos de log con nombre y una guía de qué mirar | [ia/07](../ia/07-capacidad-costos-y-operacion.md#operación-eventos-de-log) |
| Alerta cuando una tarea falla N veces seguidas (log `alert.task_failing` y email a `ADMINS`) | [`task_alerts.py`](../../back/apps/core/task_alerts.py) |

**Huecos:** la infraestructura de AWS se creó a mano en la consola (sin Terraform). No hay métricas ni tableros. El despliegue es manual, por SSH.

### Seguridad

| Evidencia | Dónde |
|---|---|
| TLS con certificado automático; `http` redirige a `https` | [`Caddyfile`](../../docker/cloud/Caddyfile) |
| Basic auth antes de la web, con bcrypt | [`Caddyfile`](../../docker/cloud/Caddyfile), [`instalar.sh`](../../docker/cloud/instalar.sh) |
| Cookie de pase `oc_demo_pase` (Secure, HttpOnly, SameSite=Lax) que piden la API y `/media` | [`Caddyfile`](../../docker/cloud/Caddyfile) |
| Rutas con `..` (400) y variantes torcidas de las rutas abiertas (404), rechazadas antes de todo | [`Caddyfile`](../../docker/cloud/Caddyfile) |
| Solo Caddy escucha hacia afuera; la API y el nginx quedan en `127.0.0.1`; la base y Valkey no publican puerto | [`docker-compose.demo.yml`](../../docker-compose.demo.yml), [`docker-compose.yml`](../../docker-compose.yml) |
| Secretos fuera de git (`.env` en `.gitignore`), con permisos 600 | [`.gitignore`](../../.gitignore), [`instalar.sh`](../../docker/cloud/instalar.sh) |
| Topes de tamaño por ruta y `X-Content-Type-Options: nosniff` en `/media` | [`nginx.conf`](../../docker/demo/nginx.conf) |
| Producción se niega a arrancar con un `SECRET_KEY` débil | [`settings/prod.py`](../../back/backend/settings/prod.py) |
| CI con permisos mínimos (`contents: read`), acciones fijadas por hash y sin red externa durante los tests | [`ci.yml`](../../.github/workflows/ci.yml) |

**Huecos:** `DEBUG=True` y `runserver`. Una sola contraseña compartida. Sin IAM por rol, sin WAF, sin cifrado del volumen declarado, sin rotación automática de keys. El detalle está en la [sección 7](#7-seguridad-en-profundidad).

### Fiabilidad

| Evidencia | Dónde |
|---|---|
| `restart: unless-stopped` en los ocho servicios: la demo vuelve sola si la máquina se reinicia | [`docker-compose.cloud.yml`](../../docker-compose.cloud.yml) |
| Healthchecks en `db`, `redis` y `web`; el worker y el beat arrancan cuando `web` ya migró | [`docker-compose.demo.yml`](../../docker-compose.demo.yml) |
| El nginx vuelve a resolver `web` y `front` cada 5 s: recrear un contenedor no deja un 502 | [`nginx.conf`](../../docker/demo/nginx.conf) |
| Reintentos con espera creciente en la ingesta y en el render | `PIPELINE_MAX_RETRIES` en [`settings/base.py`](../../back/backend/settings/base.py) |
| Tareas de recuperación periódicas (`recover_stuck_renders`, `dispatch_scheduled_posts_batch`) | `CELERY_BEAT_SCHEDULE` en [`settings/base.py`](../../back/backend/settings/base.py) |
| Pagos idempotentes: una `Idempotency-Key` repetida devuelve el mismo pago | [`payments.py`](../../back/apps/payments/services/payments.py) |
| La plata nunca queda en el aire: reservar, y después cobrar o devolver | [`wallet_service.py`](../../back/apps/payments/services/wallet_service.py) |
| Elastic IP: apagar y prender no cambia la dirección | [runbook, paso 1](../runbooks/demo-en-la-nube.md#1-la-máquina-en-aws) |
| El certificado y la cuenta de ACME en volúmenes: un `up` no pide otro | [`docker-compose.cloud.yml`](../../docker-compose.cloud.yml) |

**Huecos:** un solo punto de falla en todo (una máquina, una zona, un disco). Sin backups automáticos. `worker`, `beat`, `front`, `proxy` y `caddy` no tienen healthcheck. Sin límites de memoria por contenedor: un render que se pasa puede afectar a los demás.

### Eficiencia de rendimiento

| Evidencia | Dónde |
|---|---|
| Cola `render` separada: lo pesado no frena lo liviano | `CELERY_TASK_ROUTES` en [`settings/base.py`](../../back/backend/settings/base.py) |
| Composición rápida: subtítulos y marca de agua solo donde cambian el cuadro, con el mismo resultado | [`fast_composite.py`](../../back/apps/videos/services/fast_composite.py), [ia/06](../ia/06-render-caras-y-hablante.md#cuánto-tarda-un-render) |
| Encode ajustable por entorno (`RENDER_FFMPEG_PRESET`, `RENDER_FFMPEG_CRF`) | [`settings/base.py`](../../back/backend/settings/base.py) |
| Procesos del worker calculados para la máquina | [`instalar.sh`](../../docker/cloud/instalar.sh) |
| La transcripción va a un servicio con GPU (Groq) en lugar de correr Whisper en 2 vCPU | [ADR-008](../adrs/008-groq-whisper-migration.md) |
| Subidas sin guardar antes en el proxy (`proxy_request_buffering off`) y `/media` servido por nginx con pedidos por rango | [`nginx.conf`](../../docker/demo/nginx.conf) |

**Huecos:** sin CDN. `runserver` atiende de a un proceso. Los 2 vCPU de la instancia son dos hilos de un mismo núcleo: dos renders a la vez rinden menos que el doble de uno ([runbook](../runbooks/demo-en-la-nube.md#que-los-clips-salgan-más-rápido)).

### Optimización de costos

| Evidencia | Dónde |
|---|---|
| Instancia flex, elegible para el plan gratuito nuevo de AWS | [runbook, paso 1](../runbooks/demo-en-la-nube.md#1-la-máquina-en-aws) |
| Apagar después de la demo: una máquina apagada no cobra cómputo | [runbook, sección 10](../runbooks/demo-en-la-nube.md#10-después-de-la-demo-apagar-y-qué-cuesta) |
| R2 no cobra la salida de datos | [ADR-004](../adrs/004-cloudflare-r2-storage.md) |
| Costo de IA registrado por llamada, con una tabla de precios versionada | [`pricing.py`](../../back/apps/videos/services/ai/pricing.py), [ia/07](../ia/07-capacidad-costos-y-operacion.md#precios) |
| Tope de perfiles pagos en el proveedor de redes (`SOCIAL_MAX_PROFILES=2` en la demo) | [`instalar.sh`](../../docker/cloud/instalar.sh) |
| DuckDNS y Let's Encrypt, gratis | [runbook, paso 2](../runbooks/demo-en-la-nube.md#2-el-dominio) |

**Huecos:** sin presupuesto ni alarma de facturación en AWS. La máquina cobra por hora aunque nadie la use.

### Sostenibilidad

- La máquina se apaga cuando no se usa, y un render ya hecho no se repite.
- El render usa menos CPU por clip desde la PR #235: menos de la mitad en el encoder.
- La transcripción usa un servicio compartido en lugar de una GPU propia prendida todo el día.
- **Huecos:** no medimos consumo, y la región se eligió por precio y no por su energía.

## 6. Escalabilidad: de hoy a producción

Hoy el sistema escala **hacia arriba** (una máquina más grande: el instalador recalcula los procesos del worker). Para escalar **hacia los costados** hace falta sacar el estado de la máquina. El orden de la tabla es el orden sugerido.

Los costos son **aproximados**, de precios públicos de us-east-1, para dar un orden de magnitud. Hay que confirmarlos en la calculadora de AWS antes de decidir.

| # | Paso | Qué resuelve | Costo (aprox.) |
|---|---|---|---|
| 1 | **R2 o S3 para los archivos** (`USE_R2=True`), con CloudFront o el CDN de Cloudflare | Los procesos quedan sin estado: es el requisito de todo lo demás. El proveedor de redes baja el clip con una URL firmada en lugar de una ruta abierta | Por GB guardado: centavos por GB al mes. R2 no cobra la salida; S3 sí, salvo por CloudFront dentro de su cupo |
| 2 | **Gunicorn y `settings.prod`** | Sale `runserver` y `DEBUG`. Ya está en [`docker-compose.prod.yml`](../../docker-compose.prod.yml) | Nada |
| 3 | **Secrets Manager** o Parameter Store | Las keys salen del disco; rotación y auditoría | Aprox. US$0,40 por secreto por mes; Parameter Store estándar, gratis |
| 4 | **RDS Postgres Multi-AZ** con backups automáticos | La base sobrevive a la máquina y a una zona; restaurar a un punto en el tiempo | Desde aprox. US$25 a US$30 por mes en la instancia más chica con Multi-AZ |
| 5 | **ElastiCache (Valkey)** | El broker y los buckets de capacidad compartidos entre varias máquinas | Desde aprox. US$12 por mes en un nodo chico |
| 6 | **CloudWatch**: logs, métricas y alarmas | Los logs JSON ya salen por la salida estándar: falta juntarlos. Alarmas por profundidad de cola, errores 5xx y `alert.task_failing` | Por GB de logs y por alarma: pocos dólares al mes a esta escala |
| 7 | **ALB + Auto Scaling Group para `web`**, con ACM | Varias réplicas de la API en dos zonas, con chequeo de salud en `/api/v1/status/`. `NUM_PROXIES` pasa a contar el balanceador | Aprox. US$20 por mes el balanceador, más las instancias |
| 8 | **Workers escalados por profundidad de cola** | Más workers cuando la cola `render` crece, y cero cuando está vacía. Opciones: un grupo de instancias aparte, ECS o Fargate, **Spot** (un render cortado vuelve a la cola por `acks_late`) o instancias con GPU para el encode | Por uso. Spot suele costar una fracción del precio a demanda |
| 9 | **Infraestructura como código** (Terraform o CloudFormation) | La red, el security group y las máquinas dejan de crearse a mano; un entorno de staging igual al de producción | Nada, salvo el tiempo |
| 10 | **CD con GitHub Actions + OIDC** | Desplegar sin claves de larga vida guardadas en GitHub. La PR #156 es el primer paso (por SSH) | Nada |
| 11 | **Despliegues blue/green** | Cambiar de versión sin corte y volver atrás en segundos. Pide migraciones compatibles con la versión anterior | El doble de cómputo mientras dura el cambio |
| 12 | **Subnets privadas** para la base, Valkey y los workers | Solo el balanceador queda en la subnet pública | Un NAT Gateway, aprox. US$32 por mes más el tráfico |

Qué ya está preparado en el código para esto: las URLs de los servicios de respaldo (factor IV), `USE_R2`, las dos colas, `acks_late` con recuperación, los límites por IP que entienden proxies (`NUM_PROXIES`), el beat separado del worker (tiene que haber uno solo) y los buckets de capacidad en Valkey, que ya son compartidos entre workers.

## 7. Seguridad en profundidad

### Las capas que cruza un pedido

| # | Capa | Qué frena | Dónde |
|---|---|---|---|
| 1 | Security group | Todo lo que no sea 80, 443 o el SSH del equipo | AWS (dato del despliegue) |
| 2 | TLS en Caddy | Que alguien lea o cambie el tráfico | [`Caddyfile`](../../docker/cloud/Caddyfile) |
| 3 | Normalización de rutas | `/api/../admin/x`, `/Admin/x`, `//admin/x`: Caddy compara rutas limpias y sin mirar mayúsculas, y el nginx y Django no. Sin estas reglas esas rutas esquivaban la contraseña | [`Caddyfile`](../../docker/cloud/Caddyfile) |
| 4 | Basic auth | Entrar a la web sin la contraseña de la demo | [`Caddyfile`](../../docker/cloud/Caddyfile) |
| 5 | Cookie de pase | Usar la API o bajar `/media` sin haber pasado por la web. La API no puede pedir basic auth: la web ya manda su propio `Authorization: Bearer` | [`Caddyfile`](../../docker/cloud/Caddyfile) |
| 6 | Topes de tamaño por ruta | Pedidos enormes a rutas que no suben archivos | [`nginx.conf`](../../docker/demo/nginx.conf), [`upload_limits.py`](../../back/apps/core/upload_limits.py) |
| 7 | JWT, roles y workspace | Ver datos de otro workspace | DRF, en [`settings/base.py`](../../back/backend/settings/base.py) |
| 8 | Límites por IP y por cuenta | Fuerza bruta y abuso. Necesitan la IP real: `NUM_PROXIES=2` | [`settings/base.py`](../../back/backend/settings/base.py) |
| 9 | Validación de la subida y de los links | Archivos que no son video, y links a direcciones internas (SSRF) | [`media_validation.py`](../../back/apps/videos/services/media_validation.py), [`link_validation.py`](../../back/apps/videos/services/link_validation.py) |
| 10 | Moderación que falla cerrado | Contenido no permitido: si OpenAI no responde, el proyecto no avanza | [`core/security.py`](../../back/apps/core/security.py) |

### Dónde viven los secretos

| Secreto | Dónde | Protección |
|---|---|---|
| Keys de IA y de Ayrshare, `SECRET_KEY` de Django | `back/.env`, en el disco de la máquina | Permisos 600, en `.gitignore`. El instalador las lee sin mostrarlas y borra `keys.env` después de leerlo |
| Dominio, hash de la contraseña, token de la cookie, contraseña de la base | `.env` en la raíz del repo, en la máquina | Permisos 600 (`umask 077`). La contraseña de la web se guarda como hash bcrypt |
| La contraseña de la web, en claro | `~/demo-clave-web.txt` | Solo para el usuario de la máquina |
| La clave privada de SSH | La computadora de quien opera | Nunca en la máquina ni en el repo |
| Secretos del CI | Ninguno real: el CI usa keys falsas | [`ci.yml`](../../.github/workflows/ci.yml) |

Una key con un signo `$` se rechaza: Docker Compose lo leería como una variable y cortaría el valor ([`instalar.sh`](../../docker/cloud/instalar.sh)).

### Qué es público a propósito

| Ruta | Por qué |
|---|---|
| `/media/videos/<usuario>/<proyecto>/<archivo>.mp4` | Los clips renderizados. El proveedor de redes los baja de ahí al publicar y no tiene cómo mandar la cookie (`provider_media_url` en [`storage_service.py`](../../back/apps/videos/services/storage_service.py)). Son tres UUID, el último al azar en cada render: no se adivinan |
| `/media/demo/clips/clip-<n>.mp4` | Los clips de ejemplo: un patrón de colores |
| `/admin/` y `/static/` | El admin de Django, con su propio login |
| `/mockServiceWorker.js` | Un archivo público de MSW que el navegador pide sin la página |

Todo lo demás de `/media` (el video original con su nombre de archivo, miniaturas, brand kits, zips) pide la cookie. Con R2 esto desaparece: el proveedor recibe una URL firmada que vence.

### Riesgos conocidos de la demo y cómo se contienen

| Riesgo | Contención |
|---|---|
| `DEBUG=True`: una página de error muestra configuración | Basic auth y la cookie adelante: solo llega quien tiene la contraseña |
| `runserver`: no es un servidor de producción | Pocos usuarios, y solo durante la demo |
| La cuenta de la demo tiene una contraseña que está en el repo público (`seed_demo`) | No sirve sin pasar antes por la contraseña de Caddy, que no está en ningún repo. `seed_demo` se niega a correr sin `DEBUG` |
| Todos comparten la misma cuenta y gastan las mismas keys | Tope de perfiles de redes, TikTok solo en privado por defecto (`SOCIAL_TIKTOK_PRIVACY_LEVELS=SELF_ONLY`) |
| Las keys quedan en el disco | **Apagar o terminar la máquina después de la demo y rotar las keys** |
| El SSH queda abierto a una IP que puede cambiar | El security group se edita desde la consola; nunca `0.0.0.0/0` |

## 8. Operación: resumen del runbook

El procedimiento completo, con cada comando, está en el [runbook de la demo en la nube](../runbooks/demo-en-la-nube.md). Acá va el mapa. `demo` es el alias de `docker compose` con los tres archivos.

| Tarea | Cómo |
|---|---|
| **Desplegar** | `bash ~/instalar.sh <dominio> <email>`, con Docker ya instalado ([atajo del paso 4](../runbooks/demo-en-la-nube.md#4-el-código)) |
| **Actualizar** | Bajar el instalador de nuevo y correrlo: trae `dev`, reconstruye y conserva keys y contraseñas |
| **Cambiar el tamaño de la máquina** | Stop → Change instance type → Start, y el instalador de nuevo para recalcular los procesos del worker. La Elastic IP mantiene el dominio ([runbook](../runbooks/demo-en-la-nube.md#que-los-clips-salgan-más-rápido)) |
| **Ver logs** | `demo logs web`, `worker` o `caddy`, con `--tail 50`. Estado: `demo ps`. Consumo: `docker stats --no-stream` |
| **Qué pasa en un reinicio** | Docker arranca solo y levanta los ocho servicios (`restart: unless-stopped`) en uno o dos minutos. Las tareas a medias vuelven a la cola o las toma la recuperación |
| **Recuperar trabajo trabado** | Lo hace el beat cada 15 min. A mano: `demo exec web python manage.py recover_stuck_renders` (solo reporta) y con `--apply` ([ia/07](../ia/07-capacidad-costos-y-operacion.md#operación-renders-trabados)). Para reservas de tokens: `settle_stale_reservations` |
| **Backup** | Un **snapshot del volumen EBS** desde la consola: lleva la base, los videos, el certificado y los `.env`. No está automatizado y no se ensayó restaurar: es un hueco |
| **Apagar** | Stop: deja de cobrar la máquina; el disco y la IP siguen. Terminate y liberar la Elastic IP: deja de cobrar todo ([runbook, sección 10](../runbooks/demo-en-la-nube.md#10-después-de-la-demo-apagar-y-qué-cuesta)) |

### El instalador

[`docker/cloud/instalar.sh`](../../docker/cloud/instalar.sh) hace los pasos 4 a 7 del runbook con un comando.

- **Se puede repetir.** Cada corrida deja el mismo estado: actualiza el código y conserva las keys, la contraseña de la web y la de la base (cambiarla después del primer `up` rompería la base).
- **Las keys.** Las toma de `keys.env` (y borra el archivo) o las pide de a una sin mostrarlas. Limpia lo que la terminal agrega al pegar y prueba cada key contra su proveedor antes de guardarla.
- **Qué escribe.** `back/.env` (configuración y keys), el `.env` de la raíz (dominio, hash, cookie, contraseña de la base, `DEMO_WORKER_CONCURRENCY`), `~/demo-clave-web.txt` y el alias `demo` en `~/.bashrc`.
- **El worker.** `min(vCPU, GiB de memoria / 4)`, entre 1 y 6: un render llega a 1,4 GiB con una fuente de 1080p y a 3,5 GiB con una 4K. En la m7i-flex.large son 2.
- **Comprueba.** `docker compose config` sin avisos, `web` healthy, y por HTTPS: `/` pide contraseña, una ruta torcida da 404 y `/media` sin cookie da 401.

| Opción | Qué hace |
|---|---|
| `--workers=N`, `--workers=auto` | Fija los procesos del worker, o vuelve al cálculo |
| `--sin-redes` | Saca la key de Ayrshare: Redes y Publicar vuelven a los mocks |
| `--sin-ejemplos`, `--con-ejemplos` | La cuenta de la demo sin o con los proyectos de ejemplo |
| `--tiktok-publico`, `--tiktok-privado` | Todas las privacidades de TikTok, o solo «Solo yo» |

## 9. CI/CD

### Integración continua (hoy)

[`.github/workflows/ci.yml`](../../.github/workflows/ci.yml) corre en cada PR a `dev` o a `main`. Una corrida nueva del mismo PR cancela la anterior.

| Job | Qué hace |
|---|---|
| `quality` | Levanta Postgres 15 y Valkey 8 como servicios. Instala las dependencias con versiones fijas. **Corta la red externa** con iptables: ningún test puede llamar a un proveedor. Corre `manage.py check`, `check --deploy` con `settings.prod`, `makemigrations --check` y pytest con cobertura. Sube los reportes |
| `docker-build` | Construye las imágenes `web` y `worker` con Buildx y cache, sin publicarlas |
| `frontend` | `npm ci`, lint, typecheck, tests unitarios, build y un smoke con Playwright |
| `required-ci` | Falla si alguno de los tres no terminó bien: un solo chequeo para exigir en la rama |

### Despliegue continuo (plan)

Hoy el despliegue es manual: SSH y el instalador. La **PR #156 (INFRA-03)** está abierta y sin unir; lo que sigue describe su propuesta, no el código de `dev`:

- Cada merge a `dev` despliega staging; cada merge a `main`, producción, con aprobación manual.
- Las imágenes `web` y `worker` se publican en GHCR con el tag del commit (separa construir de ejecutar: factor V).
- El despliegue corre por SSH, hace un smoke contra `/api/v1/status/` y vuelve solo a la versión anterior si falla.
- Las migraciones no se revierten: tienen que ser compatibles con la versión anterior.

El paso siguiente es cambiar la clave de SSH guardada en GitHub por OIDC ([sección 6](#6-escalabilidad-de-hoy-a-producción)).

## 10. Costos

### La infraestructura

Del [runbook, sección 10](../runbooks/demo-en-la-nube.md#10-después-de-la-demo-apagar-y-qué-cuesta). Son precios aproximados de us-east-1; con el plan gratuito nuevo de AWS salen de los créditos.

| Qué | Cuánto | Mientras… |
|---|---|---|
| La máquina (m7i-flex.large) | Unos US$0,10 por hora (US$2,3 por día) | Está prendida |
| El disco (30 GB gp3) | Unos US$2,4 por mes | Existe, prendida o apagada |
| La Elastic IP | US$0,005 por hora (US$3,6 por mes) | Existe, asociada o no |

De ahí sale la cuenta: prendida todo el mes, unos US$73 de máquina más US$6 de disco e IP. Apagada, US$6. Terminada y con la IP liberada, nada. Por eso «apagar después de la demo» es la decisión de costo más importante.

### La IA, por video

| Qué | Cuánto | Fuente |
|---|---|---|
| Transcripción (Groq, `whisper-large-v3-turbo`) | US$0,04 por hora de audio: unos US$0,007 un video de 10 minutos | [ia/07](../ia/07-capacidad-costos-y-operacion.md#precios), [ADR-002](../adrs/002-whisper-local-transcription.md) |
| Moderación (OpenAI) | Gratis | [ia/07](../ia/07-capacidad-costos-y-operacion.md#flujo-reserva-y-ajuste-de-capacidad) |
| Selección de clips (Gemini) | Por tokens: unos 456 tokens de entrada por minuto de audio | [ADR-012](../adrs/012-model-profiles-and-capacity.md) |
| **Total medido** | **US$0,027 cada 30 minutos de video**, con el modelo de respaldo más barato y sin contar tokens de razonamiento: el número real es algo mayor | [ADR-012](../adrs/012-model-profiles-and-capacity.md) |

Cada llamada deja una fila en `AIUsageRecord` con su costo estimado, así el costo por video se puede sumar después ([ia/07](../ia/07-capacidad-costos-y-operacion.md#flujo-uso-y-costo)). El render no paga a nadie: es CPU de la máquina.

## 11. Lecciones de este despliegue

Lo que falló al desplegar en AWS y qué quedó en el repo para que no vuelva a pasar.

| Qué pasó | Por qué | Qué quedó |
|---|---|---|
| **El certificado no salía** | DuckDNS apuntaba a la IP anterior de la máquina. Let's Encrypt valida entrando al dominio: si el nombre va a otra IP, falla | El instalador compara la IP pública con la del dominio y avisa antes de levantar. La Elastic IP evita que cambie. Los volúmenes de Caddy evitan pedir certificados de más (hay un límite por semana) |
| **Keys pegadas con basura** | Algunas terminales envuelven lo pegado con `\e[200~` y `\e[201~` (*bracketed paste*), y otras pasan las líneas siguientes como si fueran la key | `limpiar` en el instalador saca esas marcas, retornos de carro y espacios. El runbook separa los bloques para pegar de a uno |
| **Git: «dubious ownership»** | El repo se había clonado con otro usuario (con `sudo`): git se niega a trabajar en una carpeta de otro dueño | El instalador pasa el repo al usuario actual con `chown` si encuentra archivos ajenos |
| **Docker: permiso denegado** | El usuario se agrega al grupo `docker`, pero la sesión de SSH abierta no lo toma hasta volver a entrar | El instalador usa `sudo docker` si hace falta y agrega el usuario al grupo. El runbook pide salir y volver a entrar |
| **Moderación: 429** | El plan gratis de OpenAI deja 3 pedidos de moderación por minuto, y un video de 23 minutos ya son 3 bloques | El chequeo espera lo que dice el proveedor y reintenta el mismo bloque; `MODERATION_MAX_RPM=3` espacia los pedidos ([ia/03](../ia/03-transcripcion-moderacion-seleccion.md)) |
| **Gemini: sin cupo** | El plan gratis de AI Studio da unos 20 pedidos por día por modelo | Un modelo de respaldo con otro cupo (`AI_FALLBACK_LLM_MODEL`) y la recomendación de activar la facturación antes de la demo ([runbook, paso 5](../runbooks/demo-en-la-nube.md#5-las-variables)) |
| **El render era lento en 2 vCPU** | Python arma cada cuadro en un solo núcleo, y componía subtítulos y marca de agua sobre el cuadro entero | PR #235: composición solo donde cambia el cuadro, con el mismo video byte por byte, y encode `veryfast` con CRF 20. Ver abajo |

**Cómo se midió el render.** Un clip de 30 s con subtítulos, por el camino de producción, fijado a 2 CPU, en segundos de CPU ([runbook](../runbooks/demo-en-la-nube.md#que-los-clips-salgan-más-rápido), [ia/06](../ia/06-render-caras-y-hablante.md#cuánto-tarda-un-render)):

| Clip | Antes | Ahora |
|---|---|---|
| 720p, sin marca de agua | 45 | 28 |
| 1080p, sin marca de agua | 66 | 31 |
| 1080p, con marca de agua | 96 | 31 |

La calidad del encode nuevo se comparó por SSIM y PSNR contra un render sin pérdida. **No se midió en una m7i-flex.large**: se midió en otra máquina, fijando 2 CPU.

La lección general: los límites de los planes gratis y los detalles de la terminal no aparecen en un ensayo local. Hay que ensayar en la máquina de verdad, el día anterior.

## 12. Diferencias entre los documentos y el código

Encontradas al escribir este documento. Ninguna se corrigió acá. «En arreglo» quiere decir que otra PR de documentación la está corrigiendo; «abierta», que nadie la tomó todavía.

| Qué | Dónde | Estado |
|---|---|---|
| El runbook recomienda la región us-east-1 y da precios de esa región; la máquina está en us-east-2 | [runbook, sección 0](../runbooks/demo-en-la-nube.md#0-lo-que-tenés-que-decidir-antes) | En arreglo |
| El runbook dice «ensayado en una sandbox y no en AWS» y lista «todo lo de AWS» como sin verificar. Ya se desplegó en AWS: esa sección quedó vieja | [runbook, «Qué se verificó y qué no»](../runbooks/demo-en-la-nube.md#qué-se-verificó-y-qué-no) | En arreglo |
| El instalador no escribe `MODERATION_MAX_RPM` ni `AI_CAPACITY_ENABLED`: con una key gratis de OpenAI, la demo depende de la espera después del 429 | [`instalar.sh`](../../docker/cloud/instalar.sh), [`back/.env.example`](../../back/.env.example) | En arreglo |
| La ADR-006 sigue en estado `proposed` y habla de un VPS genérico; la demo corre en EC2 | [ADR-006](../adrs/006-deployment-strategy.md) | En arreglo |
| En `docker-compose.yml`, el comentario «SERVICE 4: IA Worker (Heavy)» quedó arriba de `beat`, no de `worker` | [`docker-compose.yml`](../../docker-compose.yml) | En arreglo |
| En `settings/prod.py`, la redirección a HTTPS y las cookies seguras están comentadas. La PR #156 las activa por variable | [`settings/prod.py`](../../back/backend/settings/prod.py) | Abierta |
| Solo `db`, `redis` y `web` tienen healthcheck; `worker`, `beat`, `front`, `proxy` y `caddy`, no. Ningún contenedor tiene tope de memoria | [`docker-compose.demo.yml`](../../docker-compose.demo.yml), [`docker-compose.cloud.yml`](../../docker-compose.cloud.yml) | Abierta |

## Referencias

- [Runbook de la demo en la nube](../runbooks/demo-en-la-nube.md) y [runbook de la demo local](../runbooks/demo.md).
- [IA en OneCreator](../ia/README.md), en especial [07: capacidad, costos y operación](../ia/07-capacidad-costos-y-operacion.md).
- ADRs: [001 (LLM)](../adrs/001-llm-provider-selection.md), [003 (render)](../adrs/003-rendering-stack.md), [004 (R2)](../adrs/004-cloudflare-r2-storage.md), [006 (despliegue)](../adrs/006-deployment-strategy.md), [007 (CI)](../adrs/007-ci-github-actions.md), [008 (Groq)](../adrs/008-groq-whisper-migration.md), [012 (capacidad)](../adrs/012-model-profiles-and-capacity.md).
- [The Twelve-Factor App](https://12factor.net/es/) y [AWS Well-Architected Framework](https://docs.aws.amazon.com/wellarchitected/latest/framework/welcome.html).
