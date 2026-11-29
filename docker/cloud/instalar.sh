#!/usr/bin/env bash
# Levanta la demo en la nube de punta a punta (documents/runbooks/demo-en-la-nube.md, pasos 4 a 7)
# en una máquina Ubuntu con Docker. Hace lo mismo que el runbook, sin copiar y pegar bloques:
#
#   bash instalar.sh <dominio> <email> [--sin-redes] [--sin-ejemplos | --con-ejemplos] [--tiktok-publico | --tiktok-privado] [--workers=N | --workers=auto]
#   bash instalar.sh onecreator-demo.duckdns.org vos@ejemplo.com
#
# - Busca el repo en /opt/videoeditUTN o ~/videoeditUTN (si no está, lo clona en ~/videoeditUTN),
#   lo deja a nombre de tu usuario y en la última versión de dev.
# - back/.env: la configuración de la demo y tus tres keys de IA. Las toma de back/keys.env o de
#   ~/keys.env si existe (líneas NOMBRE=valor, y el archivo se borra), y si no te las pide de a una.
#   Limpia lo que algunas terminales agregan al pegar y prueba cada key contra su proveedor.
# - Redes y Publicar DE VERDAD, si querés: con una AYRSHARE_API_KEY (en keys.env, o la pide; Enter
#   solo la saltea) la web manda Redes y Publicar al backend real, y lo que se publique SALE A LA RED.
#   Sin ella quedan en mocks, como siempre. La key queda en back/.env: las corridas siguientes
#   siguen con redes reales sin volver a pedirla. --sin-redes la saca y vuelve a los mocks.
#   Con redes reales, TikTok solo puede publicar en privado (SOCIAL_TIKTOK_PRIVACY_LEVELS=SELF_ONLY),
#   salvo con --tiktok-publico (todas las privacidades); las corridas siguientes lo recuerdan y
#   --tiktok-privado vuelve a solo «Solo yo».
# - .env de la raíz: el dominio, el email y una contraseña nueva para entrar a la web, que queda en
#   ~/demo-clave-web.txt (solo para tu usuario). Con redes reales, también DEMO_API_REAL.
# - Levanta todo, espera a la API, siembra la cuenta de la demo y comprueba el HTTPS. Vuelve a
#   crear Caddy y el nginx en cada corrida: leen su configuración una sola vez, al arrancar.
# - --sin-ejemplos: la cuenta queda sin los dos proyectos [DEMO] ni las notificaciones de ejemplo
#   (tus proyectos reales no se tocan). Las corridas siguientes la dejan así; --con-ejemplos los
#   vuelve a crear.
# - El worker: tantos procesos como aguanta la máquina (DEMO_WORKER_CONCURRENCY en el .env de la
#   raíz): el menor entre los vCPU y la memoria en GiB dividida 4, entre 1 y 6. Cada proceso
#   renderiza un clip a la vez, así que una máquina más grande renderiza más clips juntos. Un
#   número puesto a mano en el .env, o con --workers=N, se conserva en las corridas siguientes;
#   --workers=auto vuelve a calcularlo.
# - El render codifica con el preset «veryfast» de x264 y CRF 20 (RENDER_FFMPEG_PRESET y
#   RENDER_FFMPEG_CRF en back/.env) en lugar de «medium» con CRF 23: la misma calidad o algo más,
#   con menos CPU por clip y un archivo más grande. Un preset puesto a mano en back/.env se
#   conserva, con su CRF.
#
# Se puede correr de nuevo: actualiza el código y reconstruye, y conserva las keys, la contraseña
# de la web y la de la base (cambiar esa última después del primer `up` rompe la base).
set -uo pipefail

# Procesos del worker que el script elige solo: uno cada 4 GiB de memoria, nunca más que los vCPU,
# y entre 1 y WORKERS_MAX. Medido: un render con su FFmpeg llega a 1,4 GiB con una fuente de 1080p
# en 16:9 y a 3,5 GiB con una 4K en 16:9 (layout con fondo desenfocado), y la máquina también corre
# la base, la API y la web. A mano (--workers=N o el .env) se puede pedir hasta WORKERS_TOPE_MANUAL.
WORKERS_GIB_POR_PROCESO=4
WORKERS_MAX=6
WORKERS_TOPE_MANUAL=16
# El encode del render (RENDER_FFMPEG_PRESET y RENDER_FFMPEG_CRF en back/.env) si nadie puso otro.
# El código usa el preset «medium» de x264 con su calidad constante por defecto (CRF 23). En una
# máquina de pocos vCPU, «veryfast» con CRF 20 da una calidad medida (SSIM y PSNR) apenas mayor
# con menos de la mitad de CPU en el encoder, en un archivo un 30 % más grande
# (documents/runbooks/demo-en-la-nube.md).
PRESET_RENDER=veryfast
CRF_RENDER=20

