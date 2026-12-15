#!/usr/bin/env bash
# Stops runner-loop.sh and the runner it started (they share a process group).
# The autostart hook starts it again on the next shell; to keep it stopped, first:
#   touch .autostart-disabled        (rm it to re-enable)
cd "$(dirname "$0")" || exit 1
PID=$(cat .loop.pid 2>/dev/null)
if [ -n "$PID" ] && grep -qa runner-loop.sh "/proc/$PID/cmdline" 2>/dev/null; then
  if kill -- -"$PID"; then
    echo "stopped (process group $PID)"
    echo "$(date -u +%FT%TZ) runner stopped by runner-stop.sh" >>runner.log
    rm -f .loop.pid
  else
    echo "failed to stop process group $PID" >&2
    exit 1
  fi
else
  echo "not running"
  rm -f .loop.pid
fi
