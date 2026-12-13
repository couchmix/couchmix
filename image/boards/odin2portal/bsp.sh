#!/bin/bash
# Run inside the target root, after assembling the common Debian userspace.
set -euo pipefail
board_dir=$CM_REPO/image/boards/odin2portal
# shellcheck source=image/families/lib.sh
source "$CM_REPO/image/families/lib.sh"
# shellcheck source=image/families/sm8550/bsp.sh
source "$CM_REPO/image/families/sm8550/bsp.sh"
install_sm8550_kernel qcom/qcs8550-ayn-odin2portal.dtb

# Install redistributable Qualcomm SM8550 / WCN7850 firmware from Debian
# firmware-nonfree (20261019-1, upstream linux-firmware) and the compiled
# BSD-3-Clause AYN AudioReach topology. Device-signed AYN blobs (ADSP, CDSP,
# GPU ZAP, AW883xx ACF) are NOT shipped in the image; they are extracted
# locally on first boot from the device's own read-only factory UFS partitions
# into /data/system/firmware.
bsp=/tmp/couchmix-bsp
firmware=/usr/lib/firmware
doc=/usr/share/doc/couchmix-firmware-odin2portal
install -d "$firmware/qcom/sm8550" "$doc"
dpkg-deb --fsys-tarfile "$bsp/firmware-qcom-soc" | tar -x --strip-components=4 -C "$firmware" -- \
    ./usr/lib/firmware/qcom/a740_sqe.fw \
    ./usr/lib/firmware/qcom/gmu_gen70200.bin \
    ./usr/lib/firmware/qcom/vpu/vpu30_p4_s7.mbn \
    ./usr/lib/firmware/qcom/vpu/vpu30_p4.mbn
dpkg-deb --fsys-tarfile "$bsp/firmware-atheros" | tar -x --strip-components=4 -C "$firmware" -- \
    ./usr/lib/firmware/ath12k/WCN7850/hw2.0/amss.bin \
    ./usr/lib/firmware/ath12k/WCN7850/hw2.0/m3.bin \
    ./usr/lib/firmware/ath12k/WCN7850/hw2.0/board-2.bin \
    ./usr/lib/firmware/qca/hmtbtfw20.tlv \
    ./usr/lib/firmware/qca/hmtnv20.b10f \
    ./usr/lib/firmware/qca/hmtnv20.b112 \
    ./usr/lib/firmware/qca/hmtnv20.b201 \
    ./usr/lib/firmware/qca/hmtnv20.b202 \
    ./usr/lib/firmware/qca/hmtnv20.bin
install -m 0644 "$bsp/modules/AYN-Odin2-tplg.bin" "$firmware/qcom/sm8550/AYN-Odin2-tplg.bin"
ln -sfn AYN-Odin2-tplg.bin "$firmware/qcom/sm8550/QCS8550-AYN-ODIN2-tplg.bin"
find "$firmware/qcom" "$firmware/ath12k" "$firmware/qca" -type f -exec chmod 0644 {} +
ln -sfn /data/system/firmware/qcom/sm8550/ayn "$firmware/qcom/sm8550/ayn"

# Install AYN Odin 2 ALSA UCM2 definitions (speakers, headphone jack, USB-C DP audio).
ucm_tmp=/tmp/ayn-ucm
mkdir -p "$ucm_tmp"
tar -xzf /tmp/couchmix-bsp/ayn-alsa-ucm-conf --strip-components=1 -C "$ucm_tmp"
install -d /usr/share/alsa/ucm2/AYN/Odin2 /usr/share/alsa/ucm2/conf.d/sm8550
install -m 0644 "$ucm_tmp/ucm2/AYN/Odin2/AYN-Odin2.conf" "$ucm_tmp/ucm2/AYN/Odin2/HiFi.conf" \
    /usr/share/alsa/ucm2/AYN/Odin2/
