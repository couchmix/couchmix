#!/bin/sh
# All three deploy entry points use the same A/B override and claim protocol.
set -eu
component=$1
shift
case $component in
  console) trees='console launcher system'; usage='console/setup/deploy.sh' ;;
  launcher|system) trees=$component; usage="$component/deploy.sh" ;;
  *) exit 2 ;;
esac
usage="usage: $usage [--who WHO] [--no-wait] user@host"
who=${COUCHMIX_WHO:-}
nowait=
host=
while [ $# -gt 0 ]; do
  case $1 in
    --who) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; who=$2; shift 2 ;;
    --no-wait) nowait=--no-wait; shift ;;
    --) [ $# -eq 2 ] && [ -z "$host" ] || { echo "$usage" >&2; exit 2; }; host=$2; break ;;
    -*) echo "$usage" >&2; exit 2 ;;
    *) [ -z "$host" ] || { echo "$usage" >&2; exit 2; }; host=$1; shift ;;
  esac
done
case $host in
  ""|-*|.*|@*|*@|*@-*|*@.*|*@*@*|*..*|*[!][A-Za-z0-9._@:%-]*)
    echo "$usage" >&2; exit 2 ;;
  *:*) case $host in \[*\]|?*@\[*\]) ;; *) echo "$usage" >&2; exit 2 ;; esac ;;
esac

cd "$(dirname "$0")/../.."
console/setup/claim.sh "$host" wait ${who:+"$who"} ${nowait:+"$nowait"}
ssh -- "$host" '
  if [ "$(id -un)" != couchmix ]; then
    echo "Connect as the couchmix user to deploy code." >&2
    exit 1
  fi
  if ! grep -Fxq LAYOUT=ab /etc/couchmix-release 2>/dev/null ||
     ! test -x /usr/local/libexec/couchmix-dev-override; then
    echo "Deploy requires an installed Couchmix A/B image with developer mode and system access." >&2
    exit 1
  fi
  if ! test -r /usr/local/share/couchmix/image-inputs.json; then
    echo "This OS predates per-file deploy reporting. Changes to compositor configuration, device rules, root helpers and other OS inputs require an image rebuild." >&2
  fi
  exec sudo -n /usr/local/libexec/couchmix-dev-override enable'

# Every write goes to the user-owned override. A disconnect or a concurrent
# unmount can never redirect rsync into a factory slot.
for tree in $trees; do
  set -- --exclude '__pycache__/' --exclude tests/
  case $tree in
    console) set -- "$@" --exclude results/ --exclude sim/ --exclude /bench/ --exclude /carts/ --exclude /web-runtime/ \
      --exclude 'test_*.py' --exclude /bt/Dockerfile.test --exclude /bt/run-tests.sh \
      --exclude runner/couchmix-shim.so --exclude runner/couchmix-wlproxy \
      --exclude runner/couchmix-audio-fader --exclude runner/couchmix-hw-bench \
      --exclude runner/libVkLayer_couchmix_vram.so ;;
    launcher) set -- "$@" --exclude results/ ;;
    system) set -- "$@" --exclude sim/ --exclude /pi/ ;;
  esac
  rsync -az --delete "$@" -- "$tree/" "$host:/data/dev-override/$tree/"
done
revision=$(git describe --always --dirty --abbrev=12)
# The tree names come only from the fixed component list. Send the revision
# on stdin so even an unusual Git tag stays literal.
printf '%s\n' "$revision" | ssh -- "$host" "set -e
  IFS= read -r revision
  for tree in $trees; do printf '%s\\n' \"\$revision\" > \"/data/dev-override/\$tree/REVISION\"; done
  exec /usr/local/libexec/couchmix-dev-override refresh $component"
