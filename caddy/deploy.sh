#!/usr/bin/env bash
# Copies the Caddy config to the VM and (re)starts it there. Safe to rerun.
# Settings in this folder's .env (see .env.example), copied along.
set -euo pipefail

DIR=/srv/caddy
cd "$(dirname "$0")"
setting() { grep -m1 "^$1=" .env | cut -d= -f2- || { echo "set $1 in caddy/.env" >&2; exit 1; }; }
HOST=$(setting DEPLOY_HOST)

ssh "$HOST" "test -d $DIR || sudo install -d -o \"\$(id -un)\" -g \"\$(id -gn)\" $DIR"
rsync -a --delete ./ "$HOST:$DIR/"
# Check the Caddyfile before using it, then start, or reload a running Caddy
ssh "$HOST" "cd $DIR && docker run --rm --env-file .env -v \$PWD/Caddyfile:/etc/caddy/Caddyfile:ro caddy:2.11.9 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null \
    && docker compose up -d \
    && docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile \
    && docker compose ps"
