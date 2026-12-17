#!/usr/bin/env bash
# Recreate a throwaway database on a plain Postgres + pgvector and apply all migrations.
# Usage: DATABASE_URL=postgres://postgres@localhost:5432/clipping_test scripts/test-reset.sh
set -euo pipefail
: "${DATABASE_URL:?set DATABASE_URL to a throwaway database}"
here="$(cd "$(dirname "$0")/.." && pwd)"
db_name="${DATABASE_URL##*/}"; db_name="${db_name%%\?*}"
admin_url="${DATABASE_URL%/*}/postgres"

psql "$admin_url" -v ON_ERROR_STOP=1 -q -c "drop database if exists \"$db_name\" with (force)" -c "create database \"$db_name\""
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -q -f "$here/test/supabase-stub.sql"
for f in "$here"/supabase/migrations/*.sql; do
  psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -q -f "$f"
done
echo "migrated $db_name ($(ls "$here"/supabase/migrations/*.sql | wc -l) migrations)"
