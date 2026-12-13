#!/bin/bash
# Install the persistent A/B application layout in the target chroot.
set -euo pipefail
: "${CM_REPO:?}" "${BOARD:?}" "${COUCHMIX_AB_REVISION:?}"
here=$CM_REPO/image/ab
home=/home/couchmix
app=/opt/couchmix
install -d -m 755 "$app/units" /usr/lib/systemd/user /etc/xdg/labwc
for name in console launcher system; do
    if [ ! -L "$home/couchmix-$name" ]; then
        mv "$home/couchmix-$name" "$app/$name"
        ln -s "/opt/couchmix/$name" "$home/couchmix-$name"
    fi
    printf '%s\n' "$COUCHMIX_AB_REVISION" > "$app/$name/REVISION"
done
if [ ! -L "$home/couchmix/lib" ]; then
    mv "$home/couchmix/lib" "$app/lib"
    ln -s "$app/lib" "$home/couchmix/lib"
fi
chown -h couchmix:couchmix "$home"/couchmix-{console,system,launcher} "$home/couchmix/lib"
mv "$home/.config/labwc/"* /etc/xdg/labwc/
rmdir "$home/.config/labwc"
for unit in "$home"/.config/systemd/user/couchmix*; do
    dest=$app/units/$(basename "$unit")
    sed -e 's@%h/couchmix-console@/opt/couchmix/console@g' \
        -e 's@%h/couchmix-launcher@/opt/couchmix/launcher@g' \
        -e 's@%h/couchmix-system@/opt/couchmix/system@g' "$unit" > "$dest"
    ln -s "$dest" "/usr/lib/systemd/user/$(basename "$unit")"
    rm "$unit"
done
chown -R root:root "$app" /etc/xdg/labwc
chmod -R go-w "$app" /etc/xdg/labwc
cat > /etc/profile.d/couchmix-session.sh <<'EOF'
# couchmix-labwc: start the console for the autologin tty.
if [ "$(id -un)" = couchmix ] && [ -z "${WAYLAND_DISPLAY:-}" ] && [ "$(tty 2>/dev/null)" = /dev/tty1 ]; then
    if [ "$(nice -n -10 nice 2>/dev/null)" = "-10" ]; then
        exec nice -n -10 labwc -C /etc/xdg/labwc > "$HOME/couchmix/results/labwc.log" 2>&1
    fi
    exec labwc -C /etc/xdg/labwc > "$HOME/couchmix/results/labwc.log" 2>&1
fi
EOF
install -D -m 755 "$here/systemd-fstab-generator" /etc/systemd/system-generators/systemd-fstab-generator
install -m 755 "$here/data.py" /usr/local/libexec/couchmix-data
install -m 755 "$here/dev-override" /usr/local/libexec/couchmix-dev-override
install -m 755 "$here/deploy-inputs.py" /usr/local/libexec/couchmix-deploy-inputs
install -d /usr/local/share/couchmix
/usr/local/libexec/couchmix-deploy-inputs record console > /usr/local/share/couchmix/image-inputs.json
install -m 644 "$here"/couchmix-{data.service,profile.path,profile.service,wifi-restore.service} /etc/systemd/system/
if python3 -c 'import json, sys; sys.exit(0 if json.load(open(sys.argv[1]))["boot"].get("grow_data", True) else 1)' \
        "$CM_REPO/image/boards/$BOARD/device.json"; then
    install -m 644 "$here/couchmix-grow-data.service" /etc/systemd/system/
fi
systemctl enable couchmix-profile.path couchmix-wifi-restore.service
/usr/local/libexec/couchmix-data configure
install -d /etc/systemd/system/couchmix-devmode-boot.service.d
cat > /etc/systemd/system/couchmix-devmode-boot.service.d/persistent.conf <<'EOF'
[Unit]
ConditionPathExists=
RequiresMountsFor=/var/lib/couchmix-devmode /home/couchmix /boot/couchmix-card
Before=getty@tty1.service
[Service]
ExecStartPost=/usr/local/libexec/couchmix-dev-override restore
EOF
"$CM_REPO/system/updater/install.sh" "$BOARD"