ln -sfn ../../AYN/Odin2/AYN-Odin2.conf /usr/share/alsa/ucm2/conf.d/sm8550/AYN-Odin2.conf
ln -sfn ../../AYN/Odin2/AYN-Odin2.conf /usr/share/alsa/ucm2/conf.d/sm8550/ayn-AYNOdin2-.conf
ln -sfn ../../AYN/Odin2/AYN-Odin2.conf /usr/share/alsa/ucm2/conf.d/sm8550/ayn-AYNOdin2Portal-.conf
install -D -m 0644 "$ucm_tmp/LICENSE" /usr/share/doc/couchmix-alsa-ucm-ayn/copyright
rm -rf "$ucm_tmp"

install -D -m 0644 "$board_dir/provenance" "$doc/provenance"
dpkg-deb --fsys-tarfile "$bsp/firmware-qcom-soc" | tar -xO ./usr/share/doc/firmware-qcom-soc/copyright > "$doc/firmware-qcom-soc.copyright"
dpkg-deb --fsys-tarfile "$bsp/firmware-atheros" | tar -xO ./usr/share/doc/firmware-atheros/copyright > "$doc/firmware-atheros.copyright"
chmod 0644 "$doc/firmware-qcom-soc.copyright" "$doc/firmware-atheros.copyright"
install -m 0644 "$bsp/modules/audioreach-topology.copyright" "$doc/audioreach-topology.copyright"

# Install board helpers, blank cursor theme, and static /etc configs (udev rules,
# SDL gamepad mapping, OLED backlight clamp, s2idle sleep, RT-isolated PipeWire
# drop-ins, initramfs firmware hook, and systemd services).
install -D -o root -g root -m 0755 "$board_dir/extract-firmware.py" \
    /usr/local/libexec/couchmix-odin2portal-firmware
install -D -o root -g root -m 0755 "$board_dir/tune-odin2portal.py" \
    /usr/local/libexec/couchmix-odin2portal-tune
python3 "$CM_REPO/image/install-blank-cursor.py" /usr/share/icons
install_rootfs_tree "$board_dir/rootfs"
systemctl enable \
    couchmix-odin2portal-firmware.service \
    couchmix-odin2portal-backlight.service \
    couchmix-odin2portal-tune.service

# Install out-of-tree Visionox VTDR6130 OLED panel module (newer Odin 2 Portal
# units) alongside both ICNA3512 and VTDR6130 DTBs, then rebuild initramfs and
# generate slot A's GRUB snippet.
abi=$(basename "$(readlink -f /boot/Image)")
abi=${abi#vmlinuz-}
modules=/usr/lib/modules/$abi/updates/dkms
install -d "$modules"
install -m 0644 /tmp/couchmix-bsp/modules/panel-visionox-vtdr6130-o2p.ko "$modules/"
[[ $(modinfo -F vermagic "$modules/panel-visionox-vtdr6130-o2p.ko") = "$abi "* ]]
install -D -m 0644 /tmp/couchmix-bsp/modules/copyright \
    /usr/share/doc/couchmix-panel-vtdr6130-o2p/copyright
depmod "$abi"
modprobe --set-version "$abi" --show-depends panel-visionox-vtdr6130-o2p
echo panel-visionox-vtdr6130-o2p >>/etc/initramfs-tools/modules
echo panel-visionox-vtdr6130-o2p >>/etc/modules-load.d/couchmix-sm8550.conf

dtb_dir=/boot/dtb-$abi/qcom
cp -a "$dtb_dir/qcs8550-ayn-odin2portal.dtb" "$dtb_dir/qcs8550-ayn-odin2portal-icna3512.dtb"
install -m 0644 /tmp/couchmix-bsp/modules/qcs8550-ayn-odin2portal-vtdr6130.dtb \
    "$dtb_dir/qcs8550-ayn-odin2portal-vtdr6130.dtb"
install -m 0644 /tmp/couchmix-bsp/modules/qcs8550-ayn-odin2portal-vtdr6130.dtb \
    "$dtb_dir/qcs8550-ayn-odin2portal.dtb"

update-initramfs -u -k all
test -s "/boot/initrd.img-$abi"
python3 /usr/local/lib/couchmix-updater/board_slot.py configure-boot /boot A
