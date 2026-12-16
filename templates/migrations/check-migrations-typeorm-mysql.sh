#!/usr/bin/env bash
# Prove TypeORM migrations on MySQL before a branch is merged, on throwaway databases dropped at the end.
#
# The reference database (MIGRATION_CHECK_SOURCE_DB, for example coding_db) is a long-lived copy of real data
# kept in step with main: only merged migrations are ever run on it, with --apply after a merge.
#
# Run it from the backend folder (the one with package.json and the migration:run script).
#   check-migrations-typeorm-mysql.sh            check this checkout's migrations
#   check-migrations-typeorm-mysql.sh --apply DB run the pending migrations on DB itself (after a merge)
#
# The check copies the reference database and runs this checkout's pending migrations on the copy.
# Migrations always start from the reference database, never from an empty one, and are never reverted.
# It first refuses when the reference database has a migration applied that is not on the base branch:
# a ticket that ran its migration on it while testing must undo that before reporting, or the copy
# would have nothing pending and prove nothing.
#
# Connection settings come from the environment, or from MIGRATION_CHECK_ENV (default: .env here):
# DB_HOST, DB_PORT, DB_USER, DB_PASSWORD. MIGRATION_CHECK_SOURCE_DB defaults to DB_NAME from that file.
# MIGRATION_CHECK_BASE is the branch new migrations are measured against (default origin/main).
set -euo pipefail
if [ ! -f package.json ]; then
  echo "check-migrations: run this from the backend folder (no package.json in $(pwd))." >&2
  exit 2
fi

ENV_FILE="${MIGRATION_CHECK_ENV:-.env}"
read_env() {
  [ -f "$ENV_FILE" ] || return 0
  grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"
}
DB_HOST="${DB_HOST:-$(read_env DB_HOST)}"
DB_PORT="${DB_PORT:-$(read_env DB_PORT)}"
DB_USER="${DB_USER:-$(read_env DB_USER)}"
DB_PASSWORD="${DB_PASSWORD:-$(read_env DB_PASSWORD)}"
SOURCE_DB="${MIGRATION_CHECK_SOURCE_DB:-$(read_env DB_NAME)}"
DB_PORT="${DB_PORT:-3306}"
if [ -z "$DB_HOST" ] || [ -z "$DB_USER" ]; then
  echo "check-migrations: no database settings. Set DB_HOST and DB_USER, or MIGRATION_CHECK_ENV to a .env file." >&2
  exit 2
fi
export DB_HOST DB_PORT DB_USER DB_PASSWORD
export MYSQL_PWD="$DB_PASSWORD"
sql() { mysql --protocol=TCP -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" "$@"; }

if [ "${1:-}" = "--apply" ]; then
  TARGET="${2:-}"
  if [ -z "$TARGET" ]; then
    echo "check-migrations: --apply needs a database name." >&2
    exit 2
  fi
  echo "== pending migrations on ${TARGET}"
  DB_NAME="$TARGET" npm run -s migration:run
  echo "Migrations applied to ${TARGET}"
  exit 0
fi

if [ -z "$SOURCE_DB" ]; then
  echo "check-migrations: no reference database. Set MIGRATION_CHECK_SOURCE_DB." >&2
  exit 2
fi
if [ -z "$(sql -N -e "SELECT 1 FROM information_schema.schemata WHERE schema_name = '${SOURCE_DB}'" 2>/dev/null)" ]; then
  echo "check-migrations: the reference database ${SOURCE_DB} does not exist." >&2
  exit 2
fi
# New databases take the reference database's defaults. A different collation breaks foreign keys
# between copied tables and tables the migrations create.
DB_DEFAULTS=$(sql -N -e "SELECT CONCAT('CHARACTER SET ', default_character_set_name, ' COLLATE ', default_collation_name) FROM information_schema.schemata WHERE schema_name = '${SOURCE_DB}'")

STAMP="$(date +%s)_$$"
COPY_DB="migcheck_copy_${STAMP}"
cleanup() {
  sql -e "DROP DATABASE IF EXISTS \`${COPY_DB}\`;" 2>/dev/null || true
}
trap cleanup EXIT

BASE_REF="${MIGRATION_CHECK_BASE:-origin/main}"
if git rev-parse --verify --quiet "$BASE_REF" >/dev/null; then
  ON_BASE=$(git grep -h -o -E 'export class [A-Za-z0-9_]+' "$BASE_REF" -- 'src/migrations/*.ts' | awk '{print $3}' | sort -u)
  APPLIED=$(sql -N -e "SELECT name FROM \`${SOURCE_DB}\`.migrations" | sort -u)
  EXTRA=$(comm -23 <(printf '%s\n' "$APPLIED") <(printf '%s\n' "$ON_BASE") | sed '/^$/d')
  if [ -n "$EXTRA" ]; then
    echo "check-migrations: ${SOURCE_DB} has migrations applied that are not on ${BASE_REF}:" >&2
    printf '  %s\n' $EXTRA >&2
    echo "Undo what they did in ${SOURCE_DB} (drop what they created, restore what they changed, delete their rows from the migrations table), then run this again." >&2
    exit 1
  fi
fi

echo "== pending migrations on a copy of ${SOURCE_DB}"
sql -e "CREATE DATABASE \`${COPY_DB}\` ${DB_DEFAULTS}"
mysqldump --protocol=TCP -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" --single-transaction --no-tablespaces \
  --routines --triggers --set-gtid-purged=OFF "$SOURCE_DB" | sql "$COPY_DB"
DB_NAME="$COPY_DB" npm run -s migration:run

echo "Migrations OK"
