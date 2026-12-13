#!/bin/sh
# The Wi-Fi country's root helper, installed for USER, the
# console's user. The image builder runs this as root in the target chroot.
#
#   sh install.sh USER [BOARD]
#
#   /usr/local/libexec/couchmix-wifi-country       the helper, root's
#   /etc/systemd/system/couchmix-wifi-country@.service
#   /etc/polkit-1/rules.d/50-couchmix-wifi-country.rules
#                                                  USER may start that unit
#
# The helper is root's and outside Couchmix's own code on purpose: that
# code is the console's user's to replace (updates, later), and anything
# that user can rewrite mustn't run as root. Safe to run again: it says
# what it changed. Undo:
#   rm /usr/local/libexec/couchmix-wifi-country \
#      /etc/systemd/system/couchmix-wifi-country@.service \
#      /etc/polkit-1/rules.d/50-couchmix-wifi-country.rules
set -eu
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  echo "usage: install.sh USER [BOARD]" >&2
  exit 2
fi
U=$1
HERE=$(cd "$(dirname "$0")" && pwd)
# The name goes into the polkit rule's JavaScript: a user name, nothing else.
if ! printf %s "$U" | grep -Eq '^[a-z_][a-z0-9_-]{0,31}$' || ! getent passwd "$U" > /dev/null; then
  echo "install.sh: no such user: $U" >&2
  exit 2
fi

put() {  # put SRC DEST OWNER GROUP MODE
  if cmp -s "$1" "$2" && [ "$(stat -c '%U:%G %a' "$2")" = "$3:$4 $5" ]; then
    return 1
  fi
  install -D -o "$3" -g "$4" -m "$5" "$1" "$2"
  echo "installed $2"
}

shift
sh "$HERE/install-platform.sh" "$@"

put "$HERE/couchmix-wifi-country" /usr/local/libexec/couchmix-wifi-country root root 755 || true
unit_changed=0
put "$HERE/couchmix-wifi-country@.service" /etc/systemd/system/couchmix-wifi-country@.service root root 644 \
  && unit_changed=1
tmp=$(mktemp)
sed "s/@USER@/$U/g" "$HERE/50-couchmix-wifi-country.rules.in" > "$tmp"
# polkitd reads its rules as its own group (Debian's polkitd package).
group=root
getent group polkitd > /dev/null && group=polkitd
mkdir -p /etc/polkit-1/rules.d
put "$tmp" /etc/polkit-1/rules.d/50-couchmix-wifi-country.rules root "$group" 640 || true
if [ "$#" -ge 1 ] && python3 -c 'import json, sys; sys.exit(0 if json.load(open(sys.argv[1]))["install"]["method"] == "usb-live" else 1)' \
    "$HERE/../couchmix_system/profiles/$1.json"; then
  put "$HERE/../couchmix_system/installer.py" /usr/local/libexec/couchmix-install-disk root root 755 || true
  put "$HERE/io.couchmix.install.policy" /usr/share/polkit-1/actions/io.couchmix.install.policy root root 644 || true
  sed "s/@USER@/$U/g" "$HERE/50-couchmix-install.rules.in" > "$tmp"
  put "$tmp" /etc/polkit-1/rules.d/50-couchmix-install.rules root "$group" 640 || true
  printf '%s\n' '[Service]' 'ExecStartPre=/usr/local/libexec/couchmix-install-disk --cache-preseed' > "$tmp"
  put "$tmp" /etc/systemd/system/couchmix-devmode-boot.service.d/installer.conf root root 644 && unit_changed=1
fi
rm -f "$tmp"
# Running systemd (not a chroot) reads the unit now.
if [ "$unit_changed" = 1 ] && [ -d /run/systemd/system ]; then
  systemctl daemon-reload
fi
