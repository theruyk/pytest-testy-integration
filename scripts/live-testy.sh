#!/usr/bin/env bash
# Start / stop a REAL TestY backend (no Docker) for `pytest -m live`.
#
#   scripts/live-testy.sh up      clone + install + migrate + seed + start (idempotent)
#   scripts/live-testy.sh down    stop the server and the local Postgres (if we started it)
#   scripts/live-testy.sh env     print the TESTY_LIVE_* exports:  eval "$(scripts/live-testy.sh env)"
#
# Environment (all optional):
#   TESTY_VERSION        git tag/branch of TestY to run          (default: release/2.2.1)
#   TESTY_LIVE_DIR       cache/work dir, gitignored              (default: <repo>/.testy-live)
#   TESTY_LIVE_PG_DSN    use this Postgres instead of starting one,
#                        e.g. postgresql://testy:testy@127.0.0.1:5432/testy (database must exist)
#   TESTY_LIVE_PORT      HTTP port of TestY                      (default: 8765)
#   TESTY_LIVE_PG_PORT   port of the local Postgres cluster      (default: 55432)
#   TESTY_LIVE_PYTHON    python 3.11 for the backend             (default: autodetect)
#   TESTY_LIVE_PG_BIN    directory with initdb/pg_ctl/psql       (default: autodetect)
#   TESTY_REPO_URL       TestY git remote
#   TESTY_COMMIT         expected commit (prefix) of TESTY_VERSION; verified after the clone
#
# Needs: git, curl, Python 3.11, and either Postgres binaries (Homebrew `postgresql@14`,
# Debian/Ubuntu `postgresql-14`) or TESTY_LIVE_PG_DSN. Works on macOS and Ubuntu.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
LIVE_DIR="${TESTY_LIVE_DIR:-$REPO_ROOT/.testy-live}"
mkdir -p "$LIVE_DIR"
LIVE_DIR="$(cd "$LIVE_DIR" && pwd)"

TESTY_VERSION="${TESTY_VERSION:-release/2.2.1}"
TESTY_REPO_URL="${TESTY_REPO_URL:-https://gitlab-pub.yadro.com/testy/testy.git}"
PORT="${TESTY_LIVE_PORT:-8765}"
PG_PORT="${TESTY_LIVE_PG_PORT:-55432}"
ADMIN_USER="${TESTY_LIVE_USERNAME:-admin}"
ADMIN_PASSWORD="${TESTY_LIVE_PASSWORD:-admin-pass-123}" # throw-away local instance

SRC="$LIVE_DIR/testy-src"
VENV="$LIVE_DIR/venv"
LOGS="$LIVE_DIR/logs"
PGDATA="$LIVE_DIR/pgdata"
SERVER_PID="$LIVE_DIR/server.pid"
EXCLUDED='gunicorn|gevent|greenlet|uvicorn-worker|flake8-copyright-validator'
PG_DSN=""

# Known commit of the default tag. The TestY host has a self-signed certificate, so TLS
# verification is switched off for git/pip; pinning the commit is what keeps this honest.
if [ -z "${TESTY_COMMIT:-}" ] && [ "$TESTY_VERSION" = "release/2.2.1" ]; then
  TESTY_COMMIT="b7dd0ee"
fi

log() { printf '[live-testy] %s\n' "$*" >&2; }
die() { log "ERROR: $*"; exit 1; }

find_python() {
  local c
  for c in "${TESTY_LIVE_PYTHON:-}" python3.11 /opt/homebrew/opt/python@3.11/bin/python3.11 \
    /usr/local/opt/python@3.11/bin/python3.11; do
    [ -n "$c" ] || continue
    if command -v "$c" >/dev/null 2>&1 &&
      "$c" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 11))'; then
      command -v "$c"
      return 0
    fi
  done
  die "Python 3.11 not found (set TESTY_LIVE_PYTHON)"
}

find_pg_bin() {
  local d
  for d in "${TESTY_LIVE_PG_BIN:-}" /opt/homebrew/opt/postgresql@14/bin /usr/local/opt/postgresql@14/bin \
    /opt/homebrew/opt/postgresql@15/bin /opt/homebrew/opt/postgresql@16/bin \
    /usr/lib/postgresql/14/bin /usr/lib/postgresql/15/bin /usr/lib/postgresql/16/bin; do
    if [ -n "$d" ] && [ -x "$d/initdb" ]; then
      echo "$d"
      return 0
    fi
  done
  if command -v initdb >/dev/null 2>&1; then
    dirname "$(command -v initdb)"
    return 0
  fi
  die "PostgreSQL binaries not found (install postgresql@14, or set TESTY_LIVE_PG_BIN / TESTY_LIVE_PG_DSN)"
}

