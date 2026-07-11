#!/bin/sh
set -eu

if [ "${WISSENSDB_RUN_MIGRATIONS:-true}" = "true" ]; then
  if [ -n "${WISSENSDB_PROJECTS_CONFIG:-}" ]; then
    wissensdb project migrate --all
  else
    alembic upgrade head
  fi
fi

exec "$@"
