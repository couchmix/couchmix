#!/bin/bash
# Stage the cached base on the builder's Linux filesystem. This script runs
# as PID 1 in its private privileged build container, never on the console.
set -euo pipefail
repo=/work/repo
root=/work/rootfs
source "$repo/image/boards/${BOARD:?}/board.conf"
export ARCH BOARD BOARD_FAMILY PACKER
umask 022
out_owner=$(stat -c '%u:%g' /out)
cache_owner=$(stat -c '%u:%g' /cache)
base_dir=
restore_ownership() {
    local p
    if [[ $out_owner != 0:0 && $out_owner != 65534:* ]]; then
        for p in "/out/$OUT_NAME.records" "/out/$OUT_NAME.slots" \
                 "/out/$OUT_NAME.img.xz" "/out/$OUT_NAME.img.xz.part" "/out/$OUT_NAME.img.xz.sha256"; do
            if [[ -e $p ]]; then chown -Rh "$out_owner" "$p" || true; fi
        done
    fi
    if [[ $cache_owner != 0:0 && $cache_owner != 65534:* ]]; then
        for p in "$base_dir" /cache/bsp; do
            if [[ -n $p && -e $p ]]; then chown -Rh "$cache_owner" "$p" || true; fi
        done
    fi
}
trap restore_ownership EXIT
args=(--arch "$ARCH")
[[ -z ${SNAPSHOT:-} ]] || args+=(--snapshot "$SNAPSHOT")
[[ ${REFRESH_BASE:-0} != 1 ]] || args+=(--refresh)
archive=$("$repo/image/base.sh" "${args[@]}")
base_dir=$(dirname "$archive")
record=/out/$OUT_NAME.records
mkdir -p "$root" "$record"
tar --use-compress-program=unzstd --xattrs --xattrs-include='*' --acls --numeric-owner -xpf "$archive" -C "$root"
{
    printf 'base %s\nsnapshot %s\n' "$(basename "$(dirname "$archive")")" "${SNAPSHOT:-rolling}"
    sha256sum "$archive" | awk '{print "sha256 " $1}'
} >"$record/base.txt"
# Build only in the builder, using the same Debian architecture and ABI.
CONSOLE=$repo/console CM=/work/native
say() { echo "$*"; }
source "$repo/console/setup/steps/runner.sh"
step_runner
gcc -O2 -Wall -Wextra -o /work/couchmix-lsto "$CONSOLE/bt/couchmix_lsto.c"
app=$root/opt/couchmix
mkdir -p "$app"
rsync -a "$CM/lib/" "$app/lib/"
rsync -a --exclude results/ --exclude '__pycache__/' \
  --exclude tests/ --exclude sim/ --exclude /bench/ --exclude /carts/ --exclude /web-runtime/ \
  --exclude 'test_*.py' --exclude /bt/Dockerfile.test --exclude /bt/run-tests.sh \
  --exclude 'runner/couchmix-shim.so' --exclude 'runner/couchmix-wlproxy' --exclude 'runner/couchmix-audio-fader' --exclude 'runner/couchmix-hw-bench' --exclude 'runner/libVkLayer_couchmix_vram.so' \
  "$repo/console/" "$app/console/"
# Only modify the staged copy. The git archive and build revision stay clean.
if [[ -n ${COUCHMIX_SENTRY_CONSOLE_DSN:-} ]]; then
    python3 -IB - "$app/console/reporter/config.py" <<'PYTHON'
import os
from pathlib import Path
import runpy
import sys

path = Path(sys.argv[1])
dsn = os.environ["COUCHMIX_SENTRY_CONSOLE_DSN"]
runpy.run_path(str(path))["parse_dsn"](dsn)
path.write_text(path.read_text().replace('CONSOLE_DSN = ""', f'CONSOLE_DSN = {dsn!r}'))
assert runpy.run_path(str(path))["CONSOLE_DSN"] == dsn
PYTHON
fi
rsync -a --exclude results/ --exclude '__pycache__/' --exclude tests/ "$repo/launcher/" "$app/launcher/"
rsync -a --exclude '__pycache__/' --exclude tests/ --exclude sim/ --exclude /pi/ "$repo/system/" "$app/system/"

# Give apt and kernel postinsts their virtual filesystems and disposable /tmp,
# with no host disks or EFI variables available to installer maintainer scripts.
mount -t proc proc "$root/proc"
mount -t sysfs -o ro sysfs "$root/sys"
mount -t tmpfs tmpfs "$root/dev"
for f in null zero full random urandom tty; do
    touch "$root/dev/$f"
    mount --bind "/dev/$f" "$root/dev/$f"