pid_alive() { [ -n "${1:-}" ] && kill -0 "$1" 2>/dev/null; }

http_up() { curl -s -o /dev/null --max-time 2 "http://127.0.0.1:$PORT/api/token/"; }

# --- steps ------------------------------------------------------------------------------------

ensure_source() {
  local marker="$LIVE_DIR/.version"
  if [ -d "$SRC/.git" ] && [ "$(cat "$marker" 2>/dev/null)" = "$TESTY_VERSION" ]; then
    log "TestY source $TESTY_VERSION already present"
  else
    log "cloning TestY $TESTY_VERSION"
    rm -rf "$VENV" "$SRC" # another version needs other dependencies
    git -c http.sslVerify=false -c advice.detachedHead=false clone --quiet --depth 1 --branch "$TESTY_VERSION" \
      "$TESTY_REPO_URL" "$SRC"
    echo "$TESTY_VERSION" >"$marker"
  fi
  if [ -n "${TESTY_COMMIT:-}" ]; then
    local head
    head="$(git -C "$SRC" rev-parse HEAD)"
    case "$head" in
      "$TESTY_COMMIT"*) ;;
      *)
        rm -f "$marker"
        die "$TESTY_VERSION resolves to $head, expected $TESTY_COMMIT"
        ;;
    esac
  else
    log "warning: no TESTY_COMMIT given for $TESTY_VERSION; the checkout is not pinned to a commit"
  fi
}

ensure_venv() {
  local stamp="$VENV/.testy-deps-ok"
  if [ -x "$VENV/bin/python" ] && [ -f "$stamp" ]; then
    log "backend venv already installed"
    return
  fi
  local py req
  py="$(find_python)"
  log "creating venv with $py and installing backend dependencies (a few minutes the first time)"
  rm -rf "$VENV"
  "$py" -m venv "$VENV"
  req="$SRC/backend/testy/requirements"
  # Production deps minus the web-server bits we do not use; psycopg needs its binary wheel here.
  grep -Ev "^($EXCLUDED)==|^#|^\$" "$req/prod.in" |
    sed -E 's/^psycopg==/psycopg[binary]==/' >"$LIVE_DIR/requirements.txt"
  printf '%s\n' python-dateutil django-debug-toolbar django-extensions >>"$LIVE_DIR/requirements.txt"
  # prod.txt is the lock file upstream ships: reuse its pins for transitive dependencies.
  grep -E '^[A-Za-z0-9_.-]+==' "$req/prod.txt" | grep -Ev "^($EXCLUDED)==" >"$LIVE_DIR/constraints.txt"
  # The git+https dependencies live on the same self-signed host.
  GIT_SSL_NO_VERIFY=true "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check \
    -r "$LIVE_DIR/requirements.txt" -c "$LIVE_DIR/constraints.txt"
  touch "$stamp"
}

start_postgres() {
  if [ -n "${TESTY_LIVE_PG_DSN:-}" ]; then
    log "using external Postgres from TESTY_LIVE_PG_DSN"
    PG_DSN="$TESTY_LIVE_PG_DSN"
    return
  fi
  local bin
  bin="$(find_pg_bin)"
  PG_DSN="postgresql://testy@127.0.0.1:$PG_PORT/testy"
  mkdir -p "$LOGS"
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    log "initialising a Postgres cluster in $PGDATA (port $PG_PORT)"
    "$bin/initdb" -D "$PGDATA" -U testy -A trust -E UTF8 --locale=C >"$LOGS/initdb.log" 2>&1
  fi
  if ! "$bin/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1; then
    log "starting Postgres on 127.0.0.1:$PG_PORT"
    # TCP only: unix socket paths under deep directories exceed the OS limit.
    "$bin/pg_ctl" -D "$PGDATA" -w -t 60 -l "$LOGS/postgres.log" \
      -o "-p $PG_PORT -c unix_socket_directories= -c listen_addresses=127.0.0.1" start >/dev/null
  fi
  if ! "$bin/psql" -h 127.0.0.1 -p "$PG_PORT" -U testy -d postgres -Atc \
    "select 1 from pg_database where datname='testy'" | grep -q 1; then
    "$bin/createdb" -h 127.0.0.1 -p "$PG_PORT" -U testy testy
  fi
}

