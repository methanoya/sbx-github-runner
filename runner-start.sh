#!/usr/bin/env bash
# Idempotent: starts runner-loop.sh in the background unless it's already running.
# PID and lock files live next to the scripts, so several runner folders can coexist.
DIR=$(cd "$(dirname "$0")" && pwd) || exit 1
cd "$DIR" || exit 1
exec 9>.loop.lock
flock -n 9 || exit 0
PID=$(cat .loop.pid 2>/dev/null)
# Check the cmdline too: after a sandbox restart a stale PID may belong to something else.
if [ -n "$PID" ] && grep -qa runner-loop.sh "/proc/$PID/cmdline" 2>/dev/null; then exit 0; fi
# Whoever starts the loop (a login shell, or a session started with `sbx exec --env-file`) may carry
# tokens. Strip them here already, so not even the loop holds them. runner-loop.sh strips again for jobs.
RUNNER_ENV_STRIP="GH_TOKEN GITHUB_TOKEN BASH_ENV"
[ -f runner.env ] && . ./runner.env
strip=(); for v in $RUNNER_ENV_STRIP; do strip+=(-u "$v"); done
echo "$(date -u +%FT%TZ) starting runner loop" >>runner.log
env "${strip[@]}" setsid nohup ./runner-loop.sh >>runner.log 2>&1 9>&- </dev/null &
echo $! >.loop.pid
