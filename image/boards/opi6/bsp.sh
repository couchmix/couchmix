#!/bin/bash
# Orange Pi 6 boots from its own SPI UEFI firmware in ACPI mode.
set -euo pipefail
# shellcheck source=image/families/arm64-uefi/bsp.sh
source "$CM_REPO/image/families/arm64-uefi/bsp.sh"

kernel=linux-image-7.0.14-couchmix-opi6
deb=$(realpath "/tmp/couchmix-bsp/$kernel")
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
# drivers and stage the CIX display/GPU stack in the initramfs ahead of root.
echo FSTYPE=ext4 >/etc/initramfs-tools/conf.d/couchmix-root
printf '%s\n' sd_mod usb_storage uas nvme linlon_dp trilin_dpsub panthor >>/etc/initramfs-tools/modules
install -D -m 644 -t /etc/modprobe.d "$CM_REPO/image/boards/opi6/couchmix-opi6.conf"
install -D -m 755 "$CM_REPO/image/boards/opi6/couchmix-opi6-initramfs-hook" \
    /etc/initramfs-tools/hooks/couchmix-opi6

apt-get install -y --no-install-recommends "$deb"
test -s "/boot/initrd.img-${kernel#linux-image-}"
test -s /usr/lib/firmware/arm/mali/arch12.8/mali_csffw.bin
install_arm64_grub
python3 "$CM_REPO/image/install-blank-cursor.py" /usr/share/icons

# Select the connected Linlon DRM engine and Panthor render node before
# /etc/profile.d/couchmix-session.sh launches labwc.
install -D -m 644 "$CM_REPO/image/boards/opi6/couchmix-opi6-display.sh" \
    /etc/profile.d/couchmix-opi6-display.sh

# Probe Linlon display, Mali-G720 GPU, and the deferred M.2 E-key wireless host
# in order on both A and B slots before labwc, NetworkManager, and tuning start.
install -D -m 755 "$CM_REPO/image/boards/opi6/couchmix-opi6-stage.sh" \
    /usr/local/libexec/couchmix-opi6-stage
install -D -m 644 -t /etc/systemd/system "$CM_REPO/image/boards/opi6/couchmix-opi6-stage.service"
mkdir -p /etc/systemd/system/multi-user.target.wants
ln -sf ../couchmix-opi6-stage.service /etc/systemd/system/multi-user.target.wants/couchmix-opi6-stage.service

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
ln -sf ../couchmix-opi6-tune.service /etc/systemd/system/multi-user.target.wants/couchmix-opi6-tune.service

install -D -m 644 "$CM_REPO/image/boards/opi6/sources" /usr/share/doc/couchmix-bsp/sources