django_env() {
  export DJANGO_SETTINGS_MODULE=live_settings
  export PYTHONPATH="$SCRIPT_DIR:$SRC/backend/testy:$SRC/backend"
  export PYTHONUNBUFFERED=1
  export TESTY_LIVE_DIR="$LIVE_DIR" TESTY_LIVE_PG_DSN="$PG_DSN"
  export INTERNAL_LOG_DIRECTORY="$LOGS"
  export SUPERUSER_USERNAME="$ADMIN_USER" SUPERUSER_PASSWORD="$ADMIN_PASSWORD" COMPANY_DOMAIN="example.com"
  mkdir -p "$LOGS" "$LIVE_DIR/media" "$LIVE_DIR/static"
}

manage() { (cd "$SRC/backend/testy" && "$VENV/bin/python" manage.py "$@"); }

start_server() {
  if [ -f "$SERVER_PID" ] && pid_alive "$(cat "$SERVER_PID")" && http_up; then
    log "TestY already running (pid $(cat "$SERVER_PID"))"
    return
  fi
  if http_up; then die "something else already answers on 127.0.0.1:$PORT"; fi
  log "starting TestY on http://127.0.0.1:$PORT"
  (
    cd "$SRC/backend/testy"
    nohup "$VENV/bin/python" manage.py runserver --noreload "127.0.0.1:$PORT" \
      >"$LOGS/server.log" 2>&1 </dev/null &
    echo $! >"$SERVER_PID"
  )
  local i pid
  pid="$(cat "$SERVER_PID")"
  for i in $(seq 1 120); do
    if http_up; then
      log "ready"
      return
    fi
    pid_alive "$pid" || {
      tail -n 40 "$LOGS/server.log" >&2 || true
      die "TestY exited during start"
    }
    sleep 1
  done
  tail -n 40 "$LOGS/server.log" >&2 || true
  die "TestY did not become ready within 120 s"
}

cmd_up() {
  command -v git >/dev/null || die "git is required"
  command -v curl >/dev/null || die "curl is required"
  ensure_source
  ensure_venv
  start_postgres
  django_env
  log "migrating"
  manage migrate --noinput >"$LOGS/migrate.log" 2>&1 || {
    tail -n 40 "$LOGS/migrate.log" >&2
    die "migrate failed"
  }
  log "seeding the superuser"
  manage seed_db >"$LOGS/seed.log" 2>&1 || {
    tail -n 40 "$LOGS/seed.log" >&2
    die "seed_db failed"
  }
  start_server
  log "done. Run: eval \"\$($0 env)\" && pytest -m live"
}

cmd_down() {
  if [ -f "$SERVER_PID" ]; then
    local pid
    pid="$(cat "$SERVER_PID")"
    if pid_alive "$pid"; then
      kill "$pid" 2>/dev/null || true
      for _ in $(seq 1 20); do
        pid_alive "$pid" || break
        sleep 0.5
      done
      if pid_alive "$pid"; then kill -9 "$pid" 2>/dev/null || true; fi
    fi
    rm -f "$SERVER_PID"
  fi
  if [ -z "${TESTY_LIVE_PG_DSN:-}" ] && [ -f "$PGDATA/PG_VERSION" ]; then
    local bin
    bin="$(find_pg_bin)"
    if "$bin/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1; then
      "$bin/pg_ctl" -D "$PGDATA" -m fast -w stop >/dev/null
    fi
  fi
  log "stopped"
}

cmd_env() {
  cat <<EOT
export TESTY_LIVE_URL=http://127.0.0.1:$PORT
export TESTY_LIVE_USERNAME=$ADMIN_USER
export TESTY_LIVE_PASSWORD=$ADMIN_PASSWORD
export NO_PROXY=127.0.0.1\${NO_PROXY:+,\$NO_PROXY}
export no_proxy=127.0.0.1\${no_proxy:+,\$no_proxy}
EOT
}

case "${1:-}" in
  up) cmd_up ;;
  down) cmd_down ;;
  env) cmd_env ;;
  *)
    sed -n '2,7p' "${BASH_SOURCE[0]}" >&2
    exit 2
    ;;
esac
