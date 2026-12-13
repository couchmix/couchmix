#!/bin/bash
set -euo pipefail
source "$CM_REPO/image/families/rk3588/bsp.sh"
install_rk3588_kernel rock-5c rk3588s-rock-5c

bsp=/tmp/couchmix-bsp
firmware=/tmp/aic-firmware
dpkg-deb -x "$bsp/aic8800-firmware" "$firmware"
install -d /usr/lib/firmware/aic8800_fw
cp -a "$firmware/lib/firmware/aic8800_fw/USB" /usr/lib/firmware/aic8800_fw/
cp -a "$firmware/usr/share/doc/aic8800-firmware" /usr/share/doc/
install -D -m 644 "$bsp/modules/copyright" /usr/share/doc/aic8800-usb-driver/copyright
abi=$(basename "$(readlink -f /boot/Image)")
abi=${abi#vmlinuz-}
modules=/usr/lib/modules/$abi/updates/dkms
install -d "$modules"
for mod in aic_load_fw_usb aic8800_fdrv_usb aic_btusb_usb; do
    install -m 644 "$bsp/modules/$mod.ko" "$modules/"
    [[ $(modinfo -F vermagic "$modules/$mod.ko") = "$abi "* ]]
done
depmod "$abi"
for mod in aic_load_fw_usb aic8800_fdrv_usb aic_btusb_usb; do
    modprobe --set-version "$abi" --show-depends "$mod"
done

install_rootfs_tree "$CM_REPO/image/boards/rock5c/rootfs"
