#!/usr/bin/env bash
# Creates random test passwords on the first run, then starts everything.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -f .env ]; then
  new_password() { head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n'; }
  printf 'CH_PASSWORD=%s\nPG_PASSWORD=%s\n' "$(new_password)" "$(new_password)" > .env
fi
# Docker needs a few seconds to start when the machine has just been switched on.
waited=0
until docker info > /dev/null 2>&1; do
  if [ "$waited" -ge "${DOCKER_WAIT:-120}" ]; then
    echo "Docker did not start in $waited seconds. Details:" >&2
    docker info >&2 || true
    tail -n 40 /tmp/dockerd.log >&2 || true
    exit 1
  fi
  sleep 2
  waited=$((waited + 2))
done
docker compose up -d --build
echo "Started. See results with: docker compose logs -f checks"
