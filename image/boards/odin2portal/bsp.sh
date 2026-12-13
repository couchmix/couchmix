#!/bin/bash
# Run inside the target root, after assembling the common Debian userspace.
set -euo pipefail
board_dir=$CM_REPO/image/boards/odin2portal
# shellcheck source=image/boards/sm8550/bsp.sh
source "$CM_REPO/image/boards/sm8550/bsp.sh"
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

# Extract device-signed AYN firmware from local UFS partitions on first boot,
# deferring qcom_q6v5_pas until /data is mounted and extraction completes.
install -D -o root -g root -m 0755 "$board_dir/extract-firmware.py" \
    /usr/local/libexec/couchmix-odin2portal-firmware
cat >/etc/modprobe.d/couchmix-odin2portal-firmware.conf <<'MODPROBE'
# Loaded by couchmix-odin2portal-firmware.service after /data mounts and
# local device-signed ADSP/CDSP firmware is extracted.
blacklist qcom_q6v5_pas
MODPROBE
cat >/etc/systemd/system/couchmix-odin2portal-firmware.service <<'UNIT'
[Unit]
Description=Extract Odin 2 Portal device firmware and start Qualcomm DSPs
ConditionVirtualization=!container
After=local-fs.target couchmix-data.service
Wants=couchmix-data.service
Before=multi-user.target getty@tty1.service sound.target

[Service]
Type=oneshot
RemainAfterExit=yes
StandardError=journal+console
ExecStart=/usr/local/libexec/couchmix-odin2portal-firmware

[Install]
WantedBy=multi-user.target
UNIT
systemctl enable couchmix-odin2portal-firmware.service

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

# Built-in AYN Odin2 serial gamepad (rsinput): tag as joystick for SDL/udev,
# suppress libinput mouse classification (which would draw a cursor in labwc),
# and supply its SDL2 GameController mapping to couchmix-input and jailed games.
cat >/etc/udev/rules.d/65-couchmix-odin2-gamepad.rules <<'RULES'
SUBSYSTEM=="input", ATTRS{name}=="AYN Odin2 Gamepad", ENV{ID_INPUT_JOYSTICK}="1", ENV{ID_INPUT_MOUSE}="", ENV{LIBINPUT_IGNORE_DEVICE}="1"
RULES
python3 "$CM_REPO/image/install-blank-cursor.py" /usr/share/icons
install -d /etc/environment.d
cat >/etc/environment.d/99-couchmix-odin2-gamepad.conf <<'ENV'
SDL_GAMECONTROLLERCONFIG="03000000202000000130000001000000,AYN Odin2 Gamepad,platform:Linux,crc:05b6,a:b0,b:b1,x:b3,y:b2,back:b6,guide:b8,start:b7,leftstick:b9,rightstick:b10,leftshoulder:b4,rightshoulder:b5,dpup:b11,dpdown:b12,dpleft:b13,dpright:b14,misc1:b15,leftx:a0,lefty:a1,rightx:a3,righty:a4,lefttrigger:a2,righttrigger:a5,"
ENV

# Armbian's panel-chipone-icna35xx initializes brightness=4096 (0x1000), which
# overflows the ICNA3512 12-bit DBV register (0x000..0xFFF) to 0x000 (pitch
# black). Clamp brightness below the vendor 3413 ceiling at udev add and after
# systemd-backlight restore.
cat >/etc/udev/rules.d/65-couchmix-odin2portal-backlight.rules <<'RULES'
ACTION=="add", SUBSYSTEM=="backlight", KERNEL=="ae96000.dsi.0", RUN+="/bin/chgrp video /sys%p/brightness", RUN+="/bin/chmod 0664 /sys%p/brightness", ATTR{brightness}="2400"
RULES

# Allow couchmix-system (in group input) to control the thumbstick RGB rings.
cat >/etc/udev/rules.d/65-couchmix-odin2portal-leds.rules <<'RULES'
ACTION=="add|change", SUBSYSTEM=="leds", KERNEL=="rgb:[lr][1-4]", RUN+="/bin/chgrp -- input '/sys%p/brightness' '/sys%p/multi_intensity'", RUN+="/bin/chmod -- 0664 '/sys%p/brightness' '/sys%p/multi_intensity'"
RULES

