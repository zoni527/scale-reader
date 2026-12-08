#!/usr/bin/env bash
# shellcheck disable=SC2029  # $DIR is meant to expand locally, before ssh
# Copies Immich's compose file and .env to the VM and (re)starts Immich there.
# Safe to rerun: Immich restarts only when one of the two files changed.
#
# Only those two files are copied. The photo library and Immich's database live in
# the same folder on the VM and are never touched.
set -euo pipefail

DIR=/srv/immich
cd "$(dirname "$0")"
# The VM is the same one the worker and Caddy run on
setting() { grep -m1 "^$1=" ../worker/.env | cut -d= -f2- || { echo "set $1 in worker/.env (./setup.sh)" >&2; exit 1; }; }
HOST=$(setting DEPLOY_HOST)
[ -s .env ] || { echo "immich/.env is missing: run ./setup.sh first" >&2; exit 1; }

# The folder and the two files belong to the login user, so deploys need no sudo
# after the first. Not recursive: the library and database keep their owners.
ssh "$HOST" "test -d $DIR || sudo install -d -o \"\$(id -un)\" -g \"\$(id -gn)\" $DIR
    for f in $DIR $DIR/docker-compose.yml $DIR/.env; do
        [ ! -e \"\$f\" ] || [ -w \"\$f\" ] || sudo chown \"\$(id -un)\" \"\$f\"
    done"

rsync -a --chmod=F600 .env "$HOST:$DIR/.env"
rsync -a --chmod=F644 docker-compose.yml "$HOST:$DIR/docker-compose.yml"

# Check the files first, then start; wait until Immich answers its health check
ssh "$HOST" "cd $DIR && docker compose config -q && docker compose up -d --remove-orphans \
    && for i in \$(seq 60); do
        [ \"\$(docker inspect -f '{{.State.Health.Status}}' immich_server 2>/dev/null)\" = healthy ] && break
        sleep 3
    done; docker compose ps --format '{{.Name}}: {{.Status}}'"
