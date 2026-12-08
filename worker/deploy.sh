#!/usr/bin/env bash
# Copies the worker to immich-vm and (re)starts it there.
#
#   ./deploy.sh            code only (.env on immich-vm is left alone)
#   ./deploy.sh --env      also copy this folder's .env (first deploy, or a changed key)
#
# Safe to rerun: only changed files are copied, the database volume is untouched.
set -euo pipefail

HOST=immich-vm
DIR=/srv/weight
cd "$(dirname "$0")"

# The folder, owned by the login user so later deploys need no sudo
ssh "$HOST" "test -d $DIR || sudo install -d -o \"\$(id -un)\" -g \"\$(id -gn)\" $DIR"

rsync -a --delete \
    --exclude .env --exclude .venv/ --exclude __pycache__/ \
    ./ "$HOST:$DIR/"

if [[ "${1:-}" == "--env" ]]; then
    # Readable only by the owner: holds the database password and the API key
    rsync -a --chmod=F600 .env "$HOST:$DIR/.env"
fi

ssh "$HOST" "cd $DIR && docker compose up -d --build && docker compose ps"
