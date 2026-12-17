#!/bin/bash
# Stage 2 runs in the target chroot. The builder stages sources and native
# helpers directly in /opt; only the user's settings and data live in /home.
set -euo pipefail
: "${CM_REPO:?}" "${BOARD:?}" "${BOARD_FAMILY:?}" "${PACKER:?}" "${OUT_NAME:?}" "${COUCHMIX_AB_REVISION:?}"
export CM_USER=couchmix
useradd -m -u 1000 -s /bin/bash couchmix
usermod -p '!' root
usermod -p '!' couchmix
for group in input video render audio netdev; do groupadd -f "$group"; done
echo couchmix >/etc/hostname
printf '127.0.0.1 localhost\n127.0.1.1 couchmix\n::1 localhost ip6-localhost\n' >/etc/hosts
home=/home/couchmix
mkdir -p "$home/couchmix"/{dev,github,itch,results,saves,data} /boot/couchmix-card /data
# Both the in-chroot BSP and the offline A/B packer consume these defaults.
source "$CM_REPO/image/families/lib.sh"
quiet_boot_args "$PACKER" > /boot/couchmix-args
# Reveal a missing root on tty1 after 10 s in initramfs, and clear it if root appears.
install -D -o root -g root -m 0755 "$CM_REPO/image/initramfs/local-block/couchmix-root-wait" \
    /etc/initramfs-tools/scripts/local-block/couchmix-root-wait
install -D -o root -g root -m 0755 "$CM_REPO/image/initramfs/init-bottom/couchmix-root-wait" \
    /etc/initramfs-tools/scripts/init-bottom/couchmix-root-wait
# Existing DATA volumes bypass factory seeding. The supervisor also creates
# these paths on upgrade, with the same private mode for profile credentials.
install -d -m 0700 "$home/couchmix/.itch-credentials"
for name in console launcher system; do ln -s "/opt/couchmix/$name" "$home/couchmix-$name"; done
ln -s /opt/couchmix/lib "$home/couchmix/lib"
steps=$CM_REPO/console/setup/steps
source "$steps/lib.sh"
for f in boot session devices network time helpers; do source "$steps/$f.sh"; done
step_session_boot
step_hardware_check
step_labwc_session
python3 "$CM_REPO/image/install-blank-cursor.py" /usr/share/icons
step_user_units
step_device_groups
step_pad_touchpads
step_virtual_pads
step_pad_leds
step_switch_hidraw
step_no_audio_capture
step_bluetooth_audio
step_game_network
step_wifi_polkit
step_timezone_polkit
step_wifi_country_helper
step_devmode
step_wifi_powersave
step_watchdog
install -m 644 /opt/couchmix/launcher/systemd/couchmix-launcher.service "$home/.config/systemd/user/"
install -D -m 750 -o root -g couchmix /tmp/couchmix-lsto /usr/local/libexec/couchmix-lsto
python3 -c 'import os, struct, sys; os.setxattr(sys.argv[1], "security.capability", struct.pack("<5I", 0x02000001, 1 << 13, 0, 0, 0))' /usr/local/libexec/couchmix-lsto
printf 'first setup of %s\n' "$OUT_NAME" >"$home/couchmix/first-setup"
echo 'automatic until first connection' >"$home/couchmix/time-zone-auto"
chown -R couchmix:couchmix "$home"
systemctl disable ssh.service ssh.socket
systemctl enable NetworkManager.service bluetooth.service avahi-daemon.service
install -d /etc/systemd/system-preset /var/lib/NetworkManager
printf 'disable *\n' >/etc/systemd/system-preset/00-couchmix.preset
printf '[main]\nNetworkingEnabled=true\nWirelessEnabled=true\nWWANEnabled=true\n' >/var/lib/NetworkManager/NetworkManager.state
install -m 755 "$CM_REPO/image/firstboot/couchmix-firstboot" /usr/local/libexec/couchmix-firstboot
sed 's/@USER@/couchmix/' "$CM_REPO/image/firstboot/couchmix-firstboot.service" >/etc/systemd/system/couchmix-firstboot.service
systemctl enable couchmix-firstboot.service
: >/etc/fstab
"$CM_REPO/image/ab/install.sh"
cat >/etc/couchmix-release <<RELEASE
IMAGE=$OUT_NAME
BOARD=$BOARD
BOARD_FAMILY=$BOARD_FAMILY
REVISION=$COUCHMIX_AB_REVISION
VERSION=${COUCHMIX_AB_VERSION:?}
RELEASE
if ! grep -q '^release@couchmix[[:space:]]' /etc/couchmix/update-keys/update-signers; then
    echo 'OTA=unprovisioned' >>/etc/couchmix-release
fi
