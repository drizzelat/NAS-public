#!/bin/sh
# Dispatch the daily public mirror sync at 12:00 local time from the NAS timer (hosts/nas/timers.nix):
# GitHub's own `schedule:` drops most slots. Docs: docs/runbooks/setup-operations/public-mirror.md
set -eu

REPO="drizzelat/NAS"
WORKFLOW="public-mirror.yml"
REF="main"

# Same fine-grained PAT as renovate-trigger.sh (Actions read+write, this repo).
# Never in git: a root-only 0600 file on the host, or the env override.
TOKEN_FILE="${RENOVATE_TRIGGER_TOKEN_FILE:-/root/.config/renovate-trigger.token}"
LOG=/var/log/public-mirror-trigger.log

exec >>"$LOG" 2>&1

now="$(date '+%F %T %Z')"

if [ -n "${RENOVATE_TRIGGER_TOKEN:-}" ]; then
  token="$RENOVATE_TRIGGER_TOKEN"
elif [ -r "$TOKEN_FILE" ]; then
  token="$(cat "$TOKEN_FILE")"
else
  echo "$now ERROR: no token (set RENOVATE_TRIGGER_TOKEN or create $TOKEN_FILE)"
  exit 1
fi

# --fail-with-body would be cleaner but needs curl >=7.76; capture status by hand.
# One retry 30 s later on a 5xx or no connection: GitHub's API has brief blips; a 4xx won't heal.
for attempt in 1 2; do
  status="$(curl -sS -o /dev/null -w '%{http_code}' -X POST \
    -H "Accept: application/vnd.github+json" \
    -H "Authorization: Bearer $token" \
    -H "X-GitHub-Api-Version: 2022-11-28" \
    "https://api.github.com/repos/$REPO/actions/workflows/$WORKFLOW/dispatches" \
    -d "{\"ref\":\"$REF\"}")" || status="curl-failed"
  case "$status" in
    5??|curl-failed) [ "$attempt" = 2 ] || { echo "$now WARN: dispatch got $status, retrying in 30 s"; sleep 30; continue; } ;;
  esac
  break
done

if [ "$status" = "curl-failed" ]; then
  echo "$now ERROR: curl failed to reach GitHub"
  exit 1
fi

# workflow_dispatch returns 204 No Content on success.
if [ "$status" = "204" ]; then
  echo "$now dispatched $WORKFLOW ($REF)"
else
  echo "$now ERROR: dispatch got HTTP $status (expected 204)"
  exit 1
fi
