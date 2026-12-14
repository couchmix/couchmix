#!/bin/bash
# Assemble the 16 KiB BCM2712 kernel and firmware for Pi 5, Pi 500 and CM5.
set -euo pipefail
board=$CM_REPO/image/boards/pi5
bsp=/tmp/couchmix-bsp
boot=/boot/firmware
mkdir -p "$boot"
# Debian's fsck hook cannot infer a slot's filesystem from the build chroot.
# Both installed roots are ext4.
install -d /etc/initramfs-tools/conf.d
echo FSTYPE=ext4 > /etc/initramfs-tools/conf.d/couchmix-root
apt-get update -qq
# The pi-bluetooth metapackage requires raspberrypi-sys-mods, which would
# install Raspberry Pi OS provisioning. Install its hardware files below.
debs=()
while IFS=$'\t' read -r package version arch digest size file upstream; do
    [[ $package != package && $package != pi-bluetooth ]] || continue
    debs+=("$bsp/files/$file")
done <"$board/bsp.lock"
apt-get install -y --no-install-recommends initramfs-tools busybox "${debs[@]}"
install -D -m 644 "$CM_REPO/image/keys/raspberrypi.gpg" /usr/share/keyrings/couchmix-raspberrypi.gpg
echo 'deb [signed-by=/usr/share/keyrings/couchmix-raspberrypi.gpg] https://archive.raspberrypi.com/debian trixie main' \
    >/etc/apt/sources.list.d/raspberrypi.list
{
    for deb in "${debs[@]}"; do
        printf 'Package: %s\nPin: version %s\nPin-Priority: 990\n\n' \
            "$(dpkg-deb -f "$deb" Package)" "$(dpkg-deb -f "$deb" Version)"
    done
    printf 'Package: *\nPin: origin archive.raspberrypi.com\nPin-Priority: -1\n'
} > /etc/apt/preferences.d/60-couchmix-raspberrypi
bt=/tmp/pi-bluetooth
dpkg-deb -x "$bsp/pi-bluetooth" "$bt"
# The BCM2712 device tree attaches the controller to the kernel serdev
# driver. Run the vendor's BDADDR/SCO setup once that driver exposes its HCI.
install -m 755 "$bt/usr/bin/bthelper" /usr/bin/
install -m 644 "$board/bthelper@.service" /usr/lib/systemd/system/
install -m 644 "$board/90-pi-bluetooth.rules" /usr/lib/udev/rules.d/
cp -a "$bt/usr/share/doc/pi-bluetooth" /usr/share/doc/
install -m 644 "$board/70-couchmix-vcio.rules" /etc/udev/rules.d/
install -D -m 644 "$board/sources" /usr/share/doc/couchmix-bsp/sources
# The vendor hooks populate the kernel, matching initramfs, DTBs and overlays.
# BCM2712 uses the on-board EEPROM for early boot; the older SoCs' GPU
# firmware is kept under its package path and omitted from each FAT slot.
rm -f "$boot"/bootcode.bin "$boot"/start*.elf "$boot"/fixup*.dat
install -m 644 /usr/lib/raspi-firmware/LICENCE.broadcom "$boot/LICENCE.broadcom"
for f in kernel_2712.img initramfs_2712 bcm2712-rpi-5-b.dtb bcm2712-rpi-500.dtb bcm2712-rpi-cm5-cm5io.dtb \
         overlays/overlay_map.dtb overlays/vc4-kms-v3d-pi5.dtbo; do
    test -s "$boot/$f" || { echo "Missing Pi boot file $f" >&2; exit 1; }
done
kernels=(/boot/vmlinuz-*-rpi-2712)
[[ ${#kernels[@]} = 1 ]]
abi=${kernels[0]#/boot/vmlinuz-}
cmp "${kernels[0]}" "$boot/kernel_2712.img"
cmp "/boot/initrd.img-$abi" "$boot/initramfs_2712"
lsinitramfs "$boot/initramfs_2712" >/tmp/pi-initrd-files
for binary in fsck fsck.ext4; do grep -Eq "^(usr/)?sbin/${binary//./[.]}$" /tmp/pi-initrd-files; done
grep -Fxq CONFIG_ARM64_16K_PAGES=y "/boot/config-$abi"
test -z "$(find "$boot" ! -type f ! -type d -print -quit)"
for model in 5-model-b 5-compute-module 500; do
    wifi=/usr/lib/firmware/brcm/brcmfmac43455-sdio.raspberrypi,$model
    for suffix in bin clm_blob txt; do test -s "$wifi.$suffix"; done
    test -s "/usr/lib/firmware/brcm/BCM4345C0.raspberrypi,$model.hcd"
done
cat >"$boot/config.txt" <<'CONFIG'
[all]
arm_64bit=1
arm_boost=1
disable_splash=1
disable_overscan=1
auto_initramfs=1
dtoverlay=vc4-kms-v3d
disable_fw_kms_setup=1
max_framebuffers=2
dtparam=audio=on

[cm5]
dtoverlay=dwc2,dr_mode=host
CONFIG
read -r boot_args < /boot/couchmix-args
echo "root=PARTLABEL=ROOT_A rootfstype=ext4 rootwait ro $boot_args cgroup_enable=memory video=HDMI-A-1:1920x1080@60" > "$boot/cmdline.txt"
