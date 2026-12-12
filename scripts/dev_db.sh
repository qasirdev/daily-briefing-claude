#!/usr/bin/env bash
# Dev Postgres on port 54329: docker compose if the daemon answers, else a pg_ctl cluster in .devdb/.
set -euo pipefail

cd "$(dirname "$0")/.."
PORT=54329
DATA=".devdb"
BREW_BIN="/opt/homebrew/opt/postgresql@16/bin"

docker_up() { command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; }

pgbin() {
  if command -v "$1" >/dev/null 2>&1; then command -v "$1"; elif [ -x "$BREW_BIN/$1" ]; then echo "$BREW_BIN/$1"; else
    echo "dev_db: $1 not found (install Docker or postgresql@16)" >&2; exit 1; fi
}

case "${1:-}" in
  up)
    if docker_up; then
      docker compose up -d --wait db
      exit 0
    fi
    PG_CTL="$(pgbin pg_ctl)"
    if [ ! -d "$DATA" ]; then
      "$(pgbin initdb)" -D "$DATA" -U briefing --auth=trust -E UTF8 >/dev/null
    fi
    if ! "$PG_CTL" -D "$DATA" status >/dev/null 2>&1; then
      "$PG_CTL" -D "$DATA" -l "$DATA/server.log" -w \
        -o "-p $PORT -c listen_addresses=localhost -c unix_socket_directories=/tmp" start >/dev/null
    fi
    PSQL="$(pgbin psql)"
    if ! "$PSQL" -h localhost -p "$PORT" -U briefing -d postgres -tAc \
      "SELECT 1 FROM pg_database WHERE datname='briefing'" | grep -q 1; then
      "$PSQL" -h localhost -p "$PORT" -U briefing -d postgres -c "CREATE DATABASE briefing" >/dev/null
    fi
    ;;
  down)
    if docker_up; then
      docker compose down
    fi
    if [ -d "$DATA" ]; then
      PG_CTL="$(pgbin pg_ctl)"
      if "$PG_CTL" -D "$DATA" status >/dev/null 2>&1; then
        "$PG_CTL" -D "$DATA" stop -m fast >/dev/null
      fi
    fi
    ;;
  *)
    echo "usage: $0 up|down" >&2
    exit 2
    ;;
esac
