#!/bin/sh
# Run on a development machine with SDL2 headers, e.g.
# xvfb-run -a ./tests/pads.sh /path/to/runtime/electron
set -eu
here=$(dirname "$0")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -a --reflink=auto "$(dirname "$1")/." "$work/"
app=$work/resources/app
# Exercise the packaged Electron entrypoint and both actual bridge scripts.
# Replace only the test page and the source of SDL events in a private copy.
# shellcheck disable=SC2046
cc -Wall -Wextra -Werror -std=c11 "$here/virtual-pad.c" -o "$app/pads" $(pkg-config --cflags --libs sdl2)
cp "$here/pads-test.cjs" "$app/main.cjs"
cp "$here/session-test.cjs" "$app/"
cp "$here/../../../launcher/assets/avatars/fox.png" "$app/"
cp -R "$here/../../carts/time-trial-web" "$app/"
LD_LIBRARY_PATH="$work/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" \
    "$work/electron" --no-sandbox --disable-gpu --user-data-dir="$work/profile"