DOMINIO=""
EMAIL=""
SIN_REDES=no
EJEMPLOS=""
TIKTOK=""
WORKERS_PEDIDOS=""
for arg in "$@"; do
  case "$arg" in
    --sin-redes) SIN_REDES=si ;;
    --sin-ejemplos) EJEMPLOS=no ;;
    --con-ejemplos) EJEMPLOS=si ;;
    --tiktok-publico) TIKTOK=publico ;;
    --tiktok-privado) TIKTOK=privado ;;
    --workers=auto) WORKERS_PEDIDOS=auto ;;
    --workers=*)
      WORKERS_PEDIDOS="${arg#--workers=}"
      if ! [[ "$WORKERS_PEDIDOS" =~ ^[1-9][0-9]?$ ]] || (( WORKERS_PEDIDOS > WORKERS_TOPE_MANUAL )); then
        printf -- '--workers pide un número entre 1 y %s, o auto (vino «%s»).\n' "$WORKERS_TOPE_MANUAL" "$WORKERS_PEDIDOS" >&2; exit 1
      fi ;;
    --*) printf 'No conozco la opción %s. Uso: bash instalar.sh <dominio> <email> [--sin-redes] [--sin-ejemplos | --con-ejemplos] [--tiktok-publico | --tiktok-privado] [--workers=N | --workers=auto]\n' "$arg" >&2; exit 1 ;;
    *) if [[ -z "$DOMINIO" ]]; then DOMINIO="$arg"; elif [[ -z "$EMAIL" ]]; then EMAIL="$arg"; fi ;;
  esac
done
COMPOSE_FILES=(-f docker-compose.yml -f docker-compose.demo.yml -f docker-compose.cloud.yml)
CLAVE_WEB_FILE="$HOME/demo-clave-web.txt"
KEYS=(GEMINI_API_KEY GROQ_API_KEY OPENAI_API_KEY)
# Opcional: con ella, Redes y Publicar van al backend real.
KEY_REDES=AYRSHARE_API_KEY
# Lo que se suma a la lista por defecto de la demo (DEMO_API_REAL en docker-compose.demo.yml) con
# redes reales: el dominio `social` entero (cuentas y publicaciones). Lo comprueba
# front/src/api/demo-list.test.ts contra el contrato.
REDES_REALES=social
# Los perfiles en Ayrshare se llaman "<prefijo>-<id del workspace>": uno propio de este entorno,
# para no chocar con los de otro que use la misma cuenta de Ayrshare.
PREFIJO_REDES=onecreator-nube
# Cada perfil en Ayrshare es un lugar pago de tu cuenta, y en la demo cualquiera que entre puede
# crear un workspace y pasarlo a un plan pago sin pagar (el checkout es de prueba): que no pasen de 2.
MAX_PERFILES_REDES=2
# Con redes reales, lo único que el backend deja elegir y publicar en TikTok: «Solo yo».
PRIVACIDAD_TIKTOK=SELF_ONLY

paso() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }
aviso() { printf '   \033[33mojo:\033[0m %s\n' "$*"; }
falla() { printf '\n\033[31mNo pude seguir:\033[0m %s\n' "$*" >&2; exit 1; }

# Lo que algunas terminales mandan al pegar (\e[200~ ... \e[201~), retornos de carro y espacios.
limpiar() {
  printf '%s' "$1" | sed -e 's/\x1b\[20[01]~//g' -e 's/\[20[01]~//g' | tr -d '\r\n\t \033'
}

# NOMBRE=valor en un archivo .env, reemplazando la línea si ya está. Con python para que ningún
# carácter del valor se interprete.
set_env() {
  K="$2" V="$3" python3 - "$1" <<'PY'
import os, re, sys
path, key, value = sys.argv[1], os.environ['K'], os.environ['V']
lines = open(path, encoding='utf-8').read().splitlines()
out, done = [], False
for line in lines:
    if re.match(r'^' + re.escape(key) + r'=', line):
        if not done:
            out.append(f'{key}={value}')
            done = True
        continue
    out.append(line)
if not done:
    out.append(f'{key}={value}')
open(path, 'w', encoding='utf-8').write('\n'.join(out) + '\n')
PY
  [[ $? -eq 0 ]] || falla "no pude escribir $2 en $1"
}

get_env() { sed -n "s/^$2=//p" "$1" 2>/dev/null | head -1; }

# Saca NOMBRE=... de un archivo .env.
unset_env() {
  K="$2" python3 - "$1" <<'PY'
import os, re, sys
path, key = sys.argv[1], os.environ['K']
lines = open(path, encoding='utf-8').read().splitlines()
open(path, 'w', encoding='utf-8').write('\n'.join(l for l in lines if not re.match(r'^' + re.escape(key) + r'=', l)) + '\n')
PY
  [[ $? -eq 0 ]] || falla "no pude sacar $2 de $1"
}

