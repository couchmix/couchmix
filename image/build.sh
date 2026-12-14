#!/bin/bash
# Produce a flashable console image and its build records from tracked files
# in this checkout, using the architecture's shared Debian base.
set -euo pipefail

cd "$(dirname "$0")/.."
REPO=$(pwd)
boards=()
for f in "$REPO"/image/boards/*/board.conf; do
  boards+=("$(basename "$(dirname "$f")")")
done
board_list=$(IFS='|'; echo "${boards[*]}")
usage="usage: image/build.sh [--board $board_list] [--out DIR] [--cache DIR] [--snapshot YYYYMMDDTHHMMSSZ] [--refresh-base] [--require-mirror]"
BOARD=pi5
OUT=image/out
CACHE=image/cache
SNAPSHOT=
REFRESH_BASE=${COUCHMIX_REFRESH_BASE:-0}
require_mirror=0
while [ $# -gt 0 ]; do
  case $1 in
    --board) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; BOARD=$2; shift 2 ;;
    --out) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; OUT=$2; shift 2 ;;
    --cache) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; CACHE=$2; shift 2 ;;
    --snapshot) [ $# -ge 2 ] || { echo "$usage" >&2; exit 2; }; SNAPSHOT=$2; shift 2 ;;
    --refresh-base) REFRESH_BASE=1; shift ;;
    --require-mirror) require_mirror=1; shift ;;
    *) echo "$usage" >&2; exit 2 ;;
  esac
done
known=0
for b in "${boards[@]}"; do
  [ "$b" != "$BOARD" ] || known=1
done
if [ "$known" = 0 ]; then
  echo "unknown board '$BOARD' (expected one of: ${boards[*]})" >&2
  exit 2
fi
source "$REPO/image/boards/$BOARD/board.conf"
if [[ -n $SNAPSHOT && ! $SNAPSHOT =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; then
  echo "invalid Debian snapshot timestamp" >&2; exit 2
fi
case ${COUCHMIX_AB_UPDATES:-1} in 0|1) ;; *) echo "COUCHMIX_AB_UPDATES must be 0 or 1" >&2; exit 2 ;; esac
case $REFRESH_BASE in 0|1) ;; *) echo "COUCHMIX_REFRESH_BASE must be 0 or 1" >&2; exit 2 ;; esac
# The disk always has two slots. Image-only releases can ship before
# production signing keys have been provisioned.
ab_args=()
if [ "${COUCHMIX_AB_UPDATES:-1}" != 0 ] && [ -z "${COUCHMIX_AB_SIGNERS:-}" ] && [ -n "$(git tag --points-at HEAD --list 'v[0-9]*')" ]; then
  python3 image/ota.py check-keys
fi
ab_version=${COUCHMIX_AB_VERSION:-$(python3 image/ab/version.py)}
ab_revision=${COUCHMIX_AB_REVISION:-$(git rev-parse HEAD)}
ab_args+=(-e "COUCHMIX_AB_VERSION=$ab_version" -e "COUCHMIX_AB_REVISION=$ab_revision")
if [ -n "${COUCHMIX_AB_SIGNERS:-}" ]; then
  [ -f "$COUCHMIX_AB_SIGNERS" ] || { echo "missing COUCHMIX_AB_SIGNERS file" >&2; exit 2; }
  signers=$(cd "$(dirname "$COUCHMIX_AB_SIGNERS")" && pwd)/$(basename "$COUCHMIX_AB_SIGNERS")
  ab_args+=(-v "$signers:/tmp/ab-signers:ro" -e COUCHMIX_AB_SIGNERS=/tmp/ab-signers)
fi

mkdir -p "$OUT" "$CACHE"
OUT=$(cd "$OUT" && pwd)
CACHE=$(cd "$CACHE" && pwd)

echo "== builder"
builder="couchmix-image-builder:$ARCH"
docker build -q --platform "linux/$ARCH" -t "$builder" image/builder
docker run --rm --privileged --platform "linux/$ARCH" "$builder" \
  sh -ec 'test "$(dpkg --print-architecture)" = "$1" && losetup --find >/dev/null' sh "$ARCH" || {
  echo "The image build needs a target-capable container engine with privileged loop devices." >&2
  exit 1
}

BASE="Debian trixie ($ARCH, ${SNAPSHOT:-rolling})"
echo "== board $BOARD, base $BASE"

REV=$(git describe --tags --match 'v[0-9]*' --always --dirty --abbrev=12)
case $REV in
  *-dirty) echo "WARNING: the checkout has changes that aren't committed: the image says $REV" ;;
esac
# What goes in: git's files, as they are in the checkout. git stash create
# makes a commit of the changes not committed, if there are any, without
# touching the stash or the checkout; untracked and ignored files aren't in
# it either way.
TREE=$(git stash create)
TREE=${TREE:-HEAD}
SRC=(console launcher system image)
NAME=couchmix-launcher-$BOARD-$(date -u +%Y%m%d)-$REV


VOL=couchmix-image-work-$$
docker volume create "$VOL" > /dev/null
trap 'docker volume rm -f "$VOL" > /dev/null 2>&1 || true' EXIT
started=$(date +%s)
git archive --format=tar "$TREE" "${SRC[@]}" | docker run -i --rm --privileged --platform "linux/$ARCH" --name "$VOL" \
  -v "$CACHE:/cache" -v "$OUT":/out -v "$VOL":/work \
  "${ab_args[@]}" -e COUCHMIX_SENTRY_CONSOLE_DSN -e BOARD="$BOARD" -e REQUIRE_BSP_MIRROR="$require_mirror" \
  -e OUT_NAME="$NAME" -e CM_REVISION="$REV" -e SNAPSHOT="$SNAPSHOT" -e REFRESH_BASE="$REFRESH_BASE" \
  "$builder" bash -c 'mkdir -p /work/repo && tar -xf - -C /work/repo && exec /work/repo/image/mmdebstrap.sh' \
  2>&1 | tee "$OUT/$NAME.log"
took=$(($(date +%s) - started))

size=$(wc -c < "$OUT/$NAME.img.xz" | tr -d ' ')
raw=$(sed -n 's/^raw \([0-9]*\) bytes$/\1/p' "$OUT/$NAME.log" | tail -n 1)
sum=$(cut -d' ' -f1 "$OUT/$NAME.img.xz.sha256")
BASE_SHA256=$(awk '$1 == "sha256" {print $2}' "$OUT/$NAME.records/base.txt")
cat > "$OUT/$NAME.info" <<EOF
image        $NAME.img.xz
board        $BOARD
built        $(date -u +%Y-%m-%dT%H:%M:%SZ) in ${took} s, on $(uname -sm), docker $(docker version -f '{{.Server.Version}}')
revision     $REV
base         $BASE
base sha256  $BASE_SHA256
size         $size bytes compressed, ${raw:-?} bytes raw
sha256       $sum
EOF
echo
cat "$OUT/$NAME.info"
