#!/usr/bin/env bash
# One-off registration of this runner with GitHub, using the settings in runner.env.
#   ./register.sh <registration-token>      (or pass it as RUNNER_REG_TOKEN=... ./register.sh)
# Get the token (valid 1 hour) from the repo's Settings -> Actions -> Runners -> New self-hosted runner,
# or: gh api -X POST repos/<owner>/<repo>/actions/runners/registration-token --jq .token
set -euo pipefail
cd "$(dirname "$0")"

[ -f runner.env ] || { echo "runner.env missing: cp runner.env.example runner.env and edit it" >&2; exit 1; }
. ./runner.env
: "${GITHUB_REPO:?set GITHUB_REPO in runner.env}" "${RUNNER_NAME:?set RUNNER_NAME in runner.env}"
: "${RUNNER_LABELS:=self-hosted,linux,x64}"
TOKEN=${1:-${RUNNER_REG_TOKEN:-}}
[ -n "$TOKEN" ] || { echo "usage: $0 <registration-token>" >&2; exit 1; }
[ -x bin/Runner.Listener ] || { echo "runner package missing: see README.md, Install step 2" >&2; exit 1; }

# config.sh refuses to run without libicu, so call what it would run. The token goes in through
# the runner's ACTIONS_RUNNER_INPUT_* environment variable, so it doesn't show up in `ps`.
strip=(); for v in ${RUNNER_ENV_STRIP:-GH_TOKEN GITHUB_TOKEN BASH_ENV}; do strip+=(-u "$v"); done
env "${strip[@]}" DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1 ACTIONS_RUNNER_INPUT_TOKEN="$TOKEN" \
  bash -c 'source ./env.sh && ./bin/Runner.Listener configure "$@"' _ --unattended \
  --url "https://github.com/$GITHUB_REPO" --name "$RUNNER_NAME" --labels "$RUNNER_LABELS" \
  --work _work --disableupdate --replace

# Created by registration: a systemd service installer, unusable in the sandbox.
rm -f svc.sh
