#!/bin/sh
# The Pi's claim, from the Mac: who is using the Pi for tests, and until
# when (setup/claim.py has the details). Claim it before you deploy or run the
# soak or a hardware check on it, and release it after. WHO is
# yours alone (your branch or worktree plus your task):
#
#   setup/claim.sh HOST WHO WHAT MINUTES [--no-wait]   take it, or renew your own
#   setup/claim.sh HOST release WHO [--force]
#   setup/claim.sh HOST                                who holds it
#   setup/claim.sh HOST wait [WHO] [--no-wait]         wait until no one else holds it
#
# Taking it, and wait, wait while someone else holds an unexpired claim;
# --no-wait gives up instead (exit 75). The waiting happens here: each
# look at the Pi is a short ssh call, so a claim.sh stopped halfway leaves
# nothing on the Pi that would take it later.
set -eu
usage="usage: setup/claim.sh user@host [WHO WHAT MINUTES | release WHO | wait [WHO]] [--no-wait]"
HOST=${1:?$usage}
case $HOST in
  -*) echo "$usage" >&2; exit 2 ;;
esac
shift
PY="$(dirname "$0")/claim.py"
POLL=${COUCHMIX_CLAIM_POLL:-15}

# ssh hands the remote shell one string: quote each argument for it.
cmd="python3 -"
NOWAIT=
for a in "$@"; do
  if [ "$a" = --no-wait ]; then NOWAIT=1; continue; fi
  cmd="$cmd '$(printf %s "$a" | sed "s/'/'\\\\''/g")'"
done
cmd="$cmd --no-wait"

last=
while :; do
  out=$(ssh -- "$HOST" "$cmd" < "$PY") && rc=0 || rc=$?
  if [ "$rc" -ne 75 ]; then
    [ -z "$last" ] || [ "$rc" -ne 0 ] || echo "The Pi's claim is gone; going on."
    [ -z "$out" ] || printf '%s\n' "$out"
    exit "$rc"
  fi
  if [ -n "$NOWAIT" ]; then
    printf '%s Giving up (--no-wait).\n' "$out"
    exit 75
  fi
  if [ -z "$last" ]; then
    printf '%s Waiting; --no-wait gives up instead.\n' "$out"
  elif [ "$out" != "$last" ]; then
    printf '%s\n' "$out"
  fi
  last=$out
  sleep "$POLL"
done
