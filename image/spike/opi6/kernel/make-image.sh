#!/bin/bash
# Create an opt-in experimental image from a stock opi6 build. Operate only
# on a private copy. No loop device, mounted filesystem or root access needed.
set -euo pipefail
export LC_ALL=C
fail() { printf 'Error: %s\n' "$*" >&2; exit 1; }
[[ $# == 3 ]] || fail "Usage: $0 STOCK.img.xz KERNEL-STAGE OUTPUT.img.xz"
here=$(cd "$(dirname "$0")" && pwd)
stock=$(realpath "$1")
stage=$(realpath "$2")
out=$(realpath "$(dirname "$3")")/$(basename "$3")
[[ $stock == *.img.xz && -f $stock && -f $stock.sha256 ]] || fail "Missing image or checksum"
[[ $out == *.img.xz && ! -e $out && ! -e $out.sha256 ]] || fail "Choose a new .img.xz path"
modules="$stage/usr/lib/modules/7.0.14-couchmix-opi6"
[[ -s "$stage/link.img" && -s "$modules/modules.dep.bin" && ! -s "$stage/depmod.log" ]] ||
    fail "Use the complete build/stage directory from build.sh"
python3 -I - "$here" "$stage" "$modules" <<'PY'
import subprocess
import sys
from pathlib import Path

here, stage, modules = map(Path, sys.argv[1:])
sys.path.insert(0, str(here.parents[2] / "check"))
import check_rootfs

# Use the same device IDs as the rootfs checks, against the new modules.
# The stock kernel on ROOT_A is hidden by the RAM mount during this boot.
class StagedDrivers:
    def run(self, cmd, *args):
        return subprocess.run([cmd, "-C", "/dev/null", "-d", stage, *args],
                              text=True, capture_output=True)

for name in (here / "modules.list").read_text().splitlines():
    if not (modules / "kernel" / name).is_file():
        raise SystemExit(f"Missing staged driver {name}")
check_rootfs.check_sky1_device_ids(StagedDrivers(), modules.name)
if "FAIL" in check_rootfs.results:
    raise SystemExit("Missing Orange Pi 6 device support")
PY
read -r expected _ < "$stock.sha256"
[[ $expected =~ ^[0-9a-f]{64}$ ]] || fail "Invalid checksum"
printf '%s  %s\n' "$expected" "$stock" | sha256sum -c -
work=$(mktemp -d "$(dirname "$out")/.opi6-XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
cd "$work"
xz -dc -- "$stock" > disk.img
sfdisk -J disk.img > layout.json
# Use a separate FAT file so even a failed copy can never extend into ROOT_A.
dd if=disk.img of=esp.img bs=1M skip=1 count=128 status=none
mcopy -i esp.img ::/couchmix-boot.txt ::/EFI/couchmix/slots.cfg ::/EFI/couchmix/grubenv .
printf 'couchmix-boot 1\nboard=opi6\n' | cmp - couchmix-boot.txt
for vendor in BOOT debian; do
    mtype -i esp.img "::/EFI/$vendor/grub.cfg" | cmp - "$here/../../../families/arm64-uefi/grub.cfg.in"
done
python3 - "$here" <<'PY'
import json
import sys
import uuid
from pathlib import Path

here = Path(sys.argv[1])
table = json.loads(Path("layout.json").read_text())["partitiontable"]
if table["label"] != "gpt" or table["sectorsize"] != 512 or table["unit"] != "sectors":
    raise SystemExit("Wrong partition format")
parts = table["partitions"]
expected = [("COUCHMIX", 2048, 262144), ("ROOT_A", 264192, 8388608),
            ("ROOT_B", 8652800, 8388608), ("DATA", 17041408, 262144)]
if [(p["name"], p["start"], p["size"]) for p in parts] != expected:
    raise SystemExit("Expected a fresh Orange Pi 6 image")
if parts[0]["type"].upper() != "C12A7328-F81F-11D2-BA4B-00A0C93EC93B":
    raise SystemExit("Wrong EFI partition type")
a, b = (str(uuid.UUID(p["uuid"])) for p in parts[1:3])
def check_env(file, expected):
    block = Path(file).read_text()
    header = "# GRUB Environment Block\n" + expected
    if block != header.ljust(1024, "#"):
        raise SystemExit(f"Unexpected {file} or pending update")
check_env("slots.cfg", f"root_a_uuid={a}\nroot_b_uuid={b}\nroot_a_part=2\nroot_b_part=3\n")
check_env("grubenv", "committed_slot=A\ntrial_slot=\n")
menu = (here / "../../../families/arm64-uefi/grub.cfg.in").read_text()
pos = '            configfile "($root)/boot/couchmix-slot.cfg"'
if menu.count(pos) != 1:
    raise SystemExit("Unexpected boot selector")
local = (here / "local-boot.cfg").read_text().replace("@ROOT_A@", a)
Path("grub.cfg").write_text(menu.replace(pos, local + pos))
PY
grub-script-check grub.cfg
mkdir overlay
cp -a "$here/overlay/." overlay/
board="$here/../../../boards/opi6"
mkdir -p overlay/opi6-configs
install -m 644 -t overlay/opi6-configs \
    "$board/60-couchmix-opi6-perf.conf" \
    "$board/65-couchmix-opi6-storage.rules" \
    "$board/50-couchmix-rt.conf" \
    "$board/50-couchmix-user-limits.conf"
install -m 755 "$board/couchmix-opi6-tune.sh" overlay/opi6-configs/couchmix-opi6-tune.sh
sed 's|ExecStart=/usr/local/libexec/couchmix-opi6-tune|ExecStart=/bin/sh /run/cmx-opi6-tune|' \
    "$board/couchmix-opi6-tune.service" > overlay/opi6-configs/couchmix-opi6-tune.service
chmod 0644 overlay/opi6-configs/couchmix-opi6-tune.service
mkdir -p overlay/usr/lib/modules
cp -a "$modules" overlay/usr/lib/modules/
(
    cd overlay
    find . -mindepth 1 -print0 | sort -z | cpio --quiet --null -o -Hnewc --owner=0:0
) | zstd -q -10 -T4 -o opi6.zst
mcopy -i esp.img "$stage/link.img" opi6.zst ::/EFI/couchmix/
for vendor in BOOT debian; do
    mcopy -oi esp.img grub.cfg "::/EFI/$vendor/grub.cfg"
    mtype -i esp.img "::/EFI/$vendor/grub.cfg" | cmp - grub.cfg
done
mtype -i esp.img ::/EFI/couchmix/link.img | cmp - "$stage/link.img"
mtype -i esp.img ::/EFI/couchmix/opi6.zst | cmp - opi6.zst
fsck.fat -n esp.img
[[ $(stat -c %s esp.img) == 134217728 ]] || fail "Wrong EFI size"
dd if=esp.img of=disk.img bs=1M seek=1 count=128 conv=notrunc status=none
xz -T4 -3 -c disk.img > local.img.xz
# Publish only a complete output. Refuse to clobber existing files.
ln -T local.img.xz "$out"
(cd "$(dirname "$out")" && sha256sum -- "$(basename "$out")") > local.sha256
ln -T local.sha256 "$out.sha256"
cat local.sha256
