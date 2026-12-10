#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [[ -z "${HAVCON_TEST_DATABASE_URL:-}" ]]; then
  if [[ -f "$REPO_ROOT/.pg_test_password" ]]; then
    DB_PASSWORD="$(cat "$REPO_ROOT/.pg_test_password")"
    export HAVCON_TEST_DATABASE_URL="postgresql://havcon:${DB_PASSWORD}@127.0.0.1:55432/havcon"
  else
    echo "ERROR: HAVCON_TEST_DATABASE_URL is not set and .pg_test_password was not found." >&2
    exit 1
  fi
fi

source "$REPO_ROOT/.venv/bin/activate"
export HAVCON_STORE="postgres"
pytest -m integration -v
