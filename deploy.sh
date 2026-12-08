#!/usr/bin/env bash
# Deploys everything to the VM, in the order a first install needs:
# Immich, then the worker stack, then Caddy (it joins both stacks' networks).
#
#   ./deploy.sh          code and config (the worker's .env on the VM is left alone)
#   ./deploy.sh --env    also copy worker/.env (a changed key or password)
#
# Each step copies only what changed and restarts only what needs it.
set -euo pipefail
cd "$(dirname "$0")"

case "${1:-}" in
    --env|"") ;;
    *) sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac

echo "== Immich";      ./immich/deploy.sh
echo "== Worker stack"; ./worker/deploy.sh ${1:+"$1"}
echo "== Caddy";       ./caddy/deploy.sh
