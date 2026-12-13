#!/bin/bash
# Developer kernel used for Orange Pi 6 microSD bring-up. Never writes a disk.
set -euo pipefail
export LC_ALL=C ARCH=arm64 LLVM=-19
export KBUILD_BUILD_HOST=couchmix KBUILD_BUILD_USER=builder KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP="2026-12-12 00:00:00 UTC"
here=$(dirname "$(realpath "$0")")
out=${1:?Pass a working directory for source archives and build products}
mkdir -p "$out"
cd "$out"
out=$PWD
version=7.0.14
rev=99c1300ff6f8a1a457d5055782dc21fd5705c780
jobs=${JOBS:-$(nproc)}

# Use existing local archives if present. Validate both before patching.
fetch() {
    if [[ ! -e "$1" ]]; then
        curl --fail --location --retry 3 --output "$1.part" "$3"
        mv "$1.part" "$1"
    fi
    printf '%s  %s\n' "$2" "$1" | sha256sum --check -
}
fetch "linux-$version.tar.xz" de9999b784d2293f00d39c62d8f92a08ab8a54bc4e80ffd250a0c09cb07a0f98 \
    "https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-$version.tar.xz"
fetch "$rev.tar.gz" 1df3f5434bdc2c0f70dd874399b67a968a62b09c14e973dd5cbb6629320de501 \
    "https://codeload.github.com/cixtech/cix-linux-main/tar.gz/$rev"

# Refuse to reuse a previous source tree or mix sets of kernel modules.
mkdir build
cd build
tar -xf "../linux-$version.tar.xz"
tar -xf "../$rev.tar.gz"
cix="$PWD/cix-linux-main-$rev"
cd "linux-$version"
for change in "$cix"/patches-7.0/*.patch "$here"/{pcie-initialization,sky1-probes,stage-hosts,split-phy,sky1-gpu,hda-dma-pool}.patch; do
    patch -s -p1 --batch --forward <"$change"
done
cp "$cix/config/config-7.0.defconfig" .config
scripts/config --set-str LOCALVERSION "-couchmix-opi6" -d CIX_DST -d WERROR -e KALLSYMS_ALL \
    -d MODULE_COMPRESS_XZ -e MODULE_COMPRESS_ZSTD \
    -d DEBUG_INFO_BTF -d DEBUG_INFO_DWARF5 -e DEBUG_INFO_NONE
make olddefconfig
make -j"$jobs" Image
mapfile -t modules <"$here/modules.list"
make -j"$jobs" "${modules[@]}"

# The RAM overlay only needs the modules used by the test image. Check their
# dependencies and symbols against the kernel that will actually boot.
release=$(cat include/config/kernel.release)
stage="$out/build/stage"
target="$stage/usr/lib/modules/$release"
mkdir -p "$target/kernel"
ln -s usr/lib "$stage/lib"
cp modules.builtin modules.builtin.modinfo "$target/"
printf 'kernel/%s\n' "${modules[@]}" >"$target/modules.order"
cp --parents "${modules[@]}" "$target/kernel/"
find "$target/kernel" -name '*.ko' -exec llvm-strip-19 --strip-debug {} +
depmod -ae -F System.map -b "$stage" "$release" 2>"$stage/depmod.log" || {
    cat "$stage/depmod.log" >&2
    exit 1
}
if [[ -s "$stage/depmod.log" ]]; then
    cat "$stage/depmod.log" >&2
    exit 1
fi
install -m 644 arch/arm64/boot/Image "$stage/link.img"
sha256sum "$stage/link.img"