# 200 si la key anda. La key va por la entrada estándar de curl, no en la línea de comandos.
probar_key() {
  local nombre="$1" valor="$2" url header
  case "$nombre" in
    GEMINI_API_KEY) url=https://generativelanguage.googleapis.com/v1beta/models; header="x-goog-api-key: $valor" ;;
    GROQ_API_KEY) url=https://api.groq.com/openai/v1/models; header="Authorization: Bearer $valor" ;;
    # Solo lee los datos de la cuenta: no crea perfiles ni publica nada.
    AYRSHARE_API_KEY) url=https://api.ayrshare.com/api/user; header="Authorization: Bearer $valor" ;;
    OPENAI_API_KEY)
      # La moderación, que es lo que usa la app (y no cobra). Una key de proyecto puede no poder listar modelos.
      printf 'Authorization: Bearer %s\n' "$valor" | curl -s -o /dev/null -m 15 -w '%{http_code}' -H @- \
        -H 'Content-Type: application/json' -d '{"model":"omni-moderation-latest","input":"hola"}' \
        https://api.openai.com/v1/moderations || true
      return ;;
  esac
  printf '%s\n' "$header" | curl -s -o /dev/null -m 15 -w '%{http_code}' -H @- "$url" || true
}

# docker compose lee un `$` de back/.env como el comienzo de una variable y corta el valor.
con_pesos() { [[ "$1" == *'$'* ]]; }

# Cuántos procesos del worker aguanta esta máquina: min(vCPU, GiB de memoria / 4), entre 1 y WORKERS_MAX.
# Deja los vCPU y los MiB que encontró en WORKERS_CPUS y WORKERS_MIB, y el resultado en WORKERS_AUTO.
calcular_workers() {
  WORKERS_CPUS="$(nproc 2>/dev/null || true)"
  [[ "$WORKERS_CPUS" =~ ^[0-9]+$ ]] && (( WORKERS_CPUS >= 1 )) || WORKERS_CPUS=1
  WORKERS_MIB="$(LC_ALL=C free -m 2>/dev/null | awk '/^Mem:/ {print $2; exit}')"
  [[ "$WORKERS_MIB" =~ ^[0-9]+$ ]] || WORKERS_MIB=0
  # Redondeado: una máquina de 8 GiB informa unos 7800 MiB, y son 2 procesos.
  WORKERS_AUTO=$(( (WORKERS_MIB + WORKERS_GIB_POR_PROCESO * 512) / (WORKERS_GIB_POR_PROCESO * 1024) ))
  # Sin el dato de la memoria, lo de siempre: hasta 2.
  (( WORKERS_MIB > 0 )) || WORKERS_AUTO=2
  (( WORKERS_AUTO <= WORKERS_CPUS )) || WORKERS_AUTO=$WORKERS_CPUS
  (( WORKERS_AUTO <= WORKERS_MAX )) || WORKERS_AUTO=$WORKERS_MAX
  (( WORKERS_AUTO >= 1 )) || WORKERS_AUTO=1
}

es_placeholder() { [[ -z "$1" || "$1" == your-* || "$1" == gsk-your* || "$1" == sk-your* || "$1" == xai-your* ]]; }

