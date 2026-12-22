#!/bin/bash
# image/check-rootfs.sh's half in the builder container: the image NAME in
# /img, decompressed into /work, its partitions mounted read-only, and
# check_rootfs.py run over them.
set -euo pipefail
NAME=${1:?usage: inside-check.sh NAME}
IMG=/work/$NAME.img
. /repo/image/loop.sh
trap 'detach_all; rm -f "$IMG"' EXIT

(cd /img && sha256sum -c "$NAME.img.xz.sha256")
# Factory images reserve a blank standby slot; keep those zeros sparse on the runner.
xz -dc -T0 "/img/$NAME.img.xz" | dd of="$IMG" bs=4M iflag=fullblock conv=sparse status=none
sfdisk -d "$IMG"
test "$(part_label)" = gpt
sgdisk -v "$IMG"
cpart=$(named_part COUCHMIX)
if [ -n "$(named_part COUCHMIX_USB)" ]; then
  test "$(named_part COUCHMIX_USB):$(named_part COUCHMIX_LIVE):$(part_count)" = 1:2:2
  mount_live_image
  for label in ROOT_A ROOT_B COUCHMIX DATA; do test -z "$(named_part "$label")"; done
  test -x /mnt/live/usr/local/libexec/couchmix-install-disk
  cmp /mnt/live/etc/couchmix/device.json /mnt/root/etc/couchmix/device.json
  grep -Eq '^PARTLABEL=COUCHMIX_USB[[:space:]]+/boot/couchmix-card[[:space:]]+vfat' /mnt/live/etc/fstab
  # Debian initramfs matches the kernel's root=PARTUUID case-sensitively.
  uuid=$(sfdisk --part-uuid "$IMG" 2)
  cfg=/mnt/card/EFI/BOOT/grub.cfg
  grep -Fq " root=PARTUUID=${uuid,,} " "$cfg"
  grep -Fxq "search --no-floppy --fs-uuid --set=root $(blkid -s UUID -o value "$live_root")" "$cfg"
  cmp "$cfg" /mnt/card/EFI/debian/grub.cfg
  cmp /mnt/card/EFI/BOOT/BOOTX64.EFI /mnt/root/usr/lib/shim/shimx64.efi.signed
  cmp /mnt/card/EFI/debian/shimx64.efi /mnt/card/EFI/BOOT/BOOTX64.EFI
  for path in /mnt/card/EFI/{BOOT,debian}; do
    cmp "$path/grubx64.efi" /mnt/root/usr/lib/grub/x86_64-efi-signed/grubx64.efi.signed
    cmp "$path/mmx64.efi" /mnt/root/usr/lib/shim/mmx64.efi.signed
  done
  boot_dir=/mnt/root/boot