# Allow couchmix-system (in group video) to arm /sys/class/rtc/rtc0/wakealarm
# for periodic silent battery checks during suspend, and disable Vol+ (gpio-keys)
# wakeup so bumping volume in a bag only leaves Power and RTC as wake sources.
cat >/etc/udev/rules.d/65-couchmix-odin2portal-rtc.rules <<'RULES'
ACTION=="add|change", SUBSYSTEM=="rtc", KERNEL=="rtc0", RUN+="/bin/chgrp video /sys%p/wakealarm", RUN+="/bin/chmod 0664 /sys%p/wakealarm"
ACTION=="add|change", SUBSYSTEM=="platform", KERNEL=="gpio-keys", ATTR{power/wakeup}="disabled"
RULES
# On SM8550, s2idle flushes RPMh sleep sets via OS-initiated cpuidle-psci and
# collapses DDR into self-refresh (DDR LPM 0xd4) across the full sleep, whereas
# deep (PSCI SYSTEM_SUSPEND) leaves DDR active and logs CPU hotplug IRQ errors.
install -d /etc/systemd/sleep.conf.d
cat >/etc/systemd/sleep.conf.d/50-couchmix-odin2portal.conf <<'SLEEP'
[Sleep]
MemorySleepMode=s2idle
SLEEP
cat >/etc/systemd/system/couchmix-odin2portal-backlight.service <<'UNIT'
[Unit]
Description=Clamp Odin 2 Portal ICNA3512 OLED backlight below 12-bit ceiling
After=systemd-backlight@backlight:ae96000.dsi.0.service
Before=getty@tty1.service

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'f=/sys/class/backlight/ae96000.dsi.0/brightness; [ -e "$f" ] || exit 0; chgrp video "$f" 2>/dev/null || true; chmod 0664 "$f" 2>/dev/null || true; cur=$(cat "$f" 2>/dev/null || echo 4096); if [ "$cur" -gt 3413 ] || [ "$cur" -lt 64 ]; then echo 2400 > "$f"; fi'

[Install]
WantedBy=multi-user.target
UNIT
systemctl enable couchmix-odin2portal-backlight.service

# Odin 2 Portal (SM8550) audio & GPU performance tuning:
# - Grant SCHED_FIFO RT priority strictly to PipeWire / PipeWire-Pulse /
#   WirePlumber: user@.service raises the manager ceiling so the three audio
#   units can claim RT, while user.conf.d clamps DefaultLimitRTPRIO=0 so
#   couchmix-supervisor, couchmix-launcher, and jailed game scopes never inherit
#   RT priority or raised memlock limits.
# - Layer 480-sample-aligned PipeWire / WirePlumber drop-ins in 60-* files
#   (keeping the shared game-bus config untouched).
# - Re-pin SoundWire IRQs once ADSP finishes attaching the ALSA sound card.
# - Run couchmix-odin2portal-tune at boot for Adreno 740 devfreq and hot IRQs.
install -d /etc/systemd/system/user@.service.d /etc/systemd/user.conf.d
cat >/etc/systemd/system/user@.service.d/50-couchmix-odin2portal-rt.conf <<'UNIT'
[Service]
LimitRTPRIO=95
LimitNICE=-19
LimitMEMLOCK=64M
UNIT
cat >/etc/systemd/user.conf.d/50-couchmix-odin2portal-rt-default.conf <<'UNIT'
[Manager]
DefaultLimitRTPRIO=0
DefaultLimitNICE=0
DefaultLimitMEMLOCK=64M
UNIT
chmod 0644 \
    /etc/systemd/system/user@.service.d/50-couchmix-odin2portal-rt.conf \
    /etc/systemd/user.conf.d/50-couchmix-odin2portal-rt-default.conf
for unit in pipewire pipewire-pulse wireplumber; do
    install -d "/etc/systemd/user/${unit}.service.d"
    cat >"/etc/systemd/user/${unit}.service.d/50-couchmix-odin2portal-rt.conf" <<'UNIT'
[Service]
LimitRTPRIO=95
LimitNICE=-19
LimitMEMLOCK=64M
UNIT
    chmod 0644 "/etc/systemd/user/${unit}.service.d/50-couchmix-odin2portal-rt.conf"
done

cat >/etc/udev/rules.d/65-couchmix-odin2portal-sound-irqs.rules <<'RULES'
ACTION=="add", SUBSYSTEM=="sound", KERNEL=="controlC0", RUN+="/usr/local/libexec/couchmix-odin2portal-tune --irqs-only"
RULES
chmod 0644 /etc/udev/rules.d/65-couchmix-odin2portal-sound-irqs.rules

