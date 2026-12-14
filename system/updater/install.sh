#!/bin/sh
# Install the root-owned updater from the image build checkout.
set -eu
[ "$#" -eq 1 ] || { echo "usage: install.sh BOARD" >&2; exit 2; }
case "${1-}" in ''|*[!a-z0-9_]*) echo "usage: install.sh BOARD" >&2; exit 2 ;; esac
board=$1
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo=$(dirname "$(dirname "$here")")
[ -f "$repo/image/boards/$board/slot.py" ] || { echo "missing slot backend for $board" >&2; exit 2; }
sh "$repo/system/root/install-platform.sh" "$board"
lib=/usr/local/lib/couchmix-updater
install -d -o root -g root -m 0755 "$lib"
for file in "$here/apply.py" "$here/earlyboot.py" "$here/service.py" "$repo/console/updater/artifacts.py" \
            "$repo/console/updater/slots.py" "$repo/console/updater/healthcheck.py"; do
    install -o root -g root -m 0644 "$file" "$lib/"
done
install -o root -g root -m 0644 "$repo/image/boards/$board/slot.py" "$lib/board_slot.py"
install -D -m 0755 "$here/couchmix-updater-root" /usr/local/libexec/couchmix-updater-root
install -D -m 0644 "${COUCHMIX_AB_SIGNERS:-$repo/image/update-keys/update-signers}" /etc/couchmix/update-keys/update-signers
install -D -o root -g polkitd -m 0640 "$here/50-couchmix-updates.rules" /etc/polkit-1/rules.d/50-couchmix-updates.rules
for unit in "$here"/*.service; do install -D -m 0644 "$unit" "/etc/systemd/system/$(basename "$unit")"; done
install -D -m 0644 "$here/couchmix-update-emergency.conf" /etc/systemd/system/emergency.service.d/50-couchmix.conf
install -D -m 0644 "$here/couchmix-boot-logind.conf" /etc/systemd/logind.conf.d/50-couchmix-no-autovt.conf
systemctl enable couchmix-update-confirm.service couchmix-update-deadline.service
