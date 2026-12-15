#!/usr/bin/env bash
# Keeps the registered runner in this folder running. Started by runner-start.sh.
# No GitHub token is used here: the runner authenticates with its own key (.credentials*).
cd "$(dirname "$0")"
# libicu isn't in the base image and apt installs don't survive a sandbox restart.
export DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1
log() { echo "$(date -u +%FT%TZ) $*"; }
while true; do
  if [ ! -f .runner ]; then log "runner not registered (no .runner): run ./register.sh; retry in 60s"; sleep 60; continue; fi
  # Re-read each round, so edits to runner.env apply at the next restart. Not exported.
  RUNNER_ENV_STRIP="GH_TOKEN GITHUB_TOKEN BASH_ENV"
  [ -f runner.env ] && . ./runner.env
  # Keep tokens away from jobs. BASH_ENV must go too: it would make every `run:` bash step
  # source /etc/sandbox-persistent.sh and pick any token there back up.
  strip=(); for v in $RUNNER_ENV_STRIP; do strip+=(-u "$v"); done
  start=$(date +%s)
  log "starting runner"
  env "${strip[@]}" ./run.sh; rc=$?
  # Back off if the runner dies right away.
  if [ $(( $(date +%s) - start )) -lt 60 ]; then delay=60; else delay=5; fi
  log "runner exited ($rc); restarting in ${delay}s"; sleep $delay
done
