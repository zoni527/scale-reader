#!/usr/bin/env bash
# Copies the Caddy config to immich-vm and (re)starts it there. Safe to rerun.
set -euo pipefail

HOST=immich-vm
DIR=/srv/caddy
cd "$(dirname "$0")"

ssh "$HOST" "test -d $DIR || sudo install -d -o \"\$(id -un)\" -g \"\$(id -gn)\" $DIR"
rsync -a --delete ./ "$HOST:$DIR/"
# Check the Caddyfile before using it, then start, or reload a running Caddy
ssh "$HOST" "cd $DIR && docker run --rm -v \$PWD/Caddyfile:/etc/caddy/Caddyfile:ro caddy:2.11.9 caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile >/dev/null \
    && docker compose up -d \
    && docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile \
    && docker compose ps"
