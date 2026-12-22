#!/bin/bash
# Compile the BSD-3-Clause AYN SM8750 AudioReach ALSA topology inside the
# disposable builder container outside the target rootfs.
set -euo pipefail
bsp=${1:?verified BSP directory}

export DEBIAN_FRONTEND=noninteractive
apt-get -qq update
apt-get install -y --no-install-recommends m4 alsa-utils

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir -p "$work/topology" "$bsp/modules"
tar -xzf "$bsp/ayn-audioreach-topology" --strip-components=1 -C "$work/topology"
m4 -I "$work/topology" "$work/topology/SM8750-AYN.m4" > "$work/topology/SM8750-AYN.conf"
alsatplg -c "$work/topology/SM8750-AYN.conf" -o "$bsp/modules/SM8750-AYN-tplg.bin"
test -s "$bsp/modules/SM8750-AYN-tplg.bin"
install -m 0644 "$work/topology/LICENSE.BSD-3-Clause" "$bsp/modules/audioreach-topology.copyright"