install -d /etc/pipewire/pipewire.conf.d /etc/pipewire/pipewire-pulse.conf.d /etc/wireplumber/wireplumber.conf.d
cat >/etc/pipewire/pipewire.conf.d/60-couchmix-odin2portal-audio.conf <<'CONF'
# Odin 2 Portal AudioReach q6apm-dai hardware period is fixed at 480 samples
# (10 ms @ 48 kHz). Disable power-of-two quantum rounding and run a 120-sample
# (2.5 ms = 480 / 4) graph quantum so DMA periods stay phase-aligned with zero
# jitter or underflows.
context.properties = {
    default.clock.rate          = 48000
    default.clock.allowed-rates = [ 48000 ]
    clock.power-of-two-quantum  = false
    default.clock.quantum       = 120
    default.clock.min-quantum   = 96
    default.clock.max-quantum   = 1920
}
CONF
cat >/etc/pipewire/pipewire-pulse.conf.d/60-couchmix-odin2portal-pulse.conf <<'CONF'
pulse.properties = {
    pulse.min.req     = 120/48000
    pulse.default.req = 480/48000
    pulse.min.quantum = 120/48000
}
CONF
cat >/etc/wireplumber/wireplumber.conf.d/60-couchmix-odin2portal-alsa.conf <<'CONF'
monitor.alsa.rules = [
    {
        matches = [
            { node.name = "~alsa_output.platform-sound.*" }
        ]
        actions = {
            update-props = {
                api.alsa.period-size           = 480
                api.alsa.period-num            = 3
                api.alsa.headroom              = 120
                audio.rate                     = 48000
                session.suspend-timeout-seconds = 60
            }
        }
    }
]
CONF
chmod 0644 \
    /etc/pipewire/pipewire.conf.d/60-couchmix-odin2portal-audio.conf \
    /etc/pipewire/pipewire-pulse.conf.d/60-couchmix-odin2portal-pulse.conf \
    /etc/wireplumber/wireplumber.conf.d/60-couchmix-odin2portal-alsa.conf

install -D -o root -g root -m 0755 "$board_dir/tune-odin2portal.py" \
    /usr/local/libexec/couchmix-odin2portal-tune
cat >/etc/systemd/system/couchmix-odin2portal-tune.service <<'UNIT'
[Unit]
Description=Apply Odin 2 Portal SM8550 GPU and IRQ performance tuning
ConditionVirtualization=!container
After=local-fs.target sys-kernel-debug.mount couchmix-odin2portal-firmware.service
Before=multi-user.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/libexec/couchmix-odin2portal-tune

[Install]
WantedBy=multi-user.target
UNIT
systemctl enable couchmix-odin2portal-tune.service

# Bundle early-probed redistributable GPU/VPU/Wi-Fi/BT firmware into the
# initramfs so msm_dpu and adreno never fail direct firmware load before rootfs
# mounts. Device-signed AYN DSP/ZAP blobs live on /data and load later.
cat >/etc/initramfs-tools/hooks/couchmix-sm8550-firmware <<'HOOK'
#!/bin/bash
set -e
[ "$1" = "prereqs" ] && exit 0
. /usr/share/initramfs-tools/hook-functions
for path in \
    qcom/a740_sqe.fw \
    qcom/gmu_gen70200.bin \
    qcom/vpu/vpu30_p4_s7.mbn \
    qcom/vpu/vpu30_p4.mbn \
    qcom/sm8550/AYN-Odin2-tplg.bin \
    qcom/sm8550/QCS8550-AYN-ODIN2-tplg.bin; do
    add_firmware "$path"
done
for f in /lib/firmware/ath12k/WCN7850/hw2.0/*; do
    [ -f "$f" ] || continue
    add_firmware "${f#/lib/firmware/}"
done
for f in /lib/firmware/qca/hmtbtfw20.tlv /lib/firmware/qca/hmtnv20.*; do
    [ -e "$f" ] && add_firmware "${f#/lib/firmware/}"
done
HOOK
chmod 0755 /etc/initramfs-tools/hooks/couchmix-sm8550-firmware

# Rebuild initramfs with the board firmware hook and generate slot A's GRUB snippet.
abi=$(basename "$(readlink -f /boot/Image)")
abi=${abi#vmlinuz-}

# Install out-of-tree Visionox VTDR6130 OLED panel module (newer Odin 2 Portal
# units) alongside both ICNA3512 and VTDR6130 DTBs.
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
