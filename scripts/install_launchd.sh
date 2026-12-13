#!/usr/bin/env bash
# Install (or remove) the daily-briefing launchd jobs. Run by the human, never by an agent.
#   scripts/install_launchd.sh [--at HH:MM]   install both jobs (default 09:00, Monday to Friday)
#   scripts/install_launchd.sh --uninstall    boot both jobs out and delete their plists
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
AGENTS_DIR="$HOME/Library/LaunchAgents"
LOGDIR="$HOME/Library/Logs/daily-briefing"
DOMAIN="gui/$(id -u)"
JOBS=(run serve)

usage() {
  echo "usage: $0 [--at HH:MM | --uninstall]" >&2
  exit 2
}

at="09:00"
uninstall=0
while [ $# -gt 0 ]; do
  case "$1" in
    --at)
      [ $# -ge 2 ] || usage
      at="$2"
      shift 2
      ;;
    --uninstall)
      uninstall=1
      shift
      ;;
    *) usage ;;
  esac
done

label() { echo "dev.daily-briefing.$1"; }

if [ "$uninstall" -eq 1 ]; then
  for job in "${JOBS[@]}"; do
    launchctl bootout "$DOMAIN/$(label "$job")" 2>/dev/null || true
    rm -f "$AGENTS_DIR/$(label "$job").plist"
  done
  echo "uninstalled"
  exit 0
fi

if ! [[ "$at" =~ ^([01][0-9]|2[0-3]):([0-5][0-9])$ ]]; then
  echo "--at must be HH:MM, 00:00 to 23:59" >&2
  exit 2
fi
hour=$((10#${BASH_REMATCH[1]}))
minute=$((10#${BASH_REMATCH[2]}))

uv_path="$(command -v uv || true)"
if [ -z "$uv_path" ]; then
  echo "uv not found on PATH" >&2
  exit 1
fi

mkdir -p "$AGENTS_DIR" "$LOGDIR"

# Render with python so paths containing / & or quotes cannot break substitution.
render() {
  python3 - "$1" "$2" "$uv_path" "$REPO" "$LOGDIR" "$hour" "$minute" <<'PY'
import sys
from xml.sax.saxutils import escape

src, dest, uv, repo, logdir, hour, minute = sys.argv[1:]
text = open(src, encoding="utf-8").read()
for key, value in {
    "__UV__": escape(uv),
    "__REPO__": escape(repo),
    "__LOGDIR__": escape(logdir),
    "__HOUR__": hour,
    "__MINUTE__": minute,
}.items():
    text = text.replace(key, value)
open(dest, "w", encoding="utf-8").write(text)
PY
}

for job in "${JOBS[@]}"; do
  dest="$AGENTS_DIR/$(label "$job").plist"
  render "$REPO/deploy/launchd/daily-briefing.$job.plist.template" "$dest"
  plutil -lint "$dest"
  launchctl bootout "$DOMAIN/$(label "$job")" 2>/dev/null || true
  # bootout is asynchronous: wait (up to ~5 s) until the job is gone before bootstrapping.
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    launchctl print "$DOMAIN/$(label "$job")" >/dev/null 2>&1 || break
    sleep 0.5
  done
  launchctl bootstrap "$DOMAIN" "$dest"
done
printf 'installed: briefing runs Monday to Friday at %02d:%02d, logs in %s\n' "$hour" "$minute" "$LOGDIR"