elif [ -n "$cpart" ]; then
  root_part=$(named_part ROOT_A)
  read -r s n < <(part "${root_part:?missing ROOT_A}")
  loop root "$s" "$n" -r
  read -r s n < <(part "$cpart")
  loop card "$s" "$n" -r
  mkdir -p /mnt/root /mnt/card
  mnt -o ro,noload "$root" /mnt/root
  mnt -o ro "$card" /mnt/card
  boot_dir=/mnt/root/boot
  boot_part=$(named_part BOOT_A)
  if [ -n "$boot_part" ]; then
    read -r s n < <(part "$boot_part")
    loop boot "$s" "$n" -r
    mkdir -p /mnt/boot
    mnt -t vfat -o ro "$boot" /mnt/boot
    boot_dir=/mnt/boot
    [[ $cpart = 1 && $boot_part = 2 && $(named_part BOOT_B) = 3 && $root_part = 4 && $(named_part ROOT_B) = 5 && $(named_part DATA) = 6 ]]
    # The first verified OTA populates the standby partitions. Its B firmware
    # image is produced alongside the factory image during every build.
    cmp /mnt/boot/LICENCE.broadcom /mnt/root/usr/lib/raspi-firmware/LICENCE.broadcom
    if [[ -d /img/$NAME.slots ]]; then
      mtype -i "/img/$NAME.slots/boot-b.img" ::/LICENCE.broadcom | cmp - /mnt/boot/LICENCE.broadcom
      mtype -i "/img/$NAME.slots/boot-b.img" ::/cmdline.txt | grep -Ew 'root=PARTLABEL=ROOT_B'
    fi

  fi
  if grep -qx BOARD_FAMILY=rk3588 /mnt/root/etc/couchmix-release; then
    board=$(sed -n 's/^BOARD=//p' /mnt/root/etc/couchmix-release)
    vendor=$(sed -n 's/^UBOOT_TARGET=//p' "/repo/image/boards/$board/board.conf")
    test -n "$vendor"
    blobs=/mnt/root/usr/lib/linux-u-boot-vendor-$vendor
    read -r first _ < <(part 1)
    [[ $first -ge 32768 && $cpart = 1 && $root_part = 2 && $(named_part ROOT_B) = 3 && $(named_part DATA) = 4 ]]
    for spec in '64 idbloader.img' '16384 u-boot.itb'; do
      read -r sector name <<<"$spec"
      test -s "$blobs/$name"
      cmp -n "$(stat -c %s "$blobs/$name")" -i "0:$((sector * 512))" "$blobs/$name" "$IMG"
    done
    a=$(sfdisk --part-uuid "$IMG" 2)
    b=$(sfdisk --part-uuid "$IMG" 3)
    sed "s/@ROOT_A@/${a,,}/g;s/@ROOT_B@/${b,,}/g" /repo/image/families/rk3588/boot.cmd > /work/expected.cmd
    dumpimage -T script -p 0 -o /work/card.cmd /mnt/card/boot.scr
    # dumpimage retains the 8-byte script length table.
    cmp -i 8:0 /work/card.cmd /work/expected.cmd
    dumpimage -T script -p 0 -o /work/slot.cmd /mnt/root/boot/boot.scr
    grep -aFq 'setenv rootdev "PARTUUID=${cmx_target}"' /work/slot.cmd
    echo "Verified both raw Rockchip bootloader stages against the installed $board package"
  fi
  if grep -Eqx 'BOARD_FAMILY=(sm8550|sm8750|sky1)' /mnt/root/etc/couchmix-release; then
    [[ $cpart = 1 && $root_part = 2 && $(named_part ROOT_B) = 3 && $(named_part DATA) = 4 && $(part_count) = 4 ]]
    esp_type=$(sfdisk --part-type "$IMG" 1)
    [[ ${esp_type,,} = c12a7328-f81f-11d2-ba4b-00a0c93ec93b ]]
    cmp /mnt/card/EFI/BOOT/BOOTAA64.EFI /mnt/root/usr/local/lib/couchmix-updater/BOOTAA64.EFI
    cmp /mnt/card/EFI/BOOT/grub.cfg /mnt/root/usr/local/lib/couchmix-updater/grub.cfg.in
    cmp /mnt/card/EFI/debian/grub.cfg /mnt/root/usr/local/lib/couchmix-updater/grub.cfg.in
    a=$(sfdisk --part-uuid "$IMG" 2)
    b=$(sfdisk --part-uuid "$IMG" 3)
    grep -Fq "root_a_uuid=${a,,}" /mnt/card/EFI/couchmix/slots.cfg
    grep -Fq "root_b_uuid=${b,,}" /mnt/card/EFI/couchmix/slots.cfg
    grep -Fxq 'committed_slot=A' /mnt/card/EFI/couchmix/grubenv
    grep -Fxq 'trial_slot=' /mnt/card/EFI/couchmix/grubenv
    grep -Fxq 'backup_record=CMXA' /mnt/card/EFI/couchmix/backup.env
    echo "Verified ARM64 UEFI GRUB selector against the installed image"
  fi
  df -h /mnt/root /mnt/card
else
  echo "Missing Couchmix live or factory partitions" >&2
  exit 1
fi
# For running the image's ldd and python3 in a chroot; nothing in it is
# written (the mounts go over its directories).
mnt -t proc proc /mnt/root/proc
mnt --bind /dev /mnt/root/dev

args=(--root /mnt/root --boot "$boot_dir" --card /mnt/card --repo /repo)
[ -d "/img/$NAME.records" ] && args+=(--records "/img/$NAME.records")
[ -s "/img/$NAME.git-files.txt" ] && args+=(--git-files "/img/$NAME.git-files.txt")
echo
python3 /repo/image/check/check_rootfs.py "${args[@]}"