done
ln -s /proc/self/fd "$root/dev/fd"
for spec in '0 stdin' '1 stdout' '2 stderr'; do read -r fd name <<<"$spec"; ln -s "/proc/self/fd/$fd" "$root/dev/$name"; done
mkdir "$root/dev/pts"
mount -t devpts -o newinstance,ptmxmode=0666 devpts "$root/dev/pts"
ln -s pts/ptmx "$root/dev/ptmx"
mount -t tmpfs tmpfs "$root/run"
mount -t tmpfs tmpfs "$root/tmp"
chmod 1777 "$root/tmp"
mkdir "$root/tmp/couchmix-repo"
mount --bind "$repo" "$root/tmp/couchmix-repo"
mount -o remount,bind,ro "$root/tmp/couchmix-repo"
if [[ -n ${BSP_LOCK:-} ]]; then
    board_dir=$repo/image/boards/$BOARD
    bsp=/work/bsp
    bsp_args=()
    [[ ${REQUIRE_BSP_MIRROR:-0} != 1 ]] || bsp_args+=(--require-mirror)
    python3 "$repo/image/bsp.py" "$board_dir/$BSP_LOCK" /cache/bsp "$bsp" "$record/bsp.tsv" "${BSP_MIRROR:-}" "${bsp_args[@]}"
    if [[ -n ${BSP_PREPARE:-} ]]; then
        "$board_dir/$BSP_PREPARE" "$bsp"
    fi
    mkdir "$root/tmp/couchmix-bsp"
    mount --bind "$bsp" "$root/tmp/couchmix-bsp"
    mount -o remount,bind,ro "$root/tmp/couchmix-bsp"
fi
cp /work/couchmix-lsto "$root/tmp/"
cp --remove-destination /etc/resolv.conf "$root/etc/resolv.conf"
printf '#!/bin/sh\nexit 101\n' >"$root/usr/sbin/policy-rc.d"
chmod 755 "$root/usr/sbin/policy-rc.d"
export CM_REPO=/tmp/couchmix-repo DEBIAN_FRONTEND=noninteractive LANG=C.UTF-8 HOME=/root
if [[ -n ${COUCHMIX_AB_SIGNERS:-} ]]; then
    cp "$COUCHMIX_AB_SIGNERS" "$root/tmp/update-signers"
    export COUCHMIX_AB_SIGNERS=/tmp/update-signers
fi
chroot "$root" "$CM_REPO/image/assemble.sh"
chroot "$root" "$CM_REPO/image/boards/$BOARD/bsp.sh"
chroot "$root" python3 "$CM_REPO/image/apt_policy.py" "$BOARD" >"$record/apt-policy.txt"
chroot "$root" dpkg-query -W -f='${db:Status-Abbrev}\t${Package}\t${Version}\t${Architecture}\n' \
    | awk -F'\t' '$1 ~ /^[hi]i/ {print $2 "\t" $3 "\t" $4}' >"$record/packages.tsv"
shopt -s nullglob
cat "$root"/etc/apt/sources.list "$root"/etc/apt/sources.list.d/*.{list,sources} >"$record/apt-sources.list"
if [[ -n ${BSP_LOCK:-} ]]; then
    cat "$root"/etc/apt/preferences.d/* >"$record/apt-preferences.txt"
    if [[ -f "$root/usr/share/doc/couchmix-bsp/sources" ]]; then
        cp "$root/usr/share/doc/couchmix-bsp/sources" "$record/bsp-sources.txt"
    fi
fi
find "$app" -type f -printf '%P\n' | sort >"$record/couchmix-files.txt"
chroot "$root" apt-get clean
rm -f "$root/usr/sbin/policy-rc.d"
# NetworkManager maintains resolv.conf on Debian.
ln -sfn /run/NetworkManager/resolv.conf "$root/etc/resolv.conf"
printf 'uninitialized\n' >"$root/etc/machine-id"
rm -f "$root"/etc/ssh/ssh_host_* "$root/var/lib/systemd/random-seed" "$root/var/lib/systemd/credential.secret"
ln -sfn /etc/machine-id "$root/var/lib/dbus/machine-id"
rm -rf "$root"/var/lib/apt/lists/* "$root"/var/cache/apt/*.bin
find "$root/var/log" -type f -exec truncate -s 0 {} +
umount -R "$root/tmp"
umount -R "$root/dev"
umount "$root/run" "$root/sys" "$root/proc"
"$repo/image/pack.sh" "$root" "$record"
