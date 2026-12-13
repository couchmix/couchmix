#!/bin/bash
# Populate fixed-size slots straight from the assembled tree. The pristine
# A image doubles as the live install payload; it cannot include USB state.
set -euo pipefail
root=${1:?rootfs} record=${2:?records}
repo=$(cd "$(dirname "$0")/.." && pwd)
if [[ -z ${PACKER:-} ]]; then
    source "$repo/image/boards/${BOARD:?}/board.conf"
fi
slots=/out/$OUT_NAME.slots
work=/work/pack
mkdir -p "$slots" "$work"
slot_tool=$repo/image/boards/$BOARD/slot.py
profile=$root/etc/couchmix/device.json
read -r has_boot_slot grow_data install_method < <(python3 -c '
import json, sys
p = json.load(open(sys.argv[1]))
print(int("BOOT" in p["boot"]["slots"]), int(p["boot"].get("grow_data", True)), p["install"]["method"])
' "$profile")
base_release=$work/base-release
cp "$root/etc/couchmix-release" "$base_release"
cp "$root/etc/fstab" "$work/binds"
ext4() {
    local image=$1 label=$2 size=$3
    # On a retry an old larger file can still contain data outside the new
    # filesystem's allocated blocks. Start with a new sparse file.
    truncate -s 0 "$image"
    truncate -s "$size" "$image"
    mkfs.ext4 -q -F -m 1 -L "$label" -d "$root" "$image"
    e2fsck -fn "$image"
}
if [[ $has_boot_slot == 1 ]]; then
    # Firmware is its own A/B partition. Leave an empty mountpoint in each root.
    firmware=$work/pi-firmware
    mv "$root/boot/firmware" "$firmware"
    install -d -m 755 "$root/boot/firmware"
fi
if [[ $install_method == fastboot ]]; then
    # Only Fastboot repair writes both pristine roots from the same build.
    # The first boot can then reset the selector without replacing the ESP.
    cat /proc/sys/kernel/random/uuid >"$root/etc/couchmix/fastboot-pending"
fi
for slot in A B; do
    cp "$base_release" "$root/etc/couchmix-release"
    printf 'LAYOUT=ab\nSLOT=%s\n' "$slot" >>"$root/etc/couchmix-release"
    {
        echo "PARTLABEL=ROOT_$slot / ext4 defaults,noatime 0 1"
        if [[ $has_boot_slot == 1 ]]; then
            echo "PARTLABEL=BOOT_$slot /boot/firmware vfat noauto,defaults,noatime,fmask=0133,dmask=0022 0 2"
        fi
        echo 'PARTLABEL=COUCHMIX /boot/couchmix-card vfat noauto,defaults,noatime,umask=0077 0 2'
        if [[ $grow_data == 0 ]]; then
            echo 'PARTLABEL=DATA /data ext4 noauto,defaults,noatime 0 2'
        else
            echo 'PARTLABEL=DATA /data ext4 noauto,defaults,noatime,x-systemd.requires=couchmix-grow-data.service 0 0'
        fi
        cat "$work/binds"
    } > "$root/etc/fstab"
    if [[ $has_boot_slot == 1 ]]; then
        boot_image=$slots/boot.img
        [[ $slot == A ]] || boot_image=$slots/boot-b.img
        python3 "$repo/image/boards/$BOARD/pack.py" boot "$firmware" "$slot" "$boot_image"
    else
        python3 "$slot_tool" configure-boot "$root/boot" "$slot"
    fi
    image=$slots/rootfs.img
    [[ $slot = A ]] || image=$slots/rootfs-b.img
    ext4 "$image" "ROOT_$slot" 4G
done
case "${PACKER:?}" in
    x86_64)
        img=$work/live.img
        table=live-gpt.json
        source "$repo/image/boards/$BOARD/pack.sh"
        ;;
    pi5)
        img=$work/card.img
        table=gpt.json
        python3 "$repo/image/boards/$BOARD/pack.py" factory "$slots" "$img"
        ;;
    rk3588)
        img=$work/card.img
        table=gpt.json
        python3 "$repo/image/families/rk3588/pack.py" "$BOARD" "$root" "$slots/rootfs.img" "$img"
        ;;
    arm64-uefi)
        img=$work/card.img
        table=gpt.json
        python3 "$repo/image/families/arm64-uefi/pack.py" factory "$BOARD" "$root" "$slots/rootfs.img" "$img"
        ;;
    *) echo "No disk layout for packer: $PACKER (board $BOARD)" >&2; exit 1 ;;
esac
sgdisk -v "$img"
sfdisk --json "$img" >"$record/$table"
xz -T0 -3 -c "$img" >"/out/$OUT_NAME.img.xz.part"
mv "/out/$OUT_NAME.img.xz.part" "/out/$OUT_NAME.img.xz"
(cd /out && sha256sum "$OUT_NAME.img.xz" >"$OUT_NAME.img.xz.sha256")
echo "raw $(stat -c %s "$img") bytes"
