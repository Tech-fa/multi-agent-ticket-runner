#!/usr/bin/env bash
# Run a ticket's own copy of a NestJS API (TypeORM, MySQL) and Vite dashboard, so the agent can sign in and
# test the ticket in Chrome with data it creates itself.
#
# Run from the ticket checkout (the repository root):
#   ticket-app.sh start --key WI-2040   database copy, migrations, .env, then start API and dashboard
#   ticket-app.sh status                print the URLs and where the login is
#   ticket-app.sh stop                  stop both and restore the dashboard config
#   ticket-app.sh drop  --key WI-2040   stop and drop the ticket's database
#   start --fresh                       drop the ticket's database first and copy it again
#
# Settings (environment):
#   TICKET_APP_ENV      .env to start from (connection, keys). Required.
#   TICKET_APP_SOURCE   reference database to copy (default coding_db).
#   TICKET_APP_BACKEND  backend folder (default web_backend); TICKET_APP_DASHBOARD (default web_dashboard).
#   TICKET_APP_RUNNER   ticket runner folder. When set, the API and dashboard are registered with
#                       bin/resource.php under the ticket key, so the runner stops them when the ticket ends.
#
# The copy runs in development mode (the backend sends no email outside production), with its own admin login
# created by the backend's admin bootstrap. The login is written to .ticket-app/login.json, never printed.
set -euo pipefail

CMD="${1:-}"; shift || true
KEY=""; FRESH=0
while [ $# -gt 0 ]; do
  case "$1" in
    --key) KEY="${2:-}"; shift 2 ;;
    --fresh) FRESH=1; shift ;;
    *) echo "ticket-app: unknown argument $1" >&2; exit 2 ;;
  esac
done

ROOT="$(pwd)"
BACKEND="${TICKET_APP_BACKEND:-web_backend}"
DASHBOARD="${TICKET_APP_DASHBOARD:-web_dashboard}"
STATE="$ROOT/.ticket-app"
if [ ! -d "$BACKEND" ] || [ ! -d "$DASHBOARD" ]; then
  echo "ticket-app: run this from the repository root ($BACKEND and $DASHBOARD not found in $ROOT)." >&2
  exit 2
fi
mkdir -p "$STATE"
# Never committed: excluded for every checkout of this repository.
EXCLUDE="$(git rev-parse --git-common-dir)/info/exclude"
grep -qx '.ticket-app/' "$EXCLUDE" 2>/dev/null || echo '.ticket-app/' >> "$EXCLUDE"

if [ -z "$KEY" ] && [ -f "$STATE/key" ]; then KEY="$(cat "$STATE/key")"; fi
if [ -z "$KEY" ]; then KEY="$(git rev-parse --abbrev-ref HEAD)"; fi
DB="tkt_$(echo "$KEY" | tr '[:upper:]' '[:lower:]' | tr -c 'a-z0-9\n' '_')"

