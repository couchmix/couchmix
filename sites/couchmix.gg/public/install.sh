#!/bin/sh
# Fetch the installer and its pinned checksums from the latest stable release.
set -eu

install_couchmix() {
    installer=$(mktemp "${TMPDIR:-/tmp}/couchmix-install.XXXXXX")
    trap 'rm -f "$installer"' EXIT
    trap 'exit 1' HUP INT TERM

    curl -fsSL --proto '=https' --proto-redir '=https' \
        https://github.com/couchmix/couchmix/releases/latest/download/install.sh \
        -o "$installer"
    sh "$installer" "$@"
}

install_couchmix "$@"