# ---------------------------------------------------------------------------------------------
paso "1. Datos"
if [[ -z "$DOMINIO" ]]; then read -rp "   Dominio (por ejemplo onecreator-demo.duckdns.org): " DOMINIO; fi
if [[ -z "$EMAIL" ]]; then read -rp "   Tu email (para el certificado HTTPS): " EMAIL; fi
DOMINIO="$(limpiar "$DOMINIO")"; DOMINIO="${DOMINIO#https://}"; DOMINIO="${DOMINIO#http://}"; DOMINIO="${DOMINIO%/}"
EMAIL="$(limpiar "$EMAIL")"
[[ "$DOMINIO" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || falla "«$DOMINIO» no parece un dominio. Uso: bash instalar.sh <dominio> <email>"
[[ "$EMAIL" == *@*.* ]] || falla "«$EMAIL» no parece un email. Uso: bash instalar.sh <dominio> <email>"
ok "dominio $DOMINIO"

command -v docker >/dev/null || falla "falta Docker. Instalalo con: curl -fsSL https://get.docker.com | sudo sh"
if docker info >/dev/null 2>&1; then DOCKER=(docker); else DOCKER=(sudo docker); aviso "uso sudo para Docker (tu usuario todavía no está en el grupo docker)"; sudo usermod -aG docker "$USER" || true; fi
"${DOCKER[@]}" compose version >/dev/null 2>&1 || falla "falta el plugin docker compose"
command -v python3 >/dev/null || falla "falta python3"
command -v openssl >/dev/null || falla "falta openssl"

IP_PUBLICA="$(curl -s -m 10 https://checkip.amazonaws.com | tr -d '[:space:]' || true)"
IP_DOMINIO="$(getent ahostsv4 "$DOMINIO" 2>/dev/null | awk 'NR==1{print $1}')"
if [[ -n "$IP_PUBLICA" && "$IP_DOMINIO" != "$IP_PUBLICA" ]]; then
  aviso "$DOMINIO apunta a «${IP_DOMINIO:-nada}» y esta máquina es $IP_PUBLICA. Sin eso no sale el certificado: corregilo en tu DNS (o en DuckDNS). Sigo igual; cuando apunte bien, Caddy lo vuelve a intentar solo."
else
  ok "$DOMINIO apunta a esta máquina ($IP_PUBLICA)"
fi

# ---------------------------------------------------------------------------------------------
paso "2. El código"
REPO=""
for d in /opt/videoeditUTN "$HOME/videoeditUTN"; do
  if [[ -d "$d/.git" ]]; then REPO="$(cd "$d" && pwd -P)"; break; fi
done
if [[ -z "$REPO" ]]; then
  git clone -q https://github.com/RomeKai/videoeditUTN.git "$HOME/videoeditUTN" || falla "no pude clonar el repo"
  REPO="$HOME/videoeditUTN"
fi
if [[ -n "$(find "$REPO" -maxdepth 3 ! -user "$USER" -print -quit 2>/dev/null)" ]]; then
  sudo chown -R "$USER:$USER" "$REPO" || falla "no pude pasar $REPO a tu usuario"
  ok "$REPO ahora es de $USER"
fi
if [[ "$REPO" != "$HOME/videoeditUTN" && ! -e "$HOME/videoeditUTN" ]]; then ln -s "$REPO" "$HOME/videoeditUTN"; fi
cd "$REPO" || falla "no pude entrar a $REPO"
git fetch -q origin dev || falla "no pude bajar dev de GitHub"
git checkout -q -B dev FETCH_HEAD || falla "git no pudo pasar a dev: mirá «git status» en $REPO"
ok "$REPO en $(git log -1 --format='%h %s')"
[[ -f docker-compose.cloud.yml ]] || falla "a dev le falta docker-compose.cloud.yml"

ALIAS="alias demo='docker compose ${COMPOSE_FILES[*]}'"
grep -q "alias demo=" "$HOME/.bashrc" 2>/dev/null || { echo "$ALIAS" >> "$HOME/.bashrc"; ok "alias «demo» agregado (abrí otra sesión SSH para usarlo)"; }

# ---------------------------------------------------------------------------------------------
paso "3. back/.env (configuración y keys de IA)"
ENV_BACK=back/.env
if [[ ! -f "$ENV_BACK" ]]; then cp back/.env.example "$ENV_BACK"; ok "creado desde back/.env.example"; fi
chmod 600 "$ENV_BACK"
SK="$(get_env "$ENV_BACK" SECRET_KEY)"
if [[ -z "$SK" || "$SK" == generate-a-random-secret-key-here || ${#SK} -lt 50 ]]; then
  set_env "$ENV_BACK" SECRET_KEY "$(python3 -c 'import secrets; print(secrets.token_urlsafe(50))')"
fi
set_env "$ENV_BACK" AI_CORE_V2_ENABLED True
set_env "$ENV_BACK" TRANSCRIPTION_BACKEND groq
set_env "$ENV_BACK" AI_DEFAULT_LLM_MODEL gemini/gemini-3.5-flash-lite
# Respaldo con otro cupo de Gemini: si el principal se queda sin cupo (429) o se satura, responde este.
set_env "$ENV_BACK" AI_FALLBACK_LLM_MODEL gemini/gemini-3.1-flash-lite
# La demo fija el castellano; vacío = el transcriptor detecta el idioma.
set_env "$ENV_BACK" AI_TRANSCRIPTION_LANGUAGE es
set_env "$ENV_BACK" USE_R2 False
set_env "$ENV_BACK" MAINTENANCE_MODE False
# El encode del render: el de la nube si no hay un preset; uno puesto a mano se conserva, con su CRF
# (sin CRF, el de x264: 23).
PRESET="$(limpiar "$(get_env "$ENV_BACK" RENDER_FFMPEG_PRESET)")"
CRF="$(limpiar "$(get_env "$ENV_BACK" RENDER_FFMPEG_CRF)")"
if [[ -z "$PRESET" ]]; then
  set_env "$ENV_BACK" RENDER_FFMPEG_PRESET "$PRESET_RENDER"
  [[ -n "$CRF" ]] || { set_env "$ENV_BACK" RENDER_FFMPEG_CRF "$CRF_RENDER"; CRF="$CRF_RENDER"; }
  ok "el render codifica con x264 «$PRESET_RENDER» y CRF $CRF (RENDER_FFMPEG_PRESET y RENDER_FFMPEG_CRF en back/.env)"
else
  ok "el render codifica con x264 «$PRESET» y CRF ${CRF:-23} (lo que ya estaba en back/.env)"
fi

# Keys de un archivo, si lo subiste (scp keys.env ubuntu@<IP>:~/).
KEY_REDES_NUEVA=no
for f in back/keys.env "$HOME/keys.env"; do
  [[ -f "$f" ]] || continue
  while IFS='=' read -r k v || [[ -n "$k" ]]; do
    # También `export NOMBRE="valor"`: sin el export ni las comillas.
    k="$(limpiar "$k")"; k="${k#export}"; v="$(limpiar "$v")"
    v="${v#[\"\']}"; v="${v%[\"\']}"
    for nombre in "${KEYS[@]}" "$KEY_REDES"; do
      [[ "$k" == "$nombre" && -n "$v" ]] || continue
      if con_pesos "$v"; then aviso "$k en $f tiene un signo \$: no la tomo (una key no lo lleva; fijate que no se haya pegado algo de más)"; continue; fi
      set_env "$ENV_BACK" "$k" "$v"
      [[ "$k" == "$KEY_REDES" ]] && KEY_REDES_NUEVA=si
    done
  done < "$f"
  rm -f "$f"; ok "keys tomadas de $f (y lo borré)"
done

for nombre in "${KEYS[@]}"; do
  valor="$(limpiar "$(get_env "$ENV_BACK" "$nombre")")"
  intentos=0
  while :; do
    if con_pesos "$valor"; then
      aviso "$nombre tiene un signo \$: una key no lo lleva, y docker compose lo leería como una variable. Pegala de nuevo."
    elif ! es_placeholder "$valor"; then
      code="$(probar_key "$nombre" "$valor")"
      # 429: la key es válida y el proveedor pide esperar.
      if [[ "$code" == 200 || "$code" == 429 ]]; then ok "$nombre anda"; set_env "$ENV_BACK" "$nombre" "$valor"; break; fi
      aviso "$nombre no anduvo (respuesta ${code:-sin respuesta})"
      intentos=$((intentos + 1))
      if (( intentos >= 3 )); then aviso "sigo igual con $nombre: revisala después en back/.env"; set_env "$ENV_BACK" "$nombre" "$valor"; break; fi
    fi
    read -rsp "   Pegá tu $nombre y Enter (no se ve): " valor || falla "no hay una terminal para pedirte $nombre"; echo
    valor="$(limpiar "$valor")"
  done
done

# Redes y Publicar: reales con una key de Ayrshare, mocks sin ella.
REDES=no
# TikTok: lo que pidió esta corrida, o si no lo que dejó la anterior (DEMO_TIKTOK_PUBLICO en el .env de la raíz).
if [[ -z "$TIKTOK" ]]; then
  if [[ "$(get_env .env DEMO_TIKTOK_PUBLICO)" == 1 ]]; then TIKTOK=publico; else TIKTOK=privado; fi
fi
valor="$(limpiar "$(get_env "$ENV_BACK" "$KEY_REDES")")"
if [[ "$SIN_REDES" == si ]]; then
  unset_env "$ENV_BACK" "$KEY_REDES"
  ok "Redes y Publicar quedan en mocks (--sin-redes): saqué $KEY_REDES de back/.env"
else
  # Guardada: ya estaba en back/.env de una corrida anterior (no vino en keys.env ni se pegó recién).
  GUARDADA=si; [[ "$KEY_REDES_NUEVA" == si ]] && GUARDADA=no
  if es_placeholder "$valor"; then
    valor=""; GUARDADA=no
    echo "   Opcional: con tu $KEY_REDES, Redes y Publicar son reales (lo que se publique sale de verdad)."
    read -rsp "   Pegala y Enter (no se ve), o Enter solo para dejarlos en mocks: " valor || valor=""; echo
    valor="$(limpiar "$valor")"
  fi
  intentos=0
  while ! es_placeholder "$valor"; do
    if con_pesos "$valor"; then
      aviso "$KEY_REDES tiene un signo \$: una key no lo lleva, y docker compose lo leería como una variable."
      code=""
    else
      code="$(probar_key "$KEY_REDES" "$valor")"
      if [[ "$code" == 200 || "$code" == 429 ]]; then ok "$KEY_REDES anda"; REDES=si; break; fi
      # Una key que ya andaba y hoy no se pudo probar (Ayrshare caído, sin red): no es que esté mal.
      # Solo un 401 o un 403 dicen que Ayrshare la rechazó.
      if [[ "$GUARDADA" == si && "$code" != 401 && "$code" != 403 ]]; then
        aviso "no pude probar $KEY_REDES (respuesta ${code:-sin respuesta}): la dejo como estaba, con redes reales"
        REDES=si; break
      fi
      aviso "$KEY_REDES no anduvo (respuesta ${code:-sin respuesta})"
    fi
    GUARDADA=no
    intentos=$((intentos + 1))
    if (( intentos >= 3 )) && ! con_pesos "$valor"; then aviso "sigo igual con $KEY_REDES: si Redes da error en la web, corré de nuevo con --sin-redes"; REDES=si; break; fi
    read -rsp "   Pegá tu $KEY_REDES y Enter (no se ve), o Enter solo para dejar Redes y Publicar en mocks: " valor || valor=""; echo
    valor="$(limpiar "$valor")"
  done
  if [[ "$REDES" == si ]]; then
    set_env "$ENV_BACK" "$KEY_REDES" "$valor"
    set_env "$ENV_BACK" SOCIAL_PROVIDER ayrshare
    PREFIJO="$(limpiar "$(get_env "$ENV_BACK" SOCIAL_PROFILE_TITLE_PREFIX)")"
    if [[ -z "$PREFIJO" || "$PREFIJO" == onecreator ]]; then set_env "$ENV_BACK" SOCIAL_PROFILE_TITLE_PREFIX "$PREFIJO_REDES"; fi
    # El tope: si alguien puso otro a mano, se conserva (10 es el valor por defecto del backend).
    TOPE="$(limpiar "$(get_env "$ENV_BACK" SOCIAL_MAX_PROFILES)")"
    if [[ -z "$TOPE" || "$TOPE" == 10 ]]; then set_env "$ENV_BACK" SOCIAL_MAX_PROFILES "$MAX_PERFILES_REDES"; fi
    # En la demo, TikTok solo en privado (el backend no ofrece ni acepta otra privacidad), salvo
    # con --tiktok-publico: sin el setting el backend ofrece todas.
    if [[ "$TIKTOK" == publico ]]; then
      unset_env "$ENV_BACK" SOCIAL_TIKTOK_PRIVACY_LEVELS
    else
      set_env "$ENV_BACK" SOCIAL_TIKTOK_PRIVACY_LEVELS "$PRIVACIDAD_TIKTOK"
    fi
    # Si quedó de un ensayo, apuntaría a un doble de Ayrshare.
    unset_env "$ENV_BACK" AYRSHARE_BASE_URL
    if [[ "$TIKTOK" == publico ]]; then
      ok "Redes y Publicar van al backend real: lo que se publique SALE A LA RED (TikTok: todas las privacidades, también público)"
    else
      ok "Redes y Publicar van al backend real: lo que se publique SALE A LA RED (TikTok, solo en privado; --tiktok-publico lo abre)"
    fi
  else
    unset_env "$ENV_BACK" "$KEY_REDES"
    ok "Redes y Publicar quedan en mocks (sin $KEY_REDES)"
  fi
fi
# Sin redes reales no hace falta: los mocks ofrecen todas las privacidades.
[[ "$REDES" == si ]] || unset_env "$ENV_BACK" SOCIAL_TIKTOK_PRIVACY_LEVELS

# ---------------------------------------------------------------------------------------------
paso "4. .env de la raíz (dominio y contraseña de la web)"
ENV_RAIZ=.env
PG="$(get_env "$ENV_RAIZ" POSTGRES_PASSWORD)"
# Sin ejemplos: lo que pidió esta corrida, o si no lo que dejó la anterior.
if [[ -z "$EJEMPLOS" ]]; then
  if [[ "$(get_env "$ENV_RAIZ" DEMO_SIN_EJEMPLOS)" == 1 ]]; then EJEMPLOS=no; else EJEMPLOS=si; fi
fi
# Procesos del worker: lo que pidió esta corrida; si no, un número puesto a mano en el .env (distinto
# del que este script calculó la vez anterior, que queda en DEMO_WORKER_AUTO); si no, el cálculo.
calcular_workers
WORKERS_ANTES="$(limpiar "$(get_env "$ENV_RAIZ" DEMO_WORKER_CONCURRENCY)")"
WORKERS_AUTO_ANTES="$(limpiar "$(get_env "$ENV_RAIZ" DEMO_WORKER_AUTO)")"
WORKERS_A_MANO=no
if [[ -n "$WORKERS_PEDIDOS" && "$WORKERS_PEDIDOS" != auto ]]; then
  WORKERS="$WORKERS_PEDIDOS"; WORKERS_A_MANO=si
elif [[ "$WORKERS_PEDIDOS" != auto && -n "$WORKERS_ANTES" && "$WORKERS_ANTES" != "$WORKERS_AUTO_ANTES" ]]; then
  if [[ "$WORKERS_ANTES" =~ ^[1-9][0-9]?$ ]] && (( WORKERS_ANTES <= WORKERS_TOPE_MANUAL )); then
    WORKERS="$WORKERS_ANTES"; WORKERS_A_MANO=si
  else
    aviso "DEMO_WORKER_CONCURRENCY=«$WORKERS_ANTES» en el .env no es un número entre 1 y $WORKERS_TOPE_MANUAL: lo calculo de nuevo"
    WORKERS="$WORKERS_AUTO"
  fi
else
  WORKERS="$WORKERS_AUTO"
fi
if [[ "$WORKERS_A_MANO" == si ]]; then
  ok "worker: $WORKERS procesos, puestos a mano (esta máquina: $WORKERS_CPUS vCPU y $WORKERS_MIB MiB; el cálculo daría $WORKERS_AUTO, y --workers=auto lo usa)"
  if (( WORKERS > WORKERS_AUTO )); then aviso "$WORKERS procesos es más de lo que el cálculo le da a esta máquina ($WORKERS_AUTO): si el worker muere por memoria («Killed» en demo logs worker), volvé con --workers=auto"; fi
else
  ok "worker: $WORKERS procesos ($WORKERS_CPUS vCPU y $WORKERS_MIB MiB; cada uno renderiza un clip a la vez; --workers=N lo cambia)"
fi
# Con redes reales: la lista por defecto de la demo (una sola copia, la de docker-compose.demo.yml) más REDES_REALES.
LISTA_REAL=""
if [[ "$REDES" == si ]]; then
  LISTA_REAL="$(python3 - <<'PY'
import re
found = re.search(r'NEXT_PUBLIC_API_REAL:\s*\$\{DEMO_API_REAL:-([^}]*)\}', open('docker-compose.demo.yml', encoding='utf-8').read())
print(found.group(1).strip() if found else '')
PY
)"
  [[ "$LISTA_REAL" =~ ^[A-Za-z0-9.,]+$ ]] || falla "no encontré la lista DEMO_API_REAL por defecto en docker-compose.demo.yml"
  LISTA_REAL="$LISTA_REAL,$REDES_REALES"
fi
DC=("${DOCKER[@]}" compose "${COMPOSE_FILES[@]}")
VOL="$(basename "$REPO" | tr '[:upper:]' '[:lower:]' | tr -cd 'a-z0-9_-')_postgres_data"
if [[ -z "$PG" ]] && "${DOCKER[@]}" volume inspect "$VOL" >/dev/null 2>&1; then
  aviso "hay una base de un intento anterior ($VOL) y no sé con qué contraseña se creó: con una nueva, la API no arranca."
  read -rp "   ¿La borro y empiezo de cero? Se pierde lo que tenga (en una máquina nueva, nada). (s/N): " resp || resp=""
  [[ "$(limpiar "$resp")" =~ ^[sS] ]] || falla "dejé la base como estaba. Poné su contraseña en POSTGRES_PASSWORD del .env de la raíz, o borrala con: docker compose down -v"
  "${DOCKER[@]}" ps -aq --filter "volume=$VOL" | xargs -r "${DOCKER[@]}" rm -f >/dev/null 2>&1 || true
  "${DOCKER[@]}" volume rm "$VOL" >/dev/null || falla "no pude borrar $VOL"
  ok "base anterior borrada"
fi
[[ -n "$PG" ]] || PG="$(openssl rand -hex 24)"
COOKIE="$(get_env "$ENV_RAIZ" BASIC_AUTH_COOKIE_TOKEN)"; [[ -n "$COOKIE" ]] || COOKIE="$(openssl rand -hex 24)"
HASH="$(get_env "$ENV_RAIZ" BASIC_AUTH_HASH | tr -d "'")"
if [[ -s "$CLAVE_WEB_FILE" && -n "$HASH" ]]; then
  CLAVE="$(cat "$CLAVE_WEB_FILE")"; ok "sigo con la contraseña de la web de antes"
else
  CLAVE="$(openssl rand -base64 18 | tr -d '/+=' | cut -c1-16)"
  HASH="$(printf '%s' "$CLAVE" | "${DOCKER[@]}" run --rm -i caddy:2.11.8 caddy hash-password --bcrypt-cost 10)" || falla "no pude generar el hash de la contraseña"
  ( umask 077; printf '%s\n' "$CLAVE" > "$CLAVE_WEB_FILE" )
  ok "contraseña nueva para la web (queda en $CLAVE_WEB_FILE)"
fi
[[ "$HASH" == \$2* ]] || falla "el hash de la contraseña salió vacío o raro"
( umask 077; cat > "$ENV_RAIZ" <<EOF
CLOUD_DOMAIN=$DOMINIO
DEMO_PUBLIC_URL=https://$DOMINIO
ACME_EMAIL=$EMAIL
BASIC_AUTH_USER=demo
BASIC_AUTH_HASH='$HASH'
BASIC_AUTH_COOKIE_TOKEN=$COOKIE
POSTGRES_PASSWORD=$PG
DEMO_WORKER_CONCURRENCY=$WORKERS
EOF
  # Solo para este script: el número de arriba lo calculó él (uno puesto a mano no lleva esta línea).
  [[ "$WORKERS_A_MANO" == si ]] || printf 'DEMO_WORKER_AUTO=%s\n' "$WORKERS" >> "$ENV_RAIZ"
  # Solo con redes reales: sin la línea, docker-compose.demo.yml usa su lista (Redes y Publicar en mocks).
  [[ -z "$LISTA_REAL" ]] || printf 'DEMO_API_REAL=%s\n' "$LISTA_REAL" >> "$ENV_RAIZ"
  # Solo para este script (docker compose no la usa): la cuenta queda sin los ejemplos.
  [[ "$EJEMPLOS" == si ]] || printf 'DEMO_SIN_EJEMPLOS=1\n' >> "$ENV_RAIZ"
  # Solo para este script: TikTok con todas las privacidades (--tiktok-publico).
  [[ "$TIKTOK" != publico ]] || printf 'DEMO_TIKTOK_PUBLICO=1\n' >> "$ENV_RAIZ"
)
chmod 600 "$ENV_RAIZ" "$CLAVE_WEB_FILE"
if "${DC[@]}" config --quiet 2>&1 | grep -q .; then "${DC[@]}" config --quiet; falla "docker compose se queja de la configuración (arriba)"; fi
ok "compose OK"

# ---------------------------------------------------------------------------------------------
paso "5. Construir y levantar (la primera vez, unos 10 minutos)"
"${DC[@]}" up -d --build || falla "falló el build o el arranque: mirá el error de arriba"
# Caddy y el nginx leen su configuración (docker/cloud/Caddyfile, docker/demo/nginx.conf) una vez,
# al arrancar, y `up` no los vuelve a crear si su servicio no cambió. Además cada archivo está
# montado suelto: cuando git lo reemplaza, el contenedor sigue viendo el anterior. Sin esto, un
# cambio en esos archivos no corre hasta que alguien reinicia la máquina.
"${DC[@]}" up -d --force-recreate --no-deps caddy proxy || falla "no pude volver a crear Caddy y el nginx: mirá el error de arriba"
ok "Caddy y el nginx, con la configuración de esta versión"
printf '   esperando a la API'
for _ in $(seq 1 90); do
  if "${DC[@]}" ps --format '{{.Service}} {{.Health}}' 2>/dev/null | grep -q '^web healthy'; then break; fi
  printf '.'; sleep 5
done; echo
"${DC[@]}" ps --format '{{.Service}} {{.Health}}' | grep -q '^web healthy' || falla "la API no arrancó. Mirá: demo logs web --tail 50"
ok "API arriba"

if [[ "$EJEMPLOS" == si ]]; then
  paso "6. Cuenta y proyectos de la demo"
  "${DC[@]}" exec -T web python manage.py seed_demo --with-projects >/dev/null || falla "falló seed_demo. Mirá: demo logs web --tail 50"
  ok "demo@onecreator.local sembrada, con los dos proyectos [DEMO] de ejemplo (--sin-ejemplos los saca)"
else
  paso "6. Cuenta de la demo, sin ejemplos"
  SIEMBRA="$("${DC[@]}" exec -T web python manage.py seed_demo --clear-examples)" || falla "falló seed_demo. Mirá: demo logs web --tail 50"
  ok "demo@onecreator.local sembrada, sin proyectos [DEMO] ni notificaciones de ejemplo (--con-ejemplos los vuelve a crear)"
  # Un ejemplo que alguien aprobó y sigue con tokens reservados, o con una publicación saliendo, no se borra.
  while IFS= read -r linea; do [[ "$linea" == *"no se borró"* ]] && aviso "${linea#"${linea%%[![:space:]]*}"}"; done <<< "$SIEMBRA"
fi

paso "7. HTTPS"
printf '   esperando el certificado'
code=""
for _ in $(seq 1 36); do
  code="$(curl -s -o /dev/null -m 10 -w '%{http_code}' "https://$DOMINIO/" || true)"
  [[ "$code" == 401 ]] && break
  printf '.'; sleep 5
done; echo
if [[ "$code" == 401 ]]; then
  ok "https://$DOMINIO responde y pide la contraseña"
  # Que Caddy corre la configuración de esta versión: una ruta abierta con mayúsculas es 404, y un
  # video original de /media, sin la cookie de la web, 401.
  torcida="$(curl -s -o /dev/null -m 10 --path-as-is -w '%{http_code}' "https://$DOMINIO/Admin/x" || true)"
  original="$(curl -s -o /dev/null -m 10 -w '%{http_code}' "https://$DOMINIO/media/videos/raw/no-existe.mp4" || true)"
  if [[ "$torcida" == 404 && "$original" == 401 ]]; then
    ok "Caddy rechaza las rutas torcidas y /media pide haber entrado a la web"
  else
    aviso "Caddy no parece correr la configuración nueva (/Admin/x respondió ${torcida:-nada} y /media sin cookie ${original:-nada}; esperaba 404 y 401). Probá: demo up -d --force-recreate --no-deps caddy proxy"
  fi
else
  aviso "https://$DOMINIO todavía no responde bien (${code:-sin respuesta}). Lo más común: el dominio no apunta a esta máquina, o los puertos 80 y 443 están cerrados en el security group. Mirá: demo logs caddy --tail 50"
fi

if [[ "$TIKTOK" == publico ]]; then
  AVISO_TIKTOK="    - TikTok: todas las privacidades (--tiktok-publico). En «Quién puede ver
      este video», «Todos» lo publica PÚBLICO. --tiktok-privado vuelve a solo «Solo yo»."
else
  AVISO_TIKTOK="    - TikTok: solo en privado. El panel ofrece nada más que «Solo yo» en
      «Quién puede ver este video» (SOCIAL_TIKTOK_PRIVACY_LEVELS=SELF_ONLY
      en back/.env). Si ves otras opciones, elegí «Solo yo» igual. --tiktok-publico lo abre."
fi
if [[ "$REDES" == si ]]; then
  AVISO_REDES="  REDES Y PUBLICAR SON REALES: lo que publiques SALE A LA RED.
    - Conectá la red en Ajustes > Redes, con una cuenta de prueba.
$AVISO_TIKTOK
    - Instagram y YouTube no tienen esa opción: ahí sale público.
    - Para volver a los mocks: este script con --sin-redes."
else
  AVISO_REDES="  Redes y Publicar son mocks: nada sale a ninguna red."
fi
cat <<EOF

================================================================
  Listo. Abrí en Chrome:  https://$DOMINIO

  1) Te pide usuario y contraseña de la web:
       usuario:     demo
       contraseña:  $CLAVE
  2) Después, la cuenta de la app:
       email:       demo@onecreator.local
       contraseña:  OneCreator-Demo-2026

  La contraseña de la web queda en $CLAVE_WEB_FILE.
  Para actualizar más adelante, corré este script de nuevo.

$AVISO_REDES
================================================================
EOF
