#!/usr/bin/env bash
# Creates or completes the settings files: worker/.env, caddy/.env, immich/.env.
#
#   ./setup.sh               asks for what only you know, generates the rest
#   ./setup.sh --no-prompt   no questions: only generates secrets and fills defaults
#
# Safe to rerun: a value that's already set is never changed. Missing files are
# created from the .env.example next to them. Internal passwords and tokens are
# generated; host names, the Immich API key and Home Assistant details are asked.
set -euo pipefail
cd "$(dirname "$0")"
umask 077   # every file written here holds secrets

PROMPT=1
case "${1:-}" in
    --no-prompt) PROMPT=0 ;;
    "") ;;
    *) sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac

WORKER=worker/.env
CADDY=caddy/.env
IMMICH=immich/.env

# --- reading and writing KEY=value lines -------------------------------------

# The value of KEY in FILE, or nothing when unset or empty
get() { grep -m1 "^$1=" "$2" 2>/dev/null | cut -d= -f2- || true; }

# Sets KEY=VALUE in FILE: replaces "KEY=..." or a commented "#KEY=...", else appends.
# The value goes through the environment, so any character in it is safe.
put() {
    KEY="$1" VALUE="$2" awk '
        !done && ($0 ~ "^" ENVIRON["KEY"] "=" || $0 ~ "^#" ENVIRON["KEY"] "=") {
            print ENVIRON["KEY"] "=" ENVIRON["VALUE"]; done = 1; next }
        { print }
        END { if (!done) print ENVIRON["KEY"] "=" ENVIRON["VALUE"] }
    ' "$3" > "$3.tmp"
    cat "$3.tmp" > "$3" && rm "$3.tmp"   # cat keeps the file's permissions
}

# A random secret: letters and digits only (Immich's database password allows no more)
secret() { openssl rand -hex "${1:-24}"; }

# Creates FILE from its example if missing, readable only by you. Values that are only
# examples (host names and the like) are emptied, so they get asked instead of kept.
create() {
    local file=$1; shift
    [ -e "$file" ] && return 0
    ( umask 077; cp "$file.example" "$file" )
    for key in "$@"; do put "$key" "" "$file"; done
    echo "created $file"
}

# Fills KEY in FILE with a generated secret, if it's empty
generate() {
    if [ -z "$(get "$1" "$2")" ]; then
        put "$1" "$(secret "${3:-24}")" "$2"
        echo "  generated $1 ($2)"
    fi
}

# Asks for KEY (shown as QUESTION). Keeps the current value on Enter. Writes the
# answer to every FILE given. SECRET=1 hides what is typed.
ask() {
    local key=$1 question=$2 hint=$3; shift 3
    local current; current=$(get "$key" "$1")
    [ "$PROMPT" = 1 ] || return 0
    local answer=""
    if [ -n "$current" ]; then
        if [ "${SECRET:-0}" = 1 ]; then question="$question [set, Enter keeps it]"
        else question="$question [$current]"; fi
    elif [ -n "$hint" ]; then
        question="$question (e.g. $hint)"
    fi
    if [ "${SECRET:-0}" = 1 ]; then read -r -s -p "$question: " answer || true; echo
    else read -r -p "$question: " answer || true; fi
    answer=${answer:-$current}
    for file in "$@"; do put "$key" "$answer" "$file"; done
}

# --- the files ---------------------------------------------------------------

create "$WORKER" DEPLOY_HOST PUBLIC_HOST HOME_TIMEZONE IMMICH_URL OLLAMA_URL \
                 HA_URL HA_NOTIFY_SERVICE
create "$CADDY" DEPLOY_HOST PUBLIC_HOST
create "$IMMICH"

echo
echo "Secrets used only between the parts (generated, nothing to remember):"
generate POSTGRES_PASSWORD "$WORKER"
generate GRAFANA_DB_PASSWORD "$WORKER"
generate REVIEW_DB_PASSWORD "$WORKER"
generate REVIEW_API_TOKEN "$WORKER" 32
generate GRAFANA_ADMIN_PASSWORD "$WORKER" 12
generate DB_PASSWORD "$IMMICH"

if [ "$PROMPT" = 1 ]; then
    echo
    echo "Your setup (Enter keeps what's in brackets, or leaves it empty to fill in later):"
