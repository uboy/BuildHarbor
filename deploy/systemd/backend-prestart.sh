#!/usr/bin/env bash
set -euo pipefail

db_url="${BUILDHARBOR_DATABASE_URL:-}"

if [[ -z "${db_url}" ]]; then
  echo "[buildharbor-backend] BUILDHARBOR_DATABASE_URL is empty; skipping postgres migrations"
  exit 0
fi

if [[ "${db_url}" == postgres://* || "${db_url}" == postgresql://* ]]; then
  echo "[buildharbor-backend] Applying postgres migrations"
  exec /usr/bin/python3 -m backend.migrate --database-url "${db_url}"
fi

echo "[buildharbor-backend] Non-postgres BUILDHARBOR_DATABASE_URL detected; skipping postgres migrations"
