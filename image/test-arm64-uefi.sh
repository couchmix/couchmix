#!/bin/bash
# Boot the opi6 factory image and its B slot on QEMU's generic ARM64 machine.
# Only the disposable roots get a serial console and a test init. GRUB, the
# kernel and initramfs are the ones the image builder shipped.
#
#   image/test-arm64-uefi.sh image/out/couchmix-launcher-opi6-*.img.xz
#
# Requires the sibling .slots directory and Debian's qemu-system-arm,
# qemu-efi-aarch64, fdisk, mtools, e2fsprogs, python3 and xz-utils.
set -euo pipefail
export PATH="$PATH:/usr/sbin:/sbin"
umask 077
here=$(cd "$(dirname "$0")" && pwd)
image=$(realpath "${1:?usage: image/test-arm64-uefi.sh IMAGE.img.xz}")
standby=${image%.img.xz}.slots/rootfs-b.img
firmware=${AAVMF_DIR:-/usr/share/AAVMF}
[[ $image == *.img.xz && -f "$image" && -f "$standby" ]] || {
    echo "Expected the factory image and its sibling .slots/rootfs-b.img" >&2
    exit 2
}

scratch=${TMPDIR:-${XDG_CACHE_HOME:-$HOME/.cache}/couchmix}
mkdir -p "$scratch"
work=$(mktemp -d "$scratch/aavmf.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
cd "$work"
xz -dc "$image" | dd of=disk.raw bs=4M conv=sparse status=none
read -r esp start_a start_b size < <(sfdisk --json disk.raw | python3 -c '
import json, sys
table = json.load(sys.stdin)["partitiontable"]
parts = table["partitions"]
if [p["name"] for p in parts] != ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"]:
    sys.exit("Expected the ARM64 UEFI A/B layout")
if parts[1]["size"] != parts[2]["size"]:
    sys.exit("Expected equal root partition sizes")
sector = table["sectorsize"]
print(*(p["start"] * sector for p in parts[:3]), parts[1]["size"] * sector)
')
[[ $(stat -c %s "$standby") == "$size" ]] || {
    echo "Expected a $size-byte ROOT_B image at $standby" >&2
    exit 2
}
card=disk.raw@@$esp
mtype -i "$card" ::/couchmix-boot.txt | grep -Fx 'board=opi6'
# As on a larger microSD card, the backup GPT starts out short of the end.
truncate -s +128M disk.raw

# The real initramfs must locate the right root by PARTUUID. Run the
# installed updater's checks on its mounted disk, before launching systemd.
cat >check-boot <<'INIT'
#!/bin/sh
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
test -d /sys/firmware/efi
test -d /sys/firmware/acpi/tables
/usr/local/libexec/couchmix-firstboot --grow-data
mount /data
mount /boot/couchmix-card
result=$(python3 -I - <<'VERIFY'
from pathlib import Path
import os
import runpy
backend = runpy.run_path("/usr/local/lib/couchmix-updater/board_slot.py")
status = backend["boot_status"]()
release = Path("/etc/couchmix-release").read_text().splitlines()
assert "BOARD=opi6" in release and f'SLOT={status["running"]}' in release, release
assert status["pending"] == "clear", status
assert status["trial"] == ("couchmix.trial=1" in Path("/proc/cmdline").read_text().split())
# The factory DATA volume starts at 128 MiB. Allow for ext4 metadata.
data = Path("/data")
fs = os.statvfs(data)
assert data.is_mount() and fs.f_blocks * fs.f_frsize >= 224 * 1024**2, fs
marker = data / ".couchmix-test-boots"
history = marker.read_text() if marker.exists() else ""
marker.write_text(history + status["running"])
confirm = Path("/boot/couchmix-card/confirm")
if confirm.exists():
    backend["run"]("confirm")
    confirm.unlink()
print("Couchmix booted", status["running"], "default", status["default"], "DATA", marker.read_text())
VERIFY
)
umount /boot/couchmix-card
umount /data
echo "$result"
busybox poweroff -f
INIT
chmod +x check-boot

install_test_root() {
    local offset=$1
    debugfs -R 'cat /boot/couchmix-slot.cfg' root.img >original.cfg
    sed '/^linux /s|$| console=ttyAMA0 init=/check-boot|' original.cfg >test.cfg
    grep -q ' init=/check-boot$' test.cfg
    debugfs -w -f - root.img <<'CMDS'
rm /boot/couchmix-slot.cfg
write test.cfg /boot/couchmix-slot.cfg
write check-boot /check-boot
CMDS
    dd if=root.img of=disk.raw bs=4M seek="$offset" oflag=seek_bytes conv=sparse,notrunc status=none
    rm root.img
}

history=
boot() {
    local wanted=$1 committed=$2 medium=${3:-USB}
    history+=$wanted
    local -a storage=(-device qemu-xhci -device 'usb-storage,drive=card,removable=on,bootindex=1')
    if [[ $medium == NVMe ]]; then
        storage=(-device 'nvme,drive=card,serial=couchmix,bootindex=1')
    fi
    # Use a fresh NVRAM store each time to require EFI/BOOT/BOOTAA64.EFI.
    cp "$firmware/AAVMF_VARS.fd" vars.fd
    if ! timeout 240 qemu-system-aarch64 -machine virt,accel=tcg -cpu max -m 2048 \
        -nographic -monitor none -nic none -no-reboot \
        -drive "if=pflash,format=raw,readonly=on,file=$firmware/AAVMF_CODE.fd" \
        -drive if=pflash,format=raw,file=vars.fd \
        -drive file=disk.raw,format=raw,if=none,id=card "${storage[@]}" </dev/null >boot.serial 2>&1 ||
        ! grep -Fq "Couchmix booted $wanted default $committed DATA $history" boot.serial ||
        grep -Fq 'Kernel panic' boot.serial; then
        tail -100 boot.serial >&2
        exit 1
    fi
    echo "PASS $medium booted ROOT_$wanted with default ROOT_$committed and DATA history $history"
}

dd if=disk.raw of=root.img bs=4M skip="$start_a" count="$size" iflag=skip_bytes,count_bytes conv=sparse status=none
install_test_root "$start_a"
boot A A
boot A A NVMe

cp --sparse=always "$standby" root.img
install_test_root "$start_b"
python3 - "$here/boards/opi6/slot.py" <<'PY'
from pathlib import Path
import runpy, sys
runpy.run_path(sys.argv[1])["write_env"](Path("trial"), committed_slot="A", trial_slot="B")
PY
mcopy -o -i "$card" trial ::/EFI/couchmix/grubenv
boot B A
boot A A
mcopy -o -i "$card" trial ::/EFI/couchmix/grubenv
touch confirm
mcopy -i "$card" confirm ::/confirm
boot B A
boot B B
# A simulated torn primary must still find B through the backup record.
echo 'incomplete' >torn
mcopy -o -i "$card" torn ::/EFI/couchmix/grubenv
boot B B
echo 'ARM64 UEFI boot, DATA growth and persistence, trial, fallback, confirmation and backup recovery passed.'
