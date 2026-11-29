#!/usr/bin/env bash
# Levanta la demo en la nube de punta a punta (documents/runbooks/demo-en-la-nube.md, pasos 4 a 7)
# en una máquina Ubuntu con Docker. Hace lo mismo que el runbook, sin copiar y pegar bloques:
#
#   bash instalar.sh <dominio> <email>
#   bash instalar.sh onecreator-demo.duckdns.org vos@ejemplo.com
#
# - Busca el repo en /opt/videoeditUTN o ~/videoeditUTN (si no está, lo clona en ~/videoeditUTN),
#   lo deja a nombre de tu usuario y en la última versión de dev.
# - back/.env: la configuración de la demo y tus tres keys de IA. Las toma de back/keys.env o de
#   ~/keys.env si existe (líneas NOMBRE=valor, y el archivo se borra), y si no te las pide de a una.
#   Limpia lo que algunas terminales agregan al pegar y prueba cada key contra su proveedor.
# - .env de la raíz: el dominio, el email y una contraseña nueva para entrar a la web, que queda en
#   ~/demo-clave-web.txt (solo para tu usuario).
# - Levanta todo, espera a la API, siembra la cuenta de la demo y comprueba el HTTPS.
#
# Se puede correr de nuevo: actualiza el código y reconstruye, y conserva las keys, la contraseña
# de la web y la de la base (cambiar esa última después del primer `up` rompe la base).
set -uo pipefail

DOMINIO="${1:-}"
EMAIL="${2:-}"
COMPOSE_FILES=(-f docker-compose.yml -f docker-compose.demo.yml -f docker-compose.cloud.yml)
CLAVE_WEB_FILE="$HOME/demo-clave-web.txt"
KEYS=(GEMINI_API_KEY GROQ_API_KEY OPENAI_API_KEY)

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

# 200 si la key anda. La key va por la entrada estándar de curl, no en la línea de comandos.
probar_key() {
  local nombre="$1" valor="$2" url header
  case "$nombre" in
    GEMINI_API_KEY) url=https://generativelanguage.googleapis.com/v1beta/models; header="x-goog-api-key: $valor" ;;
    GROQ_API_KEY) url=https://api.groq.com/openai/v1/models; header="Authorization: Bearer $valor" ;;
    OPENAI_API_KEY)
      # La moderación, que es lo que usa la app (y no cobra). Una key de proyecto puede no poder listar modelos.
      printf 'Authorization: Bearer %s\n' "$valor" | curl -s -o /dev/null -m 15 -w '%{http_code}' -H @- \
        -H 'Content-Type: application/json' -d '{"model":"omni-moderation-latest","input":"hola"}' \
        https://api.openai.com/v1/moderations || true
      return ;;
  esac
  printf '%s\n' "$header" | curl -s -o /dev/null -m 15 -w '%{http_code}' -H @- "$url" || true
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
set_env "$ENV_BACK" USE_R2 False
set_env "$ENV_BACK" MAINTENANCE_MODE False

# Keys de un archivo, si lo subiste (scp keys.env ubuntu@<IP>:~/).
for f in back/keys.env "$HOME/keys.env"; do
  [[ -f "$f" ]] || continue
  while IFS='=' read -r k v || [[ -n "$k" ]]; do
    k="$(limpiar "$k")"; v="$(limpiar "$v")"
    for nombre in "${KEYS[@]}"; do [[ "$k" == "$nombre" && -n "$v" ]] && set_env "$ENV_BACK" "$k" "$v"; done
  done < "$f"
  rm -f "$f"; ok "keys tomadas de $f (y lo borré)"
done

for nombre in "${KEYS[@]}"; do
  valor="$(limpiar "$(get_env "$ENV_BACK" "$nombre")")"
  intentos=0
  while :; do
    if ! es_placeholder "$valor"; then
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

# ---------------------------------------------------------------------------------------------
paso "4. .env de la raíz (dominio y contraseña de la web)"
ENV_RAIZ=.env
PG="$(get_env "$ENV_RAIZ" POSTGRES_PASSWORD)"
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
EOF
)
chmod 600 "$ENV_RAIZ" "$CLAVE_WEB_FILE"
if "${DC[@]}" config --quiet 2>&1 | grep -q .; then "${DC[@]}" config --quiet; falla "docker compose se queja de la configuración (arriba)"; fi
ok "compose OK"

# ---------------------------------------------------------------------------------------------
paso "5. Construir y levantar (la primera vez, unos 10 minutos)"
"${DC[@]}" up -d --build || falla "falló el build o el arranque: mirá el error de arriba"
printf '   esperando a la API'
for _ in $(seq 1 90); do
  if "${DC[@]}" ps --format '{{.Service}} {{.Health}}' 2>/dev/null | grep -q '^web healthy'; then break; fi
  printf '.'; sleep 5
done; echo
"${DC[@]}" ps --format '{{.Service}} {{.Health}}' | grep -q '^web healthy' || falla "la API no arrancó. Mirá: demo logs web --tail 50"
ok "API arriba"

paso "6. Cuenta y proyectos de la demo"
"${DC[@]}" exec -T web python manage.py seed_demo --with-projects >/dev/null || falla "falló seed_demo. Mirá: demo logs web --tail 50"
ok "demo@onecreator.local sembrada"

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
else
  aviso "https://$DOMINIO todavía no responde bien (${code:-sin respuesta}). Lo más común: el dominio no apunta a esta máquina, o los puertos 80 y 443 están cerrados en el security group. Mirá: demo logs caddy --tail 50"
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
================================================================
EOF
