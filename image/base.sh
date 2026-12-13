#!/bin/bash
# Build an architecture's reusable Debian userspace inside the image builder.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
arch=''
snapshot=''
refresh=0
cache=${CACHE:-/cache}
while (($#)); do
    case $1 in
        --arch) arch=$2; shift 2 ;;
        --snapshot) snapshot=$2; shift 2 ;;
        --refresh) refresh=1; shift ;;
        *) echo "usage: base.sh --arch arm64|amd64 [--snapshot YYYYMMDDTHHMMSSZ] [--refresh]" >&2; exit 2 ;;
    esac
done
case $arch in amd64|arm64) ;; *) echo 'expected --arch amd64 or arm64' >&2; exit 2 ;; esac
if [[ -n $snapshot && ! $snapshot =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; then
    echo 'invalid snapshot date' >&2; exit 2
fi
key=$({ printf '%s\n' "$arch" "$snapshot"; cat "$0" "$repo/console/setup/steps/packages.sh" "$repo/launcher/packages.txt"; } | sha256sum | cut -d' ' -f1)
dest=$cache/base-$arch-$key
mkdir -p "$dest"
exec 9>"$dest/lock"
flock 9
# Keep stdout available for the caller to capture the completed archive path.
if [[ $refresh = 1 || ! -s $dest/rootfs.tar.zst ]]; then
    work=$(mktemp -d)
    part=$(mktemp "$dest/.rootfs.XXXXXX")
    trap 'rm -rf "$work"; rm -f "$part"' EXIT
    source "$repo/console/setup/steps/packages.sh"
    mapfile -t qt < <(grep -vE '^(#|$)' "$repo/launcher/packages.txt")
    packages=("${PKGS_CONSOLE[@]}" "${qt[@]}" zstd gdisk fdisk e2fsprogs cloud-guest-utils dosfstools
              network-manager avahi-daemon libnss-mdns iw rfkill wpasupplicant wireless-regdb
              sudo polkitd openssh-server procps systemd-sysv systemd-timesyncd libpam-systemd dbus-user-session kmod)
    deb=http://deb.debian.org/debian
    security=http://deb.debian.org/debian-security
    opt=()
    if [[ -n $snapshot ]]; then
        deb=https://snapshot.debian.org/archive/debian/$snapshot/
        security=https://snapshot.debian.org/archive/debian-security/$snapshot/
        opt+=(--aptopt='Acquire::Check-Valid-Until "false";'
              --customize-hook='echo '\''Acquire::Check-Valid-Until "false";'\'' > "$1/etc/apt/apt.conf.d/90couchmix-snapshot"')
    fi
    pref=$work/50-couchmix-mesa
    cat > "$pref" <<'PIN'
Package: src:mesa:any
Pin: release o=Debian Backports,n=trixie-backports
Pin-Priority: 990
PIN
    mmdebstrap --mode=root --variant=minbase --architectures="$arch" --format=directory \
        --aptopt='APT::Install-Recommends "false";' --aptopt='Acquire::Retries "3";' \
        "${opt[@]}" --setup-hook="copy-in $pref /etc/apt/preferences.d/" \
        --include="$(IFS=,; echo "${packages[*]}")" trixie "$work/rootfs" \
        "deb $deb trixie main contrib non-free-firmware" \
        "deb $deb trixie-updates main contrib non-free-firmware" \
        "deb $security trixie-security main contrib non-free-firmware" \
        "deb $deb trixie-backports main contrib non-free-firmware" >&2
    mesa=$(chroot "$work/rootfs" dpkg-query -W -f='${Version}' libegl-mesa0)
    if [[ $mesa != 26.1.*~bpo13+* ]]; then
        printf 'Expected Debian trixie-backports Mesa 26.1.x for %s, but apt installed %s.\n' "$arch" "$mesa" >&2
        echo 'Rebuild with --snapshot at a Debian timestamp that carried the approved packages, or update and validate the Mesa baseline for every board together.' >&2
        exit 1
    fi
    labwc=$(chroot "$work/rootfs" dpkg-query -W -f='${Version}' labwc)
    if [[ $labwc != 0.8.3-* ]]; then
        printf 'Expected Debian trixie labwc 0.8.3 for %s, but apt installed %s.\n' "$arch" "$labwc" >&2
        exit 1
    fi
    tar -C "$work/rootfs" --xattrs --xattrs-include='*' --acls --numeric-owner -cpf - . | zstd -T0 -3 -q -o "$part" -f
    chmod 644 "$part"
    mv "$part" "$dest/rootfs.tar.zst"
fi
printf '%s\n' "$dest/rootfs.tar.zst"
