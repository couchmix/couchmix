#!/bin/bash
# Exercise the actual boot.cmd under Debian's U-Boot in QEMU, using files only.
set -euo pipefail
export PATH="/usr/sbin:$PATH"
here=$(cd "$(dirname "$0")" && pwd)
board=${1:?usage: test-selector.sh rock5c|opi5b}
case "$board" in rock5c|opi5b) ;; *) echo "unknown RK3588 board: $board" >&2; exit 2 ;; esac
tool=$here/../../boards/$board/slot.py
bios=${UBOOT_ROM:-/usr/lib/u-boot/qemu-x86/u-boot.rom}
[ -f "$bios" ] || { echo "Missing $bios (Debian u-boot-qemu)" >&2; exit 1; }
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
truncate -s 112M disk.img
sfdisk --quiet disk.img <<'GPT'
label: gpt
size=32MiB, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name=COUCHMIX, attrs=LegacyBIOSBootable
size=32MiB, type=L, name=ROOT_A
size=32MiB, type=L, name=ROOT_B
GPT
mkdir card
"$tool" init-card card "$(sfdisk --part-uuid disk.img 2)" "$(sfdisk --part-uuid disk.img 3)"
truncate -s 32M fat.img
mkfs.vfat fat.img >/dev/null
mcopy -i fat.img card/* ::
# The first aligned partition begins at 1 MiB. Inject synthetic filesystems
# into the regular file only. Each root echoes its identity and returns,
# simulating a kernel failing so the selector must reset.
dd if=fat.img of=disk.img bs=1M seek=1 conv=notrunc status=none
start=33
for slot in A B; do
    mkdir -p "root-$slot/boot"
    boot_dir=root-$slot/boot
    printf 'rootdev=UUID=initial\nfdtfile=%s.dtb\n' "$board" >"$boot_dir/armbianEnv.txt"
    # Keep the vendor environment/bootargs interface; stand in for the kernel
    # with an observable handoff so we can check the exact device identifiers.
    cat >"$boot_dir/boot.cmd" <<'BOOT'
load ${devtype} ${devnum}:${distro_bootpart} 0x09000000 /boot/armbianEnv.txt
env import -t 0x09000000 ${filesize}
setenv bootargs "root=${rootdev} ${extraboardargs}"
echo SENTINEL ${fdtfile} ${bootargs}
BOOT
    "$tool" configure-boot "$boot_dir" "$slot"
    truncate -s 32M root.img
    mkfs.ext4 -q -F -d "root-$slot" root.img
    dd if=root.img of=disk.img bs=1M seek="$start" conv=notrunc status=none
    start=$((start + 32))
done

boot() {
    local slot=$1 trial=$2 access=${3:-off}
    # Advance U-Boot's clocks with guest instructions so scheduling pauses
    # on a busy CI runner don't advance the guest timers. Keep a host deadline.
    local rc
    timeout 30 qemu-system-x86_64 -icount shift=3,sleep=off -rtc clock=vm \
        -machine pc -m 512 -nographic -nic none -monitor none \
        -no-reboot -bios "$bios" -drive "file=disk.img,format=raw,if=virtio,readonly=$access" >serial.log 2>&1 || {
        rc=$?
        cat serial.log >&2
        exit "$rc"
    }
    local num=2 uuid
    [[ $slot = A ]] || num=3
    uuid=$(sfdisk --part-uuid disk.img "$num")
    local flags="couchmix.trial=$trial couchmix.slot=$slot couchmix.spike_trial=$trial couchmix.spike_slot=$slot"
    if ! grep -Fq "SENTINEL $board.dtb root=PARTUUID=${uuid,,} $flags" serial.log; then
        cat serial.log >&2
        exit 1
    fi
    echo "Reached ROOT_$slot (trial=$trial)"
}
record() {
    printf '%s' "$2" >record
    mcopy -o -i disk.img@@1M record "::/$1.env"
}

boot A 0
record try CMXB
# An unreadable or unwritable one-shot record must never arm a new slot.
boot A 0 on
boot B 1
boot A 0
record try CMXB
boot B 1
# Linux confirms the healthy trial in both records before another OTA can write A.
record default CMXB
record backup CMXB
boot B 0
record try CMXA
boot A 1
boot B 0
record try CMXAB
boot B 0
# A torn primary after an update of A must still select the confirmed B.
record default CMX
boot B 0