fi
ask DEPLOY_HOST "SSH name of the VM to deploy to" "server" "$WORKER" "$CADDY"
ask PUBLIC_HOST "Its Tailscale name (HTTPS address)" "server.example.ts.net" "$WORKER" "$CADDY"

# Timezone: suggested from this machine when nothing is set yet
if [ -z "$(get HOME_TIMEZONE "$WORKER")" ]; then
    local_zone=$(timedatectl show -p Timezone --value 2>/dev/null \
        || readlink /etc/localtime 2>/dev/null | sed 's|.*/zoneinfo/||' || true)
    [ -n "$local_zone" ] && put HOME_TIMEZONE "$local_zone" "$WORKER"
fi
ask HOME_TIMEZONE "Timezone where the scale is" "Europe/Berlin" "$WORKER"
[ -z "$(get TZ "$IMMICH")" ] && put TZ "$(get HOME_TIMEZONE "$WORKER")" "$IMMICH"

ask OLLAMA_URL "Ollama on the GPU machine" "http://gpu-host.example.ts.net:11434" "$WORKER"
if [ "$PROMPT" = 1 ] && [ -z "$(get IMMICH_API_KEY "$WORKER")" ]; then
    echo "  (The Immich API key is made in Immich's web UI once it runs. Leave it empty for now"
    echo "   and run ./setup.sh again then.)"
fi
SECRET=1 ask IMMICH_API_KEY "Immich API key for the worker" "" "$WORKER"
# Only for running the worker's scripts outside Docker; the containers reach Immich directly
if [ -z "$(get IMMICH_URL "$WORKER")" ] && [ -n "$(get PUBLIC_HOST "$WORKER")" ]; then
    put IMMICH_URL "https://$(get PUBLIC_HOST "$WORKER")" "$WORKER"
fi

if [ "$PROMPT" = 1 ]; then
    echo
    echo "Home Assistant phone notifications (optional: leave empty to turn them off):"
fi
ask HA_URL "Home Assistant address" "http://homeassistant.example.ts.net:8123" "$WORKER"
if [ -n "$(get HA_URL "$WORKER")" ]; then
    SECRET=1 ask HA_TOKEN "Long-lived access token (HA profile → Security)" "" "$WORKER"
    ask HA_NOTIFY_SERVICE "The phone's notify service" "mobile_app_pixel_8" "$WORKER"
fi

# --- what's left -------------------------------------------------------------

echo
missing=()
for key in DEPLOY_HOST PUBLIC_HOST HOME_TIMEZONE OLLAMA_URL IMMICH_API_KEY; do
    [ -n "$(get "$key" "$WORKER")" ] || missing+=("$key")
done
if [ ${#missing[@]} -gt 0 ]; then
    echo "Still empty in $WORKER: ${missing[*]}"
else
    echo "Settings complete."
fi

host=$(get DEPLOY_HOST "$WORKER"); host=${host:-<vm>}
public=$(get PUBLIC_HOST "$WORKER"); public=${public:-<vm tailnet name>}
cat <<EOF

Next steps, first install (details in README.md):
  1. Immich:  ssh $host 'sudo mkdir -p /srv/immich && sudo chown \$(id -un) /srv/immich'
              scp immich/docker-compose.yml immich/.env $host:/srv/immich/
              ssh $host 'cd /srv/immich && docker compose up -d'
  2. Worker:  ./worker/deploy.sh --env   (the worker and review page restart until step 4)
  3. HTTPS:   ./caddy/deploy.sh
  4. API key: in Immich at https://$public, Account Settings → API Keys, with asset.read,
              asset.download, asset.update and asset.view. Enter it with ./setup.sh,
              then ./worker/deploy.sh --env
  Grafana:    https://$public:3000, user admin, password GRAFANA_ADMIN_PASSWORD in $WORKER
EOF
if [ -n "$(get HA_URL "$WORKER")" ]; then
    cat <<EOF
  Home Assistant: add homeassistant/weight_review.yaml's parts to HA's config, and to its
              secrets.yaml:  weight_review_auth: "Bearer <REVIEW_API_TOKEN from $WORKER>"
EOF
fi
