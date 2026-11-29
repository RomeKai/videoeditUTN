# Runbook: la demo en la nube

> **Para:** quien prepara la máquina de la demo y la presenta.
> **Ensayado:** 2026-11-29, en una sandbox y no en AWS: los tres archivos de compose con Caddy, HTTPS con la CA propia de Caddy (`localhost`), 2 CPU y 8 GB. Qué se probó y qué no está en [la última sección](#qué-se-verificó-y-qué-no).
> **Qué levanta:** la [demo híbrida](demo.md) entera (Postgres, Valkey, Django, worker, beat, la web y el nginx) en una sola máquina de AWS, con **Caddy** adelante: HTTPS con un certificado de verdad y un usuario y una contraseña para entrar. Queda en **https://&lt;tu dominio&gt;**, y entra cualquiera que tenga el link y esa contraseña.
> **Cuánto tarda:** una hora la primera vez, con la consola de AWS. El build de las imágenes tarda unos 10 minutos.

Es la misma demo de [demo.md](demo.md): lo que es real y lo que es mock, el recorrido y los consejos para presentar valen igual. Este runbook solo cambia **dónde corre**. Por qué hace falta HTTPS: los mocks de la web son un service worker, y el navegador solo los arranca en `localhost` o con HTTPS.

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
set_env USE_R2 False
set_env MAINTENANCE_MODE False
for k in GEMINI_API_KEY GROQ_API_KEY OPENAI_API_KEY; do read -rsp "$k: " v; echo; set_env "$k" "$v"; done
```

Después, el segundo: deja el archivo solo para tu usuario y comprueba que las tres keys quedaron, sin mostrarlas.

```bash
cd ~/videoeditUTN
chmod 600 back/.env
for k in GEMINI_API_KEY GROQ_API_KEY OPENAI_API_KEY; do grep -qE "^$k=(your-|gsk-your|sk-your|$)" back/.env && echo "$k: FALTA" || echo "$k: ok"; done
grep -E '^(AI_CORE_V2_ENABLED|TRANSCRIPTION_BACKEND|AI_DEFAULT_LLM_MODEL|USE_R2|MAINTENANCE_MODE)=' back/.env
```

Las tres tienen que decir `ok`. Si alguna dice `FALTA`, volvé a pegar el primer bloque.

Qué queda y por qué:

| Variable | Valor | Por qué |
|---|---|---|
| `SECRET_KEY` | Una nueva, al azar | La del ejemplo es pública y firma las sesiones |
| `AI_CORE_V2_ENABLED` y `TRANSCRIPTION_BACKEND` | `True` y `groq` | Transcribe Groq, en segundos, y el worker no carga Whisper local (ni ocupa su memoria). Whisper local en 2 vCPU sería más lento que en la demo local, donde ya tarda 5 a 7 minutos por cada 10 de video |
| `AI_DEFAULT_LLM_MODEL` | `gemini/gemini-3.5-flash-lite` | `gemini-3.8-flash` estaba saturado en el ensayo del 2026-11-28. El fallback (`AI_FALLBACK_LLM_MODEL`) es el mismo modelo, así que queda sin usar: está bien así |
| `GEMINI_API_KEY`, `GROQ_API_KEY`, `OPENAI_API_KEY` | Las tuyas | Elegir los clips, transcribir y moderar. Sin la de OpenAI todo proyecto nuevo termina en error (la moderación falla cerrado) |
| `USE_R2` | `False` | Los archivos quedan en el disco de la máquina y los sirve el nginx |
| `AYRSHARE_*` y el resto | Como vienen | Redes y publicaciones son mocks en la demo híbrida |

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
5. Abrí **Publicaciones** (barra superior). Carga la lista (es un mock): los mocks andan.

Si las cinco cosas andan, la máquina está lista. Seguí con [antes de la presentación](demo.md#5-antes-de-la-presentación) de demo.md, en esta máquina: procesar de verdad el video de prueba, conectar una red en el Chrome de la presentación y hacer el recorrido una vez.

## 8. Durante la demo

| Para | Comando |
|---|---|
| Ver si está todo arriba | `demo ps` |
| El certificado y los pedidos que rechaza Caddy | `demo logs caddy --tail 50` |
| Django (errores, migraciones) | `demo logs web --tail 50` |
| El worker (procesar, render, los emails de la consola) | `demo logs worker --tail 50` |
| Actualizar después de un cambio en `dev` | `git pull && demo up -d --build` |
| Resembrar (por ejemplo, después de aprobar el proyecto de ejemplo) | `demo exec web python manage.py seed_demo --reset-projects` |
| Memoria y CPU de cada servicio | `docker stats --no-stream` |

Si la máquina se reinicia (o la apagás y la prendés), todo vuelve solo en uno o dos minutos: cada servicio tiene `restart: unless-stopped`. Comprobalo con `demo ps`.

El worker corre 2 procesos, así un render no espera a que termine el análisis de otro video. Si muere por memoria (`demo logs worker` muestra `Killed` o `exited with code 137`), bajalo a uno: `DEMO_WORKER_CONCURRENCY=1 demo up -d worker`.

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
| Un proyecto queda en error, no sale de «Procesando», o falla el pago | Igual que en la demo local | [demo.md, si algo falla](demo.md#6-si-algo-falla) |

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

**Riesgo, y por qué apagarla el lunes.** La demo corre con `DEBUG=True` y `runserver`, y la cuenta de la demo tiene una contraseña que está en el repo. Lo que la protege es el usuario y la contraseña de Caddy, y que la API solo atiende a un navegador que los pasó. **No los saques.** Quedan sin contraseña, a propósito: `/media/` (los videos y miniaturas; lo que subas queda con nombres que no se adivinan, y los de ejemplo son un patrón de colores) y `/admin/` (el admin de Django, con su propio login; el usuario de la demo no entra). Las keys de IA quedan en `back/.env`, en el disco de la máquina: terminala, o rotá las keys, cuando termine la demo.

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

Sin verificar:

- **Todo lo de AWS** (la consola, el security group, la Elastic IP, los precios: confirmalos en la consola) y **DuckDNS**.
- **Un certificado de verdad** (Let's Encrypt o ZeroSSL con un dominio real): en el ensayo Caddy usó su propia CA. La configuración es la de siempre de Caddy, pero el primer `up` en AWS es la prueba.
- **`get.docker.com` en Ubuntu 24.04**: el ensayo usó un Docker ya instalado.
- **El análisis con IA en vivo**: las keys eran falsas. Con keys reales, probá el video de la demo el día anterior, como dice [demo.md](demo.md#5-antes-de-la-presentación).
- **Otros navegadores** que Chrome (Chromium del ensayo).
