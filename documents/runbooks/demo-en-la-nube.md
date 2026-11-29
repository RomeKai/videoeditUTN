# Runbook: la demo en la nube

> **Para:** quien prepara la máquina de la demo y la presenta.
> **Ensayado:** 2026-11-29, en una sandbox y no en AWS: los tres archivos de compose con Caddy, HTTPS con la CA propia de Caddy (`localhost`), 2 CPU y 8 GB. Qué se probó y qué no está en [la última sección](#qué-se-verificó-y-qué-no).
> **Qué levanta:** la [demo híbrida](demo.md) entera (Postgres, Valkey, Django, worker, beat, la web y el nginx) en una sola máquina de AWS, con **Caddy** adelante: HTTPS con un certificado de verdad y un usuario y una contraseña para entrar. Queda en **https://&lt;tu dominio&gt;**, y entra cualquiera que tenga el link y esa contraseña.
> **Cuánto tarda:** una hora la primera vez, con la consola de AWS. El build de las imágenes tarda unos 10 minutos.
> **La arquitectura y el porqué de cada pieza:** [Arquitectura cloud](../cloud/arquitectura-cloud.md).

Es la misma demo de [demo.md](demo.md): lo que es real y lo que es mock, el recorrido y los consejos para presentar valen igual. Este runbook solo cambia **dónde corre**, con tres diferencias: Redes y Publicar pueden ser **reales** si le das al instalador una key de Ayrshare ([Redes y Publicar de verdad](#redes-y-publicar-de-verdad)), la cuenta puede quedar sin los datos de ejemplo ([Una cuenta sin ejemplos](#una-cuenta-sin-ejemplos)), y la web no muestra el botón del matraz. Por qué hace falta HTTPS: los mocks de la web son un service worker, y el navegador solo los arranca en `localhost` o con HTTPS.

**Sigue sin ser producción.** Corre con `runserver`, `DEBUG=True` y una cuenta cuyo email y contraseña están en el repo, que es público. Por eso Caddy pide un usuario y una contraseña antes de abrir la web, la API solo atiende a un navegador que ya los pasó, y **la máquina se apaga después de la demo** ([sección 10](#10-después-de-la-demo-apagar-y-qué-cuesta)).

## 0. Lo que tenés que decidir antes

| Qué | Recomendado | La otra opción |
|---|---|---|
| Región de AWS | **us-east-1** (Norte de Virginia): la más barata | **sa-east-1** (São Paulo): más cerca de Argentina, la web responde un poco más rápido, pero la máquina cuesta alrededor de 1,6 veces más |
| Dominio | Uno tuyo, con un subdominio como `demo.tudominio.com` | Sin dominio propio, uno gratis de **DuckDNS** (`algo.duckdns.org`) |
| Quién entra | Vos y a quien le pases el link, el usuario y la contraseña | — |

Todos entran a la web con **la misma cuenta de la demo** y ven y cambian los mismos datos: lo que alguien aprueba o renderiza lo ven todos, y gasta tokens del saldo de la demo (y tus keys de IA, si crea un proyecto). Nadie tiene que tocar «Cerrar sesión en todos los dispositivos» ni cambiar la contraseña: cierra la sesión de todos, también la tuya.

## 1. La máquina en AWS

En [la consola de AWS](https://console.aws.amazon.com):

1. Arriba a la derecha, elegí la región: **US East (N. Virginia) us-east-1** (o la que decidiste). Todo lo que sigue se hace en esa región.
2. Buscá **EC2** → **Instances** → **Launch instances**.
   - **Name:** `onecreator-demo`.
   - **Application and OS Images:** **Ubuntu** → **Ubuntu Server 24.04 LTS (HVM), SSD Volume Type**, arquitectura **64-bit (x86)**.
   - **Instance type:** **m7i-flex.large** (2 vCPU, 8 GiB). Si la cuenta está en el plan gratuito nuevo de AWS, aparece como *Free tier eligible* y se paga con los créditos. Si no, cuesta unos US$0,10 por hora en us-east-1.
   - **Key pair (login):** **Create new key pair** → nombre `onecreator-demo`, tipo **ED25519**, formato **.pem** → **Create key pair**. Se baja `onecreator-demo.pem`: guardalo, sin él no entrás a la máquina.
   - **Network settings:** dejá **Create security group** y marcá:
     - **Allow SSH traffic from** → **My IP**;
     - **Allow HTTPS traffic from the internet**;
     - **Allow HTTP traffic from the internet** (Caddy lo usa para sacar el certificado y para pasar de `http` a `https`).
   - **Configure storage:** **30 GiB**, **gp3**.
   - **Launch instance**.
3. Una IP fija (Elastic IP), para que no cambie si apagás y prendés la máquina: **EC2** → **Network & Security** → **Elastic IPs** → **Allocate Elastic IP address** → **Allocate**. Seleccionala → **Actions** → **Associate Elastic IP address** → **Instance:** `onecreator-demo` → **Associate**. Anotá la IP: en el resto del runbook es `<IP>`.

## 2. El dominio

El certificado sale para un nombre, no para una IP. Elegí una de las dos:

- **Tu dominio.** En el panel de DNS de tu dominio, un registro **A**: nombre `demo` (o el que quieras), valor `<IP>`, TTL 300. Tu dominio queda `demo.tudominio.com`.
- **DuckDNS, gratis.** Entrá a [duckdns.org](https://www.duckdns.org) con tu cuenta de Google o de GitHub. En **sub domain** escribí un nombre (por ejemplo `onecreator-demo`) → **add domain**. En **current ip** de esa fila poné `<IP>` → **update ip**. Tu dominio queda `onecreator-demo.duckdns.org`.

No uses `sslip.io` ni `nip.io`: comparten el límite de certificados de Let's Encrypt con todos sus usuarios y suelen estar al tope. DuckDNS no tiene ese problema.

Comprobá que el nombre ya apunta a la máquina (anda igual en Windows, macOS y Linux):

```bash
nslookup <tu dominio>
```

Tiene que responder `<IP>`. Con DuckDNS es al momento; con tu dominio puede tardar unos minutos. **No sigas al paso 6 hasta que responda bien:** Caddy pide el certificado apenas arranca.

## 3. Entrar a la máquina e instalar Docker

Desde tu computadora, en la carpeta donde quedó el `.pem`:

```bash
# macOS o Linux
chmod 400 onecreator-demo.pem
ssh -i onecreator-demo.pem ubuntu@<IP>
```

```powershell
# Windows (PowerShell). icacls deja el archivo solo para tu usuario, como pide ssh.
icacls .\onecreator-demo.pem /inheritance:r /grant:r "$($env:USERNAME):(R)"
ssh -i .\onecreator-demo.pem ubuntu@<IP>
```

La primera vez pregunta si confiás en la máquina: `yes`. Ya en la máquina:

```bash
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker ubuntu
exit
```

Volvé a entrar con el mismo `ssh` (así toma el grupo `docker`) y comprobá:

```bash
docker compose version      # 2.24 o más nuevo (las 5.x también sirven)
docker run --rm hello-world # "Hello from Docker!"
```

El script de Docker deja el servicio prendido al arrancar: si la máquina se reinicia, Docker vuelve solo, y con él la demo.

## 4. El código

> **Atajo:** los pasos 4 a 7 los hace solo [`docker/cloud/instalar.sh`](../../docker/cloud/instalar.sh). En la máquina, con Docker ya instalado:
>
> ```bash
> curl -fsSL https://raw.githubusercontent.com/RomeKai/videoeditUTN/dev/docker/cloud/instalar.sh -o ~/instalar.sh && bash ~/instalar.sh <tu dominio> <tu email>
> ```
>
> Pide las tres keys de IA de a una (o las toma de un `keys.env` subido con `scp`), limpia lo que algunas terminales agregan al pegar, prueba cada key contra su proveedor, inventa la contraseña de la web y la muestra al final (queda en `~/demo-clave-web.txt`), levanta todo, siembra la demo y comprueba el HTTPS. Correrlo de nuevo actualiza a la última versión de `dev` y conserva las keys y las contraseñas.
>
> También pregunta por una `AYRSHARE_API_KEY`, que es opcional: con ella Redes y Publicar son reales (Enter solo la saltea). Opciones: `--sin-redes`, `--sin-ejemplos` y `--con-ejemplos`. Están en [Redes y Publicar de verdad](#redes-y-publicar-de-verdad) y [Una cuenta sin ejemplos](#una-cuenta-sin-ejemplos).
>
> Elige solo cuántos procesos tiene el worker según la máquina (`--workers=N` lo fija a mano) y deja el encode rápido del render. Está en [Que los clips salgan más rápido](#que-los-clips-salgan-más-rápido).
>
> **Bajalo de nuevo cada vez** (el `curl` de arriba): el instalador actualiza el repo, pero el que corre es la copia de `~/instalar.sh`, y una copia vieja no conoce las opciones nuevas.


```bash
git clone https://github.com/RomeKai/videoeditUTN.git
cd videoeditUTN
git checkout dev
echo "alias demo='docker compose -f docker-compose.yml -f docker-compose.demo.yml -f docker-compose.cloud.yml'" >> ~/.bashrc
source ~/.bashrc
```

`demo` es el mismo alias de [demo.md](demo.md), con un archivo más: `docker-compose.cloud.yml` (Caddy, HTTPS, reinicio automático). **Corré siempre `demo` desde `~/videoeditUTN`.**

## 5. Las variables

Son dos archivos, y ninguno se sube al repo (están en `.gitignore`):

- `back/.env`: las keys de IA y la configuración de Django, como en la demo local.
- `.env` en la raíz del repo: el dominio, la contraseña de la web y la de la base. Docker Compose lo lee solo para completar los archivos de compose.

### `back/.env`

Son dos bloques, y van **de a uno**. Pegá el primero entero: la terminal se tiene que frenar y mostrar `GEMINI_API_KEY:`. Pegá cada key y Enter; no se ven mientras las escribís y no quedan en el historial. Si la terminal no se frena ahí, o aparece un error de `sed`, volvé a pegar el primer bloque: empieza de cero.

Van separados porque hay terminales (la consola vieja de Windows, la consola web de AWS) que, al pegar varias líneas, le pasan a `read` las líneas que siguen como si fueran la key.

```bash
cd ~/videoeditUTN
cp back/.env.example back/.env
set_env() { sed -i "s|^$1=.*|$1=$2|" back/.env; grep -q "^$1=" back/.env || echo "$1=$2" >> back/.env; }
set_env SECRET_KEY "$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')"
set_env AI_CORE_V2_ENABLED True
set_env TRANSCRIPTION_BACKEND groq
set_env AI_DEFAULT_LLM_MODEL gemini/gemini-3.5-flash-lite
set_env AI_FALLBACK_LLM_MODEL gemini/gemini-3.1-flash-lite
set_env AI_TRANSCRIPTION_LANGUAGE es
set_env USE_R2 False
set_env MAINTENANCE_MODE False
set_env RENDER_FFMPEG_PRESET veryfast
set_env RENDER_FFMPEG_CRF 20
for k in GEMINI_API_KEY GROQ_API_KEY OPENAI_API_KEY; do read -rsp "$k: " v; echo; set_env "$k" "$v"; done
```

Después, el segundo: deja el archivo solo para tu usuario y comprueba que las tres keys quedaron, sin mostrarlas.

```bash
cd ~/videoeditUTN
chmod 600 back/.env
for k in GEMINI_API_KEY GROQ_API_KEY OPENAI_API_KEY; do grep -qE "^$k=(your-|gsk-your|sk-your|$)" back/.env && echo "$k: FALTA" || echo "$k: ok"; done
grep -E '^(AI_CORE_V2_ENABLED|TRANSCRIPTION_BACKEND|AI_DEFAULT_LLM_MODEL|AI_FALLBACK_LLM_MODEL|AI_TRANSCRIPTION_LANGUAGE|USE_R2|MAINTENANCE_MODE|RENDER_FFMPEG_PRESET|RENDER_FFMPEG_CRF)=' back/.env
```

Las tres tienen que decir `ok`. Si alguna dice `FALTA`, volvé a pegar el primer bloque.

Qué queda y por qué:

| Variable | Valor | Por qué |
|---|---|---|
| `SECRET_KEY` | Una nueva, al azar | La del ejemplo es pública y firma las sesiones |
| `AI_CORE_V2_ENABLED` y `TRANSCRIPTION_BACKEND` | `True` y `groq` | Transcribe Groq, en segundos, y el worker no carga Whisper local (ni ocupa su memoria). Whisper local en 2 vCPU sería más lento que en la demo local, donde ya tarda 5 a 7 minutos por cada 10 de video |
| `AI_DEFAULT_LLM_MODEL` | `gemini/gemini-3.5-flash-lite` | El único Gemini que respondió siempre en la prueba de modelos del 2026-11-29 (18 de 18, 2 a 4 s para 23 min de video). `gemini-3.8-flash` estaba saturado o sin cupo |
| `AI_FALLBACK_LLM_MODEL` | `gemini/gemini-3.1-flash-lite` | Otro cupo de Gemini, misma calidad, títulos en castellano. Responde si el principal da 429 (sin cupo) o 503. **Con la key en el plan gratis de AI Studio cada modelo tiene unos 20 pedidos por día** (selección, «Describir con IA» y cada texto de publicación son un pedido cada uno): activá la facturación del proyecto (Tier 1) antes de la demo |
| `AI_TRANSCRIPTION_LANGUAGE` | `es` | La demo fija el castellano; vacío = detecta el idioma. El instalador lo escribe siempre |
| `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENAI_API_KEY` | Las tuyas | Elegir los clips, transcribir y moderar. Sin la de OpenAI todo proyecto nuevo termina en error (la moderación falla cerrado) |
| `USE_R2` | `False` | Los archivos quedan en el disco de la máquina y los sirve el nginx |
| `RENDER_FFMPEG_PRESET` y `RENDER_FFMPEG_CRF` | `veryfast` y `20` | El encode del render con menos de la mitad de CPU y una calidad medida igual o apenas mayor que la del código (`medium` y 23), en un archivo un 30 % más grande ([Que los clips salgan más rápido](#que-los-clips-salgan-más-rápido)). El instalador los escribe si no hay un preset puesto a mano |
| `AYRSHARE_*` y el resto | Como vienen | Redes y publicaciones son mocks en la demo híbrida. Para que sean reales, usá el instalador: [Redes y Publicar de verdad](#redes-y-publicar-de-verdad) |

### `.env` de la raíz

También son dos bloques, de a uno. En el primero, cambiá `DOMINIO` y `EMAIL` por los tuyos y pegalo: se frena y pide la contraseña que vas a usar para entrar a la web (se la vas a pasar a quien mire la demo). Escribila y Enter.

```bash
cd ~/videoeditUTN
DOMINIO=onecreator-demo.duckdns.org
EMAIL=vos@ejemplo.com
read -rsp 'Contraseña para entrar a la web: ' CLAVE; echo
```

Después, el segundo. `--bcrypt-cost 10` hace que cada intento con una contraseña mala cueste milisegundos y no un segundo de CPU: con el valor por defecto, unos pocos intentos por segundo desde internet ocupan los 2 vCPU.

```bash
cd ~/videoeditUTN
HASH=$(printf '%s' "$CLAVE" | docker run --rm -i caddy:2.11.8 caddy hash-password --bcrypt-cost 10)
cat > .env <<EOF
CLOUD_DOMAIN=$DOMINIO
DEMO_PUBLIC_URL=https://$DOMINIO
ACME_EMAIL=$EMAIL
BASIC_AUTH_USER=demo
BASIC_AUTH_HASH='$HASH'
BASIC_AUTH_COOKIE_TOKEN=$(openssl rand -hex 24)
POSTGRES_PASSWORD=$(openssl rand -hex 24)
EOF
unset CLAVE
chmod 600 .env
demo config --quiet && echo "compose OK"
```

Tiene que decir `compose OK` **sin** ningún aviso `The "..." variable is not set`. Ese aviso quiere decir que a `BASIC_AUTH_HASH` le faltan las comillas simples: el hash tiene `$` y, sin ellas, Docker Compose los lee como variables y lo corta.

| Variable | Qué es |
|---|---|
| `CLOUD_DOMAIN` | El dominio del paso 2, sin `https://` |
| `DEMO_PUBLIC_URL` | `https://` y el mismo dominio. Queda fijo en el build de la web: si cambia, `demo up -d --build` |
| `ACME_EMAIL` | Tu email, para el certificado. Con él, Caddy puede pasar de Let's Encrypt a ZeroSSL si el primero falla |
| `BASIC_AUTH_USER` y `BASIC_AUTH_HASH` | El usuario (`demo`) y el hash de la contraseña de la web. La contraseña no queda escrita en ningún lado: anotala vos |
| `BASIC_AUTH_COOKIE_TOKEN` | Al azar. La API no puede pedir usuario y contraseña (la web ya manda su propio `Authorization` en cada pedido): pide una cookie con este valor, que Caddy le da al navegador cuando pasa el usuario y la contraseña |
| `POSTGRES_PASSWORD` | Al azar. **Antes del primer `up`**: la base se crea con ella y no la cambia después |
| `DEMO_WORKER_CONCURRENCY` | Opcional: cuántos procesos tiene el worker (sin la línea, 2). El instalador la escribe siempre, calculada para la máquina, y conserva un número puesto a mano ([Que los clips salgan más rápido](#que-los-clips-salgan-más-rápido)) |

## 6. Levantar y sembrar

```bash
cd ~/videoeditUTN
demo up -d --build        # la primera vez, unos 10 minutos
demo ps                   # web "healthy" y caddy "Up"
demo exec web python manage.py seed_demo --with-projects
```

`seed_demo` imprime la cuenta de la demo al final: usuario `demo@onecreator.local`, contraseña `OneCreator-Demo-2026`. Todo lo demás de la siembra (los dos proyectos `[DEMO]`, el plan, el saldo, la campana) es igual que en [demo.md](demo.md#2-levantar-y-sembrar).

Cuánto tarda, medido en el ensayo con 2 CPU y 8 GB: la imagen del backend, **5 min 10 s** (casi todo es bajar e instalar PyTorch y las librerías de IA); la de la web, **2 min**; el `up`, 35 s; `seed_demo`, 50 s. Contá **10 minutos** la primera vez, con las imágenes de Postgres, Valkey, nginx y Caddy. Las veces siguientes reusa lo que no cambió y tarda menos. Ocupa unos 16 GB del disco: 8 de imágenes y 8 de lo que guarda el build para la próxima vez.

## 7. Comprobar

Desde la máquina (o desde tu computadora):

```bash
curl -sI https://<tu dominio>/ | head -1                                       # HTTP/2 401: pide usuario y contraseña
curl -s -o /dev/null -w '%{http_code}\n' https://<tu dominio>/api/v1/status/   # 401: la API sin la cookie de la web
```

Si `curl` se queja del certificado, todavía no salió: mirá [si algo falla](#9-si-algo-falla).

En Chrome, en una ventana nueva:

1. Abrí `https://<tu dominio>`. El candado tiene que estar cerrado, sin avisos.
2. Chrome pide usuario y contraseña: `demo` y la contraseña del paso 5.
3. Iniciá sesión con `demo@onecreator.local` y `OneCreator-Demo-2026`. Entra a **Proyectos**, con los dos `[DEMO]`.
4. Abrí el proyecto con clips listos → **Clips** → reproducí uno. Se tiene que ver.
5. Abrí **Publicaciones** (barra superior). Carga la lista (es un mock): los mocks andan. Con redes reales la lista sale del backend y empieza vacía: está bien.

Si las cinco cosas andan, la máquina está lista. Seguí con [antes de la presentación](demo.md#5-antes-de-la-presentación) de demo.md, en esta máquina: procesar de verdad el video de prueba, conectar una red en el Chrome de la presentación y hacer el recorrido una vez.

## 8. Durante la demo

| Para | Comando |
|---|---|
| Ver si está todo arriba | `demo ps` |
| El certificado y los pedidos que rechaza Caddy | `demo logs caddy --tail 50` |
| Django (errores, migraciones) | `demo logs web --tail 50` |
| El worker (procesar, render, los emails de la consola) | `demo logs worker --tail 50` |
| Actualizar después de un cambio en `dev` | Mejor, el instalador de nuevo. A mano: `git pull && demo up -d --build && demo up -d --force-recreate --no-deps caddy proxy`. El último paso hace falta: Caddy y el nginx leen su configuración una sola vez, al arrancar, y `up` no los vuelve a crear solo |
| Resembrar (por ejemplo, después de aprobar el proyecto de ejemplo) | `demo exec web python manage.py seed_demo --reset-projects` |
| Sacar los proyectos `[DEMO]` y las notificaciones de ejemplo | `demo exec web python manage.py seed_demo --clear-examples` |
| Una publicación que no sale (con redes reales) | `demo logs worker --tail 50` y Publicaciones, que muestra el motivo |
| Memoria y CPU de cada servicio | `docker stats --no-stream` |

Si la máquina se reinicia (o la apagás y la prendés), todo vuelve solo en uno o dos minutos: cada servicio tiene `restart: unless-stopped`. Comprobalo con `demo ps`.

El worker corre 2 procesos en la máquina de 2 vCPU (el instalador elige cuántos: [Que los clips salgan más rápido](#que-los-clips-salgan-más-rápido)), así un render no espera a que termine el análisis de otro video. Si muere por memoria (`demo logs worker` muestra `Killed` o `exited with code 137`), bajalo a uno: `bash ~/instalar.sh <tu dominio> <tu email> --workers=1`, o sin reconstruir, `DEMO_WORKER_CONCURRENCY=1 demo up -d worker` (vale hasta el próximo `up`).

## 9. Si algo falla

| Qué se ve | Qué pasa | Qué hacer |
|---|---|---|
| El navegador avisa que **la conexión no es privada**, o `curl` falla con un error de SSL | Caddy no consiguió el certificado. Casi siempre: el dominio todavía no apunta a `<IP>`, o el puerto 80 o el 443 está cerrado | `nslookup <tu dominio>` tiene que dar `<IP>`. En el security group, 80 y 443 abiertos a `0.0.0.0/0`. Mirá `demo logs caddy --tail 50` (busca `challenge` o `error`). Arreglado eso, `demo restart caddy` |
| `ssh` se queda esperando y corta por *timeout* | Cambió tu IP (otra red, otro lugar) y el security group solo deja entrar a la anterior | EC2 → Security Groups → el de la máquina → **Edit inbound rules** → en la regla SSH, **My IP** → **Save rules** |
| La web queda en blanco o cargando, y la consola de Chrome dice «No se pudo iniciar la API simulada (MSW)» | El service worker de los mocks no arrancó | Abrí siempre `https://<tu dominio>`, nunca la IP ni `http://`. Recargá con Ctrl+Shift+R. Si sigue: DevTools → Application → Service workers → **Unregister**, y recargá |
| Videos o miniaturas que no cargan, y la consola dice *Mixed Content* | Django armó las URLs con `http://` | `DEMO_PUBLIC_URL` tiene que empezar con `https://` (en el `.env` de la raíz) y `docker-compose.cloud.yml` tiene que estar en el alias. Después, `demo up -d --build` |
| «Tu sesión venció» apenas entrás, o la API responde «Entrá primero a la web…» | Ese navegador no tiene la cookie que deja el usuario y la contraseña de Caddy (por ejemplo, la página se abrió desde la caché) | Abrí `https://<tu dominio>/` y recargá: Chrome vuelve a pedir el usuario y la contraseña, o los manda solo |
| **413** al subir un video | El archivo pesa más de 2 GB: el tope de la demo (el nginx). Caddy no pone tope | Usá un video más liviano |
| `demo config` avisa `The "..." variable is not set` | A `BASIC_AUTH_HASH` le faltan las comillas simples | Volvé a generar el `.env` de la raíz (paso 5) |
| `web` no llega a «healthy» y `demo logs web` dice `password authentication failed` | Cambiaste `POSTGRES_PASSWORD` después del primer `up`: la base sigue con la primera | Volvé a poner la anterior, o `demo down -v` (borra la base) y `demo up -d` y `seed_demo` de nuevo |
| `no space left on device` | Se llenó el disco de 30 GB (las imágenes y lo que guarda el build ocupan unos 16) | `df -h /`. `docker builder prune -af` libera lo que guardó el build (el próximo `--build` tarda como el primero) |
| Con redes reales, `/ajustes/redes` dice «No pudimos leer las redes conectadas» o conectar falla | Ayrshare rechazó la key o no responde | `demo logs web --tail 50` (busca `social.request_failed`). Con una key mala: corré el instalador de nuevo y pegá la buena, o `--sin-redes` para volver a los mocks |
| Conectar una red responde que no queda lugar para más perfiles | Ya hay 2 perfiles creados desde esta máquina (`SOCIAL_MAX_PROFILES=2`), o tu plan de Ayrshare no tiene más lugares | Borrá el perfil que sobra en el admin de Django (Integrations › Perfiles de redes) y en el panel de Ayrshare |
| Una ruta con `..`, o con mayúsculas en `/api`, `/media`, `/static` o `/admin`, responde 400 o 404 | Caddy la rechaza a propósito: esas variantes esquivaban el usuario y la contraseña | Usá la ruta tal cual, en minúsculas |
| Un proyecto queda en error, no sale de «Procesando», o falla el pago | Igual que en la demo local | [demo.md, si algo falla](demo.md#6-si-algo-falla) |

## Redes y Publicar de verdad

Por defecto, Redes y Publicar son mocks, como en la demo local. El instalador los puede dejar **reales**: la web manda al backend todo lo de redes y publicaciones, el backend habla con Ayrshare con tu key, y **lo que se publique sale a la red**.

**Prenderlo.** Bajá el instalador de nuevo (cambió) y corrélo. Hay dos formas de darle la key:

```bash
curl -fsSL https://raw.githubusercontent.com/RomeKai/videoeditUTN/dev/docker/cloud/instalar.sh -o ~/instalar.sh
bash ~/instalar.sh <tu dominio> <tu email>
```

- Cuando pregunta por `AYRSHARE_API_KEY`, pegala y Enter (no se ve). Enter solo la saltea y todo queda en mocks.
- O subila antes en un archivo: en `~/keys.env`, una línea `AYRSHARE_API_KEY=...`. El instalador la toma y borra el archivo.

Qué hace con la key:

| Dónde | Qué deja | Por qué |
|---|---|---|
| `back/.env` | `AYRSHARE_API_KEY` y `SOCIAL_PROVIDER=ayrshare` | El backend y el worker hablan con Ayrshare |
| `back/.env` | `SOCIAL_PROFILE_TITLE_PREFIX=onecreator-nube` | Los perfiles en Ayrshare se llaman `<prefijo>-<id del workspace>`: con un prefijo propio no chocan con los de otro entorno que use la misma cuenta. Si ya había otro prefijo puesto a mano, lo conserva |
| `back/.env` | `SOCIAL_MAX_PROFILES=2` | Cada perfil es un lugar pago de tu cuenta de Ayrshare. En la demo, cualquiera que entre puede crear un workspace y pasarlo a un plan pago sin pagar (el checkout es de prueba) y conectar una red: con este tope, a lo sumo se crean 2 perfiles. Si ya había otro tope puesto a mano, lo conserva |
| `back/.env` | `SOCIAL_TIKTOK_PRIVACY_LEVELS=SELF_ONLY` | Las privacidades de TikTok que el backend ofrece y acepta (separadas por comas; vacío = todas). En la demo, solo «Solo yo»: no se puede publicar en público en TikTok por error. `--tiktok-publico` la saca (todas las privacidades) y queda recordado en `DEMO_TIKTOK_PUBLICO=1` del `.env` de la raíz; `--tiktok-privado` la vuelve a poner. `--sin-redes` también la saca |
| `back/.env` | Saca `AYRSHARE_BASE_URL` si estaba | Si quedó de un ensayo, apuntaría a un doble de Ayrshare |
| `.env` de la raíz | `DEMO_API_REAL` = la lista por defecto de `docker-compose.demo.yml` + `social` | La web manda Redes y Publicar al backend. Reconstruye la web (`up -d --build`) |

Antes de escribirla, prueba la key contra Ayrshare (`GET /user`: solo lee la cuenta, no crea perfiles ni publica). Si Ayrshare la rechaza, te la vuelve a pedir; Enter solo deja todo en mocks. Una key que ya estaba guardada y hoy no se pudo probar (Ayrshare no respondió, o respondió algo que no es un rechazo) se conserva, con un aviso: solo un 401 o un 403 la sacan. Una key con un signo `$` no se acepta: no lo llevan, y Docker Compose lo leería como una variable. En `keys.env` las líneas pueden ser `NOMBRE=valor`, con o sin `export` y comillas.

La key queda en `back/.env`: **las corridas siguientes del instalador siguen con redes reales**, sin volver a pedirla. Al final el instalador dice en qué quedó: «REDES Y PUBLICAR SON REALES» o «Redes y Publicar son mocks».

**Apagarlo.** `bash ~/instalar.sh <tu dominio> <tu email> --sin-redes`: saca la key de `back/.env`, saca `DEMO_API_REAL` y reconstruye la web. Redes y Publicar vuelven a los mocks. Las redes que conectaste siguen conectadas en Ayrshare: desconectalas antes en `/ajustes/redes`, o después en el panel de Ayrshare.

**El riesgo: publica de verdad.**

- Conectá una **cuenta de prueba**, no la de un cliente ni la tuya personal. Todos los que entran a la demo usan la misma cuenta de OneCreator y pueden publicar en la red que dejaste conectada.
- **TikTok: solo en privado, salvo que pidas otra cosa.** Para poder publicar en público, corré el instalador con `--tiktok-publico` (las corridas siguientes lo recuerdan; `--tiktok-privado` vuelve a «Solo yo»). Sin esa opción, el instalador deja `SOCIAL_TIKTOK_PRIVACY_LEVELS=SELF_ONLY`: en «Quién puede ver este video» el panel ofrece nada más que «Solo yo», y el backend rechaza cualquier otra. Hay que elegirla igual (TikTok exige que la elija la persona; el panel no trae ninguna elegida). Con «Solo yo» no se puede marcar contenido de marca. Si el panel muestra más opciones, el backend de esa versión todavía no lee la variable: elegí «Solo yo».
- Instagram y YouTube no tienen esa opción en el panel: lo que publiques ahí queda público.
- «Programar» también publica de verdad, a la hora elegida, aunque nadie esté mirando. Antes de apagar la máquina, mirá en Publicaciones que no quede nada programado.
- Conectar la primera red crea un perfil en tu cuenta de Ayrshare (`onecreator-nube-<id>`), que ocupa uno de los lugares de tu plan. Si borrás la base (`demo down -v`) o terminás la máquina, ese perfil queda en Ayrshare: borralo en su panel.

**Qué tiene que andar para que salga una publicación.**

- La cuenta de la demo puede conectar: Pro de cortesía incluye conectar redes, y `seed_demo` deja su email verificado.
- Ayrshare baja el clip de `https://<tu dominio>/media/videos/<usuario>/<proyecto>/<archivo>.mp4` (o `/media/demo/clips/clip-<n>.mp4` para los de ejemplo). Son las únicas rutas de `/media/` que no piden nada: Caddy las deja pasar y el nginx sirve el archivo. El resto de `/media/` pide la cookie de la web ([el riesgo](#10-después-de-la-demo-apagar-y-qué-cuesta)). La dirección sale de `DEMO_PUBLIC_URL`: tiene que ser el dominio público, con `https://`. Si una publicación falla porque el proveedor no pudo bajar el video, probá esa dirección con `curl -I` desde otra máquina: tiene que dar 200.
- El worker y el beat tienen que estar arriba (`demo ps`): «Publicar ahora» sale en segundos; si el pedido se pierde, el beat lo encola dentro de los 5 minutos.
- El clip tiene que estar renderizado. Los dos clips `[DEMO]` sirven para probar: son un patrón de colores de 20 segundos.

**Probalo el día anterior**, una vez: conectá TikTok, publicá un clip con «Solo yo» y esperá a que Publicaciones diga «Publicado». TikTok puede tardar unos minutos en procesarlo. Si falla, Publicaciones muestra el motivo; el detalle está en `demo logs worker --tail 50` y en el [runbook de redes](redes-sociales-prueba.md).

## Una cuenta sin ejemplos

`bash ~/instalar.sh <tu dominio> <tu email> --sin-ejemplos` deja la cuenta de la demo sin los dos proyectos `[DEMO]` ni las notificaciones de ejemplo (corre `seed_demo --clear-examples`). Tus proyectos reales y sus avisos no se tocan. Un `[DEMO]` que alguien aprobó y sigue con tokens reservados, que se está procesando o que tiene una publicación saliendo no se borra: el instalador lo avisa, y se borra desde la web cuando termine (o corriendo esto de nuevo). Las corridas siguientes del instalador la dejan así; `--con-ejemplos` vuelve a crearlos. Sin los ejemplos, Nuevo proyecto no da un tiempo estimado hasta que un proyecto real llegue a la revisión. Las opciones se pueden combinar, por ejemplo `--sin-ejemplos` con la key de Ayrshare.

Sin el instalador: `demo exec web python manage.py seed_demo --clear-examples`.

## Que los clips salgan más rápido

Un render usa CPU todo el tiempo: decodifica la fuente, arma cada cuadro y lo codifica. En la máquina de 2 vCPU el worker corre 2 procesos, y cada proceso renderiza un clip a la vez: con 4 clips en la cola, dos esperan.

**Lo que ya hace el instalador** (correlo de nuevo para tomarlo: `bash ~/instalar.sh <tu dominio> <tu email>`, con el `curl` del [atajo](#4-el-código) antes):

| Qué | Cómo queda | Para cambiarlo |
|---|---|---|
| El render compone los subtítulos y la marca de agua solo donde van | Siempre, con el código nuevo. El video que sale es el mismo, byte por byte | `RENDER_FAST_COMPOSITE=False` en `back/.env` lo apaga |
| El encode de x264 | `RENDER_FFMPEG_PRESET=veryfast` y `RENDER_FFMPEG_CRF=20` en `back/.env`: la calidad medida es igual o apenas mayor que con `medium` y 23 (lo que usa el código sin esas líneas), con menos de la mitad de CPU en el encoder y un archivo un 30 % más grande | Editá `back/.env` y `demo up -d worker`. Un preset que pongas a mano se conserva en las corridas siguientes |
| Los procesos del worker | `DEMO_WORKER_CONCURRENCY` en el `.env` de la raíz: el menor entre los vCPU y la memoria en GiB dividida 4 (redondeada), entre 1 y 6. En la m7i-flex.large, 2 | `--workers=N` lo fija (se conserva en las corridas siguientes, igual que un número que escribas en el `.env`); `--workers=auto` vuelve al cálculo |

Medido con un clip de 30 s, con subtítulos, en 2 CPU (segundos de CPU; el detalle está en [06](../ia/06-render-caras-y-hablante.md#cuánto-tarda-un-render)):

| Clip | Antes | Ahora |
|---|---|---|
| 720p, plan pago (sin marca de agua) | 45 | 28 |
| 1080p, plan pago | 66 | 31 |
| 1080p, con marca de agua | 96 | 31 |

La cuenta de la demo está en el plan Pro, sin marca de agua: sus clips salen en algo más de la mitad del tiempo que antes en 720p y en la mitad en 1080p. No se midió en una m7i-flex.large: sus 2 vCPU son los dos hilos de un mismo núcleo, y dos renders a la vez rinden menos que el doble de uno.

**Para ir más rápido en la demo**, de lo que más rinde a lo que menos:

1. **Renderizá antes.** Dejá el proyecto que vas a mostrar con sus clips ya renderizados, y en vivo renderizá uno solo, corto. Un render ya hecho no se vuelve a hacer.
2. **Una máquina más grande**, si la cuenta de AWS la deja elegir (el plan gratuito nuevo solo deja los tipos marcados *Free tier eligible*; una cuenta paga nueva tiene un tope de vCPU que se ve en **Service Quotas** → **Amazon EC2** → *Running On-Demand Standard instances*):
   - **m7i-flex.2xlarge** (8 vCPU, 32 GiB): 6 procesos, 6 clips a la vez. **c7i.2xlarge** (8 vCPU, 16 GiB) o **m7i-flex.xlarge** (4 vCPU, 16 GiB): 4. El precio por hora sale en la pantalla al elegirla: más o menos proporcional a los vCPU.
   - La cuenta es de 4 GiB por proceso: un render llega a 1,4 GiB con una fuente de 1080p en 16:9 y a 3,5 GiB con una **4K en 16:9**. Si vas a renderizar fuentes 4K en una máquina grande, bajá los procesos a mano para que cada uno tenga 4 GiB libres de verdad (`--workers=3` en 16 GiB), o el worker muere por memoria (`Killed` en `demo logs worker`).
   - Cómo: EC2 → Instances → `onecreator-demo` → **Instance state** → **Stop instance**; cuando diga *Stopped*, **Actions** → **Instance settings** → **Change instance type** → elegí el tipo → **Change**; **Instance state** → **Start instance**. Con la IP fija del paso 1, el dominio sigue apuntando bien.
   - Entrá por SSH y corré el instalador de nuevo: calcula los procesos para la máquina nueva y lo dice («worker: 4 procesos (8 vCPU y … MiB…»). Sin ese paso el worker sigue con 2.
   - Después de la demo, volvé al tipo de antes con los mismos pasos, o apagala.
3. **720p** en el proyecto de la demo (es el valor por defecto de la pantalla de creación): un clip de 1080p tiene 2,25 veces más píxeles.
4. **Una fuente de 1080p o menos.** Una fuente 4K tarda 2,5 veces más para el mismo clip, porque se decodifica entera. Un link baja la mejor calidad que haya: si el video está en 4K, subí un archivo de 1080p en lugar de pegar el link.
5. **Sin «seguir caras» ni el layout «Quien habla»** en lo que se renderice en vivo: decodifican el clip una vez más para buscar las caras (un tercio más de tiempo).
6. **Clips cortos**: el tiempo es proporcional a la duración.

Para ver cuánto tardó cada render: `demo logs worker | grep 'render_clip_task.*succeeded in'`. Y mientras renderiza, `docker stats --no-stream`: el worker tiene que estar cerca de 100 % por vCPU.

## 10. Después de la demo: apagar y qué cuesta

Precios de us-east-1, aproximados (en sa-east-1, más). Con el plan gratuito nuevo de AWS, salen de los créditos.

| Qué | Cuánto | Mientras… |
|---|---|---|
| La máquina (m7i-flex.large) | unos US$0,10 por hora (US$2,3 por día) | está prendida |
| El disco (30 GB gp3) | unos US$2,4 por mes | existe, prendida o apagada |
| La IP fija (Elastic IP) | US$0,005 por hora (US$3,6 por mes) | existe, asociada o no |

- **Apagar (Stop):** EC2 → Instances → `onecreator-demo` → **Instance state** → **Stop instance**. Deja de cobrar la máquina; el disco y la IP se siguen cobrando. Al prenderla (**Start instance**) vuelve con la misma IP y la demo arranca sola.
- **Terminar (Terminate), cuando ya no la necesites:** **Instance state** → **Terminate (delete) instance**. Borra la máquina y su disco, con la base, los videos y tus keys. Después **liberá la IP**: Elastic IPs → seleccionala → **Actions** → **Release Elastic IP addresses**. Sin ese paso la IP se sigue cobrando.
- El dominio: borrá el registro A, o el subdominio en DuckDNS.

**Riesgo, y por qué apagarla el lunes.** La demo corre con `DEBUG=True` y `runserver`, y la cuenta de la demo tiene una contraseña que está en el repo. Lo que la protege es el usuario y la contraseña de Caddy, y que la API solo atiende a un navegador que los pasó. **No los saques.** `/media/` pide la misma cookie que la API: ahí está el video original que subió cada persona, con el nombre de su archivo (`/media/videos/raw/<año>/<mes>/<nombre>.mp4`), además de las miniaturas, los brand kits y los zips. El navegador que entró a la web la manda sola, también al reproducir y al descargar. Quedan sin contraseña, a propósito: los clips renderizados (`/media/videos/<usuario>/<proyecto>/<archivo>.mp4`, tres identificadores que no se adivinan, el último al azar en cada render) y los clips de ejemplo (`/media/demo/clips/clip-<n>.mp4`, un patrón de colores), porque de ahí los baja el proveedor de redes al publicar; y `/admin/` (el admin de Django, con su propio login; el usuario de la demo no entra). Un video traído por link y su versión liviana pueden quedar guardados con esa misma forma de tres identificadores: tampoco se adivinan. Las keys de IA (y la de Ayrshare, si prendiste las redes) quedan en `back/.env`, en el disco de la máquina: terminala, o rotá las keys, cuando termine la demo. Con redes reales, además: desconectá las redes y borrá el perfil `onecreator-nube-…` en el panel de Ayrshare.

Caddy rechaza las rutas con un tramo `..` (400) y las variantes con mayúsculas o barras de más de las rutas abiertas, como `/Admin/x` o `//admin/x` (404). Caddy compara las rutas sin mirar mayúsculas y ya limpias; el nginx y Django, no: sin esas dos reglas, `/api/../admin/x` llegaba a Django sin la cookie, y `/MEDIA/x` llegaba a la web sin usuario ni contraseña.

## Qué se verificó y qué no

Ensayado el 2026-11-29 en una sandbox (no en AWS), con los tres archivos de compose y estos valores: `CLOUD_DOMAIN=localhost` (Caddy usa su propia CA), los puertos de Caddy en 9280 y 9443, la demo en 9281, y Docker limitado a 2 CPU y 8 GB. `back/.env` y el `.env` de la raíz se armaron con los comandos del paso 5, con keys de IA falsas.

Verificado:

- `demo config` con los tres archivos: solo Caddy publica puertos en todas las interfaces (80 y 443); el nginx y la API siguen en `127.0.0.1`. `TRUST_X_FORWARDED_PROTO=True` en web, worker y beat, `NUM_PROXIES=2` en web, `FRONTEND_URL` y el build de la web con `https://`, y `restart: unless-stopped` en los ocho servicios. Sin las comillas simples, el hash queda cortado y aparece el aviso `variable is not set`; con comillas dobles, igual.
- El build (tiempos arriba), el `up` y `seed_demo --with-projects`.
- Con `curl`: `/` sin usuario y contraseña responde 401 y los pide; con la contraseña mala, 401; con la buena, 200 y la cookie. `/api/v1/status/` sin la cookie, 401 sin pedir usuario y contraseña; con una cookie inventada, 401; con la de Caddy, 200. `/mockServiceWorker.js` y `/admin/login/` responden sin usuario y contraseña. `http://` redirige a `https://`. El hash que arma el paso 5 (la contraseña por la entrada estándar de `caddy hash-password`) es el de la contraseña escrita.
- En Chromium, con la contraseña de Caddy: el login, Proyectos con los dos `[DEMO]`, el proyecto con clips y sus miniaturas, un video de `/media` pedido por rango (206), y Publicaciones respondida por los mocks. El service worker de los mocks queda registrado y controlando la página. **Todas las URLs absolutas que devolvió la API son `https://`**, los pedidos a la API con `Bearer` respondieron todos bien y no hubo errores de consola ni de contenido mixto. El admin de Django inicia sesión por HTTPS (su chequeo de CSRF compara el origen con `https://`).
- El paso 4 del recorrido: aprobar el proyecto de revisión y renderizar 2 clips de 20 s, los dos a la vez, en unos 20 s. El worker llegó a 780 MB y todo junto a 1,3 GB. El email del render (en la consola) lleva el link con `https://`, y el clip nuevo se sirve por `https://` con pedidos por rango. El worker no cargó Whisper local (`AI_CORE_V2_ENABLED=True` y Groq).
- Una subida de 60 MB pasa por Caddy y el nginx y la responde Django (400 por el tipo de archivo, no un 413 del proxy). Un pedido que tarda más de 300 s pasa por Caddy sin cortarse.
- La lista de proyectos de a uno: el `next` de la API sale con `https://`.
- Un reinicio de Docker (lo que pasa al reiniciar la máquina): todo volvió solo, `web` healthy en 12 s, y las comprobaciones en Chromium pasaron igual.
- Los tests de Django de `TRUST_X_FORWARDED_PROTO`: apagado, la cabecera no cambia nada; prendido, las URLs de `/media` y el `next` salen con `https://`; en `settings.prod` también es opt-in.

Sumado el 2026-11-29 (redes reales, cuenta sin ejemplos, matraz y rutas torcidas), sin Docker ni AWS:

- **El instalador**, con dobles de `docker`, `curl` y `git` (ninguna llamada de red): sin key (todo como antes, `DEMO_API_REAL` ausente), con la key en `keys.env` y pegada en la pregunta (con lo que agrega la terminal), una corrida siguiente sin nada (sigue real, no pregunta), `--sin-redes`, una key que Ayrshare rechaza (una vez y Enter: mocks; tres veces: sigue con aviso; en `keys.env` y sin terminal: mocks), `--sin-ejemplos` y `--con-ejemplos` (se conservan entre corridas) y una opción desconocida (corta sin tocar nada). En cada caso, `docker compose config` de verdad sobre los tres archivos: sin avisos, con la lista esperada en el build de la web y `NEXT_PUBLIC_DEV_PANEL=false`.
- **Caddy** (el binario 2.11, `caddy validate` y pedidos con `curl --path-as-is` contra un Caddy local delante de un doble): `/api/../admin/x` y `/api/%2e%2e/admin/x`, 400; `/Admin/x`, `/MEDIA/x`, `/Static/x`, `/API/v1/x`, `/MockServiceWorker.js`, `//admin/x` y `/./admin/x`, 404; antes, todas menos `/API/v1/x` pasaban sin usuario, contraseña ni cookie. Lo de siempre sigue igual: `/` pide usuario y contraseña, `/api/` pide la cookie, y `/static/`, `/admin/login/` y `/mockServiceWorker.js` pasan.
- **`/media/` con la cookie** (mismo Caddy local): sin cookie, un clip renderizado (`/media/videos/<uuid>/<uuid>/<uuid>.mp4`) y `/media/demo/clips/clip-1.mp4` responden 200, también con `Range` (206) y con `HEAD`; el original (`/media/videos/raw/…`), la miniatura del clip (`.jpg`), el video final, el `source.mp4` de los ejemplos, un brand kit, un zip y una vista previa responden 401. Con la cookie, todo pasa, y un pedido por rango da 206. Con una cookie inventada, 401. No se probó en un navegador contra el nginx de verdad: que el `<video>`, las miniaturas y las descargas manden la cookie es lo que hace cualquier navegador en el mismo origen, pero **mirá un video y una miniatura después de instalar**.
- **El instalador vuelve a crear Caddy y el nginx** después del `up` y comprueba por HTTPS que `/Admin/x` da 404 y un `/media/` sin cookie da 401 (con los dobles; contra un Caddy de verdad en Docker, no).
- **`seed_demo`**: los tests de `--clear-examples`, de la notificación del proyecto que no existía y de las reglas para conectar una red.
- **La web**: los tests del botón del matraz y de la lista con `social`.

Sumado el 2026-11-29 (velocidad del render), sin Docker ni AWS:

- **El render**, por el camino de producción (`RenderEngine.compose_clip`, la marca de agua y `write_videofile` con los argumentos de `render_clip`), fijado a 2 CPU, solo y de a dos: los tiempos de [Que los clips salgan más rápido](#que-los-clips-salgan-más-rápido). El H.264 de antes y el de ahora (con el preset del código) tienen el mismo hash en los nueve renders comparados; `veryfast` con CRF 20 se comparó con `medium` y 23 por SSIM y PSNR contra un render sin pérdida.
- **El instalador**, con dobles de `nproc` y `free`: 2 vCPU y 8 GiB dan 2 procesos; 8 y 16, 4; 8 y 32, 6; 4 y 32, 4; una máquina enorme, 6; 4 GiB, 1. Un número puesto a mano en el `.env` o con `--workers=N` se conserva, `--workers=auto` vuelve al cálculo y un valor inválido corta sin tocar nada. Deja `veryfast` y CRF 20 si no hay un preset, y conserva uno puesto a mano.

Sin verificar:

- **Los tiempos del render en una m7i-flex.large** y en una máquina más grande: se midió en una sandbox de 4 CPU compartida, fijando 2. Cambiar el tipo de instancia tampoco se ensayó.

- **Redes reales de punta a punta en esta máquina**: conectar una red y publicar con la key de verdad. Desde el entorno de desarrollo no se llama a Ayrshare. Ese mismo día salió una publicación privada de TikTok por Ayrshare desde otro entorno, con el mismo backend; lo nuevo acá es el instalador, la lista de la web y que Ayrshare baje el clip por Caddy. **Probalo el día anterior.**
- **La prueba de la key de Ayrshare del instalador** (`GET https://api.ayrshare.com/api/user`) contra la Ayrshare de verdad: si responde otra cosa que 200 con una key buena, el instalador avisa y, al tercer intento, sigue igual con esa key.
- **El build de la web sin el matraz dentro de Docker**: se comprobó el argumento en `docker compose config` y el componente en los tests.

- **Todo lo de AWS** (la consola, el security group, la Elastic IP, los precios: confirmalos en la consola) y **DuckDNS**.
- **Un certificado de verdad** (Let's Encrypt o ZeroSSL con un dominio real): en el ensayo Caddy usó su propia CA. La configuración es la de siempre de Caddy, pero el primer `up` en AWS es la prueba.
- **`get.docker.com` en Ubuntu 24.04**: el ensayo usó un Docker ya instalado.
- **El análisis con IA en vivo**: las keys eran falsas. Con keys reales, probá el video de la demo el día anterior, como dice [demo.md](demo.md#5-antes-de-la-presentación).
- **Otros navegadores** que Chrome (Chromium del ensayo).
