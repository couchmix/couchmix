#!/bin/bash
# Run inside the target root, after assembling the common Debian userspace.
set -euo pipefail
board_dir=$CM_REPO/image/boards/odin3
# shellcheck source=image/families/lib.sh
source "$CM_REPO/image/families/lib.sh"
# shellcheck source=image/families/sm8750/bsp.sh
source "$CM_REPO/image/families/sm8750/bsp.sh"
install_sm8750_kernel qcom/cq8725s-ayn-odin3.dtb

# Install redistributable Qualcomm SM8750 GPU/VPU firmware from Debian
# firmware-nonfree (20261124-1, upstream linux-firmware) and the compiled
# BSD-3-Clause AYN AudioReach topology. Device-signed AYN DSP/ZAP/speaker and
# WCN7860 Wi-Fi/BT blobs are NOT shipped in the image; they are extracted
# locally on first boot from the device's own read-only factory UFS partitions
# into /data/system/firmware.
bsp=/tmp/couchmix-bsp
firmware=/usr/lib/firmware
doc=/usr/share/doc/couchmix-firmware-odin3
install -d "$firmware/qcom/sm8750" "$firmware/ath12k" "$doc"
dpkg-deb --fsys-tarfile "$bsp/firmware-qcom-soc" | tar -x --strip-components=4 -C "$firmware" -- \
    ./usr/lib/firmware/qcom/gen80000_aqe.fw \
    ./usr/lib/firmware/qcom/gen80000_gmu.bin \
    ./usr/lib/firmware/qcom/gen80000_sqe.fw \
    ./usr/lib/firmware/qcom/vpu/vpu35_p4_s7.mbn \
    ./usr/lib/firmware/qcom/vpu/vpu35_p4.mbn
install -m 0644 "$bsp/modules/SM8750-AYN-tplg.bin" "$firmware/qcom/sm8750/SM8750-AYN-tplg.bin"
find "$firmware/qcom" -type f -exec chmod 0644 {} +

# Symlink device-extracted firmware trees onto persistent /data.
ln -sfn /data/system/firmware/qcom/sm8750/ayn "$firmware/qcom/sm8750/ayn"
ln -sfn /data/system/firmware/qcom/sm8750/ayn/odin3/gen80000_zap.mbn \
    "$firmware/qcom/sm8750/gen80000_zap.mbn"
ln -sfn /data/system/firmware/ath12k/WCN7860 "$firmware/ath12k/WCN7860"
ln -sfn /data/system/firmware/qca "$firmware/qca"

install -D -m 0644 "$board_dir/provenance" "$doc/provenance"
dpkg-deb --fsys-tarfile "$bsp/firmware-qcom-soc" | tar -xO ./usr/share/doc/firmware-qcom-soc/copyright > "$doc/firmware-qcom-soc.copyright"
chmod 0644 "$doc/firmware-qcom-soc.copyright"
install -m 0644 "$bsp/modules/audioreach-topology.copyright" "$doc/audioreach-topology.copyright"

# Install board helpers and static /etc + ALSA UCM2 configs (udev rules,
# SDL gamepad mapping, OLED backlight clamp, RT-isolated PipeWire drop-ins,
# initramfs firmware hook, and systemd services).
install -D -o root -g root -m 0755 "$board_dir/extract-firmware.py" \
    /usr/local/libexec/couchmix-odin3-firmware
install -D -o root -g root -m 0755 "$board_dir/tune-odin3.py" \
    /usr/local/libexec/couchmix-odin3-tune
install_rootfs_tree "$board_dir/rootfs"

# Wire AYN SM8750 ALSA UCM2 card entrypoints (both DT and UEFI card names).
install -d /usr/share/alsa/ucm2/conf.d/sm8750
ln -sfn ../../AYN/SM8750/SM8750-AYN.conf /usr/share/alsa/ucm2/conf.d/sm8750/SM8750-AYN.conf
ln -sfn ../../AYN/SM8750/SM8750-AYN.conf /usr/share/alsa/ucm2/conf.d/sm8750/ayn-AYNOdin3-.conf

systemctl enable \
    couchmix-odin3-firmware.service \
    couchmix-odin3-backlight.service \
    couchmix-odin3-tune.service

abi=$(basename "$(readlink -f /boot/Image)")
abi=${abi#vmlinuz-}
update-initramfs -u -k all
test -s "/boot/initrd.img-$abi"
python3 /usr/local/lib/couchmix-updater/board_slot.py configure-boot /boot A
