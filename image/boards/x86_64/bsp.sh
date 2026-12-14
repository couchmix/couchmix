#!/bin/bash
# Runs in the target root with service starts disabled. Kernels and signed
# EFI binaries follow Debian's security updates on every fresh release build.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
board_dir=$CM_REPO/image/boards/x86_64
# shellcheck source=image/families/lib.sh
source "$CM_REPO/image/families/lib.sh"
# Track Debian trixie-backports for the signed PC kernel and firmware so newer
# x86_64 Wi-Fi/BT cards (e.g. MediaTek MT7902) and GPUs work out of the box.
cat >/etc/apt/preferences.d/55-couchmix-x86-hardware <<'PIN'
Package: src:linux:any src:linux-signed-amd64:any src:linux-base:any src:firmware-nonfree:any
Pin: release o=Debian Backports,n=trixie-backports
Pin-Priority: 990
PIN
apt-get update -qq
apt-get install -y --no-install-recommends \
    linux-image-amd64 initramfs-tools busybox amd64-microcode intel-microcode firmware-amd-graphics \
    firmware-intel-graphics firmware-intel-misc firmware-misc-nonfree firmware-sof-signed \
    firmware-intel-sound firmware-atheros firmware-brcm80211 firmware-iwlwifi firmware-mediatek \
    firmware-realtek alsa-ucm-conf alsa-topology-conf mesa-va-drivers intel-media-va-driver \
    shim-signed grub-efi-amd64-signed grub-common efibootmgr pkexec
for pkg in linux-image-amd64 firmware-mediatek; do
    ver=$(dpkg-query -W -f='${Version}' "$pkg")
    if [[ $ver != *~bpo13+* ]]; then
        printf 'Expected Debian trixie-backports %s for x86_64, but apt installed %s.\n' "$pkg" "$ver" >&2
        exit 1
    fi
done
install -D -m 644 "$board_dir/grub.cfg.in" /usr/local/lib/couchmix-updater/grub.cfg.in
install -D -o root -g root -m 0755 "$board_dir/couchmix-x86-tune.sh" /usr/local/libexec/couchmix-x86-tune
install_rootfs_tree "$board_dir/rootfs"
systemctl --no-reload enable couchmix-x86-tune.service
# The pristine image is also the OTA payload. Every installed slot carries
# the marker, independently of the first-boot actions of the live installer.
install -d /var/lib/couchmix
touch /var/lib/couchmix/installed-to-disk
# Debian generated an initramfs without knowledge of the console's drives.
# Include USB, NVMe and SATA even when building in a virtual machine.
grep -q '^MODULES=most$' /etc/initramfs-tools/initramfs.conf
# Include both vendors' early microcode on an image shared by Intel and AMD.
echo 'AMD64UCODE_INITRAMFS=early' >> /etc/default/amd64-microcode
printf 'IUCODE_TOOL_INITRAMFS=early\nIUCODE_TOOL_SCANCPUS=no\n' >> /etc/default/intel-microcode
update-initramfs -u -k all
python3 /usr/local/lib/couchmix-updater/board_slot.py configure-boot /boot A
