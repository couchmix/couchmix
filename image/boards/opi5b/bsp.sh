#!/bin/bash
# Run inside the target root, after assembling the common Debian userspace.
set -euo pipefail
opi5b_dir=$CM_REPO/image/boards/opi5b
# shellcheck source=image/families/rk3588/bsp.sh
source "$CM_REPO/image/families/rk3588/bsp.sh"
# The 5B DTB already enables the WLAN power GPIO, Bluetooth and UART9.
install_rk3588_kernel orangepi5b rk3588s-orangepi-5b

# Install the verified unmodified Rockchip AP6275P Wi-Fi/BT firmware files.
# bcmdhd ignores config_path=config.txt (deriving config_<fw>.txt instead), so
# no separate config.txt is needed or shipped.
firmware=/usr/lib/firmware
install -d "$firmware/ap6275p" "$firmware/brcm"
install -m644 /tmp/couchmix-bsp/ap6275p-fw "$firmware/ap6275p/fw_bcm43752a2_pcie_ag.bin"
install -m644 /tmp/couchmix-bsp/ap6275p-clm "$firmware/ap6275p/clm_bcm43752a2_pcie_ag.blob"
install -m644 /tmp/couchmix-bsp/ap6275p-nvram "$firmware/ap6275p/nvram_ap6275p.txt"
install -m644 /tmp/couchmix-bsp/ap6275p-bt "$firmware/ap6275p/BCM4362A2.hcd"
ln -sf nvram_ap6275p.txt "$firmware/ap6275p/nvram_AP6275P.txt"
ln -sf ../ap6275p/BCM4362A2.hcd "$firmware/brcm/BCM4362A2.hcd"
install_rootfs_tree "$opi5b_dir/rootfs"

# Use Armbian's UART speed and chipset settings, unblocking Bluetooth by
# type because rfkill indices can change with driver probe order.
install -m644 "$opi5b_dir/couchmix-ap6275p-bluetooth.service" /usr/lib/systemd/system/
install -m644 "$opi5b_dir/70-couchmix-ap6275p.rules" /usr/lib/udev/rules.d/
systemctl --no-reload enable couchmix-ap6275p-bluetooth.service

# Upstream sets the OTG controller to host mode for USB2 peripherals.
install -m644 /tmp/rk3588-cli/lib/systemd/system/orangepi5-usb2-init.service /usr/lib/systemd/system/
systemctl --no-reload add-wants multi-user.target orangepi5-usb2-init.service

doc=/usr/share/doc/couchmix-firmware-ap6275p
install -D -m644 "$opi5b_dir/LICENSE.rockchip" "$doc/copyright"
install -m644 "$opi5b_dir/provenance" "$doc/provenance"
