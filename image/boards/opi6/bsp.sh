#!/bin/bash
# Orange Pi 6 boots from its own SPI UEFI firmware in ACPI mode.
set -euo pipefail
# shellcheck source=image/families/arm64-uefi/bsp.sh
source "$CM_REPO/image/families/arm64-uefi/bsp.sh"

kernel=linux-image-7.0.0-generic
deb=$(realpath "/tmp/couchmix-bsp/$kernel")
version=$(dpkg-deb -f "$deb" Version)
apt-get update -qq
apt-get install -y --no-install-recommends \
    initramfs-tools busybox grub-efi-arm64-bin grub-common alsa-ucm-conf alsa-utils \
    firmware-misc-nonfree/trixie-backports firmware-atheros/trixie-backports \
    firmware-brcm80211/trixie-backports firmware-iwlwifi/trixie-backports \
    firmware-mediatek/trixie-backports firmware-realtek/trixie-backports

# This kernel trusts the upstream wireless-regdb signers. Debian's default
# alternative has the same data signed with a different key. Select the
# database and its paired signature before generating the initramfs.
update-alternatives --set regulatory.db /lib/firmware/regulatory.db-upstream

# The builder's disks do not describe the target. Load the USB and NVMe root
# drivers and CIX display stack from the initramfs, ahead of the root mount.
echo FSTYPE=ext4 >/etc/initramfs-tools/conf.d/couchmix-root
printf '%s\n' sd_mod usb_storage uas nvme linlon_dp trilin_dpsub panthor >>/etc/initramfs-tools/modules
apt-get install -y --no-install-recommends "$deb"
test -s "/boot/initrd.img-${kernel#linux-image-}"
test -s /usr/lib/firmware/arm/mali/arch12.8/mali_csffw.bin
install_arm64_grub
python3 "$CM_REPO/image/install-blank-cursor.py" /usr/share/icons

# The firmware's available I2S links determine ALSA PCM numbering. Discover
# HDMI outputs through their jack controls instead of assuming a card index.
install -D -m 644 -t /usr/share/alsa/ucm2/conf.d/cix_sky1 "$CM_REPO/image/boards/opi6/ucm2/"*.conf
install -D -m 644 -t /etc/wireplumber/wireplumber.conf.d \
    "$CM_REPO/image/boards/opi6/60-couchmix-opi6-hdmi.conf"

# Console performance tuning: disable EAS on wall power, 64 KiB contpte mTHP,
# LZ4 ZRAM swap, flash storage queues, and PipeWire-only RT limits.
install -D -m 644 -t /etc/sysctl.d "$CM_REPO/image/boards/opi6/60-couchmix-opi6-perf.conf"
install -D -m 644 -t /etc/udev/rules.d "$CM_REPO/image/boards/opi6/65-couchmix-opi6-storage.rules"
install -D -m 644 -t /etc/systemd/system/user@.service.d "$CM_REPO/image/boards/opi6/50-couchmix-rt.conf"
install -D -m 644 -t /etc/systemd/user.conf.d "$CM_REPO/image/boards/opi6/50-couchmix-user-limits.conf"
install -D -m 644 -t /etc/systemd/user/pipewire.service.d "$CM_REPO/image/boards/opi6/50-couchmix-rt.conf"
install -D -m 644 -t /etc/systemd/user/pipewire-pulse.service.d "$CM_REPO/image/boards/opi6/50-couchmix-rt.conf"
install -D -m 755 "$CM_REPO/image/boards/opi6/couchmix-opi6-tune.sh" /usr/local/libexec/couchmix-opi6-tune
install -D -m 644 -t /etc/systemd/system "$CM_REPO/image/boards/opi6/couchmix-opi6-tune.service"
mkdir -p /etc/systemd/system/multi-user.target.wants
ln -sf ../couchmix-opi6-tune.service /etc/systemd/system/multi-user.target.wants/couchmix-opi6-tune.service

# Install the verified package before adding the vendor index. Only that
# exact kernel may resolve from CIX. Mesa and firmware come from Debian.
install -D -m 644 "$CM_REPO/image/keys/cix.gpg" /usr/share/keyrings/couchmix-cix.gpg
echo 'deb [signed-by=/usr/share/keyrings/couchmix-cix.gpg] https://archive.cixtech.com/debian trixie main' \
    >/etc/apt/sources.list.d/cix.list
{
    printf 'Package: %s\nPin: version %s\nPin-Priority: 990\n\n' "$kernel" "$version"
    printf 'Package: *\nPin: origin archive.cixtech.com\nPin-Priority: -1\n'
} >/etc/apt/preferences.d/60-couchmix-cix
install -D -m 644 "$CM_REPO/image/boards/opi6/sources" /usr/share/doc/couchmix-bsp/sources
