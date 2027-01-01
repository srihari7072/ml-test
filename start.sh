#!/usr/bin/env bash
# Creates random test passwords on the first run, then starts everything.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  new_password() { head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
  printf 'CH_PASSWORD=%s\nPG_PASSWORD=%s\n' "$(new_password)" "$(new_password)" > .env
fi
docker compose up -d --build
echo "Started. See results with: docker compose logs -f checks"