ENV_FILE="${TICKET_APP_ENV:-}"
read_env() { grep -E "^$1=" "$ENV_FILE" | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"; }
connect() {
  if [ -z "$ENV_FILE" ] || [ ! -f "$ENV_FILE" ]; then
    echo "ticket-app: set TICKET_APP_ENV to the .env to start from." >&2
    exit 2
  fi
  DB_HOST="$(read_env DB_HOST)"; DB_PORT="$(read_env DB_PORT)"; DB_USER="$(read_env DB_USER)"
  export MYSQL_PWD="$(read_env DB_PASSWORD)"
  DB_PORT="${DB_PORT:-3306}"
}
sql() { mysql --protocol=TCP -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" "$@"; }

stop_pid() {
  local file="$1"
  [ -f "$file" ] || return 0
  local pid; pid="$(cat "$file")"
  if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
    local all="$pid" queue="$pid" p c
    while [ -n "$queue" ]; do
      p="${queue%% *}"; queue="${queue#"$p"}"; queue="${queue# }"
      for c in $(pgrep -P "$p" 2>/dev/null); do all="$all $c"; queue="$queue $c"; done
    done
    kill $all 2>/dev/null || true
    sleep 2
    kill -9 $all 2>/dev/null || true
  fi
  rm -f "$file"
}

restore_config() {
  local cfg="$DASHBOARD/public/config.json"
  if [ -f "$STATE/config.json.orig" ]; then
    git update-index --no-skip-worktree "$cfg" 2>/dev/null || true
    cp "$STATE/config.json.orig" "$cfg"
    rm -f "$STATE/config.json.orig"
  fi
}

do_stop() {
  stop_pid "$STATE/api.pid"
  stop_pid "$STATE/dashboard.pid"
  restore_config
  echo "Stopped the app for $KEY."
}

do_status() {
  if [ ! -f "$STATE/urls" ]; then echo "The app for $KEY is not running."; return 1; fi
  cat "$STATE/urls"
  for name in api dashboard; do
    if [ -f "$STATE/$name.pid" ] && kill -0 "$(cat "$STATE/$name.pid")" 2>/dev/null; then echo "$name: running"; else echo "$name: stopped (log: $STATE/$name.log)"; fi
  done
}

free_port() { python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'; }

wait_for() {
  local url="$1" seconds="$2" log="$3" pidfile="$4" i=0
  while [ "$i" -lt "$seconds" ]; do
    if curl -s -o /dev/null -m 3 "$url"; then return 0; fi
    if [ -f "$pidfile" ] && ! kill -0 "$(cat "$pidfile")" 2>/dev/null; then
      echo "ticket-app: it stopped while starting. Last lines of $log:" >&2; tail -40 "$log" >&2; return 1
    fi
    sleep 2; i=$((i + 2))
  done
  echo "ticket-app: $url did not answer in ${seconds}s. Last lines of $log:" >&2; tail -40 "$log" >&2
  return 1
}

register() {
  if [ -n "${TICKET_APP_RUNNER:-}" ]; then
    php "$TICKET_APP_RUNNER/bin/resource.php" --key "$KEY" --pid "$1" --label "$2" >/dev/null 2>&1 \
      || echo "ticket-app: could not register pid $1 with the runner." >&2
  fi
}

do_start() {
  connect
  echo "$KEY" > "$STATE/key"
  do_stop >/dev/null
  SOURCE="${TICKET_APP_SOURCE:-coding_db}"
  if [ "$FRESH" = "1" ]; then sql -e "DROP DATABASE IF EXISTS \`$DB\`"; fi
  if [ -z "$(sql -N -e "SELECT 1 FROM information_schema.schemata WHERE schema_name='$DB'")" ]; then
    if [ -z "$(sql -N -e "SELECT 1 FROM information_schema.schemata WHERE schema_name='$SOURCE'")" ]; then
      echo "ticket-app: the reference database $SOURCE does not exist." >&2; exit 2
    fi
    DEFAULTS="$(sql -N -e "SELECT CONCAT('CHARACTER SET ', default_character_set_name, ' COLLATE ', default_collation_name) FROM information_schema.schemata WHERE schema_name='$SOURCE'")"
    echo "== copying $SOURCE to $DB"
    sql -e "CREATE DATABASE \`$DB\` $DEFAULTS"
    mysqldump --protocol=TCP -h "$DB_HOST" -P "$DB_PORT" -u "$DB_USER" --single-transaction --no-tablespaces \
      --routines --triggers --set-gtid-purged=OFF "$SOURCE" | sql "$DB"
  else
    echo "== reusing $DB (start --fresh copies it again)"
  fi

  for dir in "$BACKEND" "$DASHBOARD"; do
    if [ ! -d "$dir/node_modules" ]; then echo "== npm ci in $dir"; (cd "$dir" && npm ci --no-audit --no-fund >/dev/null); fi
  done

  API_PORT="$(free_port)"; WEB_PORT="$(free_port)"
  API_URL="http://127.0.0.1:$API_PORT"; WEB_URL="http://127.0.0.1:$WEB_PORT"
  if [ -f "$STATE/login.json" ]; then
    ADMIN_EMAIL="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["email"])' "$STATE/login.json")"
    ADMIN_PASSWORD="$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["password"])' "$STATE/login.json")"
  else
    ADMIN_EMAIL="agent.$(echo "$DB" | tr '_' '-')@tickets.invalid"
    ADMIN_PASSWORD="Tk-$(python3 -c 'import secrets;print(secrets.token_urlsafe(18))')"
    umask 077
    python3 -c 'import json,sys;json.dump({"email":sys.argv[1],"password":sys.argv[2]},open(sys.argv[3],"w"))' "$ADMIN_EMAIL" "$ADMIN_PASSWORD" "$STATE/login.json"
  fi
  mkdir -p "$STATE/files"

  # The backend's .env is git-ignored. Keep a copy of one that was already there.
  if [ -f "$BACKEND/.env" ] && [ ! -f "$STATE/backend.env.orig" ] && ! grep -q '^# ticket-app' "$BACKEND/.env"; then cp "$BACKEND/.env" "$STATE/backend.env.orig"; fi
  {
    echo "# ticket-app: generated for $KEY. Database $DB."
    grep -vE '^(DB_NAME|PORT|NODE_ENV|ADMIN_EMAIL|ADMIN_PASSWORD|FRONTEND_URL|FILE_STORAGE_DIR)=' "$ENV_FILE"
    echo "DB_NAME=$DB"
    echo "PORT=$API_PORT"
    echo "NODE_ENV=development"
    echo "ADMIN_EMAIL=$ADMIN_EMAIL"
    echo "ADMIN_PASSWORD=$ADMIN_PASSWORD"
    echo "FRONTEND_URL=$WEB_URL"
    echo "FILE_STORAGE_DIR=$STATE/files"
  } > "$BACKEND/.env"
  chmod 600 "$BACKEND/.env"

  echo "== migrations on $DB"
  if ! (cd "$BACKEND" && npm run -s migration:run > "$STATE/migrations.log" 2>&1); then
    echo "ticket-app: the migrations failed on $DB. Fix the migration. Log: $STATE/migrations.log" >&2
    tail -30 "$STATE/migrations.log" >&2
    exit 1
  fi

  # Point the dashboard at this API without changing what git sees.
  CFG="$DASHBOARD/public/config.json"
  if [ -f "$CFG" ]; then
    cp "$CFG" "$STATE/config.json.orig"
    git update-index --skip-worktree "$CFG" 2>/dev/null || true
    python3 -c 'import json,sys;p=sys.argv[1];d=json.load(open(p));d["apiUrl"]=sys.argv[2];json.dump(d,open(p,"w"))' "$CFG" "$API_URL"
  fi

  echo "== starting the API on $API_PORT"
  # Detached from this script's output, so a caller waiting for it to finish is not held open.
  (cd "$BACKEND" && exec nohup npm run start:dev > "$STATE/api.log" 2>&1 < /dev/null) > /dev/null 2>&1 < /dev/null &
  echo $! > "$STATE/api.pid"
  register "$(cat "$STATE/api.pid")" "ticket-app API $API_URL"
  echo "== starting the dashboard on $WEB_PORT"
  (cd "$DASHBOARD" && VITE_PORT="$WEB_PORT" exec nohup npm run dev -- --host 127.0.0.1 --port "$WEB_PORT" --strictPort > "$STATE/dashboard.log" 2>&1 < /dev/null) > /dev/null 2>&1 < /dev/null &
  echo $! > "$STATE/dashboard.pid"
  register "$(cat "$STATE/dashboard.pid")" "ticket-app dashboard $WEB_URL"

  wait_for "$API_URL/health" 240 "$STATE/api.log" "$STATE/api.pid"
  wait_for "$WEB_URL/" 120 "$STATE/dashboard.log" "$STATE/dashboard.pid"

  LOGIN_STATUS="$(python3 - "$API_URL" "$STATE/login.json" <<'PY'
import json, sys, urllib.request, urllib.error
api, path = sys.argv[1], sys.argv[2]
cred = json.load(open(path))
body = json.dumps({"username": cred["email"], "password": cred["password"], "locale": "en"}).encode()
req = urllib.request.Request(api + "/auth/login", data=body, method="POST", headers={"Content-Type": "application/json"})
try:
    with urllib.request.urlopen(req, timeout=20) as r:
        print(r.status)
except urllib.error.HTTPError as e:
    print(e.code)
except Exception as e:
    print("error " + type(e).__name__)
PY
)"
  if [ "${LOGIN_STATUS:0:1}" != "2" ]; then
    echo "ticket-app: the test login was refused ($LOGIN_STATUS). See $STATE/api.log." >&2
    exit 1
  fi

  {
    echo "Ticket: $KEY"
    echo "Database: $DB (a copy of $SOURCE; yours to change)"
    echo "Dashboard: $WEB_URL"
    echo "API: $API_URL (OpenAPI: $API_URL/docs-json)"
    echo "Login: email and password in $STATE/login.json (an admin on every team)"
    echo "Logs: $STATE/api.log, $STATE/dashboard.log"
  } > "$STATE/urls"
  cat "$STATE/urls"
}

case "$CMD" in
  start) do_start ;;
  stop) do_stop ;;
  status) do_status ;;
  drop) connect; do_stop; sql -e "DROP DATABASE IF EXISTS \`$DB\`"; rm -f "$STATE/login.json"; echo "Dropped $DB." ;;
  *) echo "usage: ticket-app.sh start|status|stop|drop [--key KEY] [--fresh]" >&2; exit 2 ;;
esac
