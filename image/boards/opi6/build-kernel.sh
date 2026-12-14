#!/bin/bash
# Build a reproducible Debian ARM64 kernel package for Orange Pi 6 (CIX Sky1).
# Produces linux-image-7.0.14-couchmix-opi6_<pkgver>_arm64.deb and verifies every
# Sky1 hardware, wireless, controller, and game-networking requirement before exit.
set -euo pipefail

export LC_ALL=C ARCH=arm64 LLVM=-19
export KBUILD_BUILD_HOST=couchmix KBUILD_BUILD_USER=builder KBUILD_BUILD_VERSION=2
export KBUILD_BUILD_TIMESTAMP="2026-12-14 00:00:00 UTC"
export SOURCE_DATE_EPOCH=1797206400

here=$(dirname "$(realpath "$0")")
out=${1:?Pass a working directory for source archives and build products}
mkdir -p "$out"
out=$(realpath "$out")
cd "$out"

version=7.0.14
cix_rev=99c1300ff6f8a1a457d5055782dc21fd5705c780
localver="-couchmix-opi6"
release="${version}${localver}"
pkg_name="linux-image-${release}"
pkg_version="${version}-couchmix2"
jobs=${JOBS:-$(nproc)}

fetch() {
    if [[ ! -e "$1" ]]; then
        curl --fail --location --retry 3 --output "$1.part" "$3"
        mv "$1.part" "$1"
    fi
    printf '%s  %s\n' "$2" "$1" | sha256sum --check -
}

fetch "linux-$version.tar.xz" de9999b784d2293f00d39c62d8f92a08ab8a54bc4e80ffd250a0c09cb07a0f98 \
    "https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-$version.tar.xz"
fetch "$cix_rev.tar.gz" 1df3f5434bdc2c0f70dd874399b67a968a62b09c14e973dd5cbb6629320de501 \
    "https://codeload.github.com/cixtech/cix-linux-main/tar.gz/$cix_rev"

rm -rf "$out/build" "$out/pkg"
mkdir -p "$out/build"
cd "$out/build"
tar -xf "$out/linux-$version.tar.xz"
tar -xf "$out/$cix_rev.tar.gz"
cix="$PWD/cix-linux-main-$cix_rev"
cd "linux-$version"

patches=(
    pcie-initialization.patch
    sky1-probes.patch
    stage-hosts.patch
    split-phy.patch
    sky1-gpu.patch
    hda-dma-pool.patch
    sbsa-uart-optional-clk.patch
)
for change in "$cix"/patches-7.0/*.patch; do
    patch -s -p1 --batch --forward <"$change"
done
for name in "${patches[@]}"; do
    patch -s -p1 --batch --forward <"$here/patches/$name"
done

cp "$cix/config/config-7.0.defconfig" .config
scripts/config --set-str LOCALVERSION "$localver" \
    -d CIX_DST -d WERROR -e KALLSYMS_ALL \
    -d MODULE_COMPRESS_XZ -e MODULE_COMPRESS_ZSTD \
    -d DEBUG_INFO_BTF -d DEBUG_INFO_DWARF5 -e DEBUG_INFO_NONE \
    -e NF_TABLES_INET -e NF_CONNTRACK_MARK \
    -m NF_CONNCOUNT -m NFT_CONNLIMIT -m ARM_SBSA_GWDT \
    -m ZRAM -e ZRAM_BACKEND_LZ4 -m CRYPTO_LZ4
make olddefconfig

actual_release=$(make -s kernelrelease)
if [[ "$actual_release" != "$release" ]]; then
    echo "Expected kernel release $release, got $actual_release" >&2
    exit 1
fi

# Verify critical Kconfig options before spending minutes compiling.
for opt in \
    EFI_STUB ACPI USB_XHCI_HCD USB_CDNSP_SKY1 PHY_CIX_USBDP EXT4_FS \
    CFG80211_REQUIRE_SIGNED_REGDB CFG80211_USE_KERNEL_REGDB_KEYS \
    BRCMFMAC_PCIE BRCMFMAC_USB BT_HCIBTUSB_BCM BT_HCIBTUSB_MTK BT_HCIBTUSB_RTL \
    NF_TABLES_INET NF_CONNTRACK_MARK; do
    if ! grep -Fxq "CONFIG_${opt}=y" .config; then
        echo "Missing required CONFIG_${opt}=y after olddefconfig" >&2
        exit 1
    fi
done

make -j"$jobs" Image modules

pkg="$out/pkg"
install -d -m 755 "$pkg/DEBIAN" "$pkg/boot" "$pkg/usr/lib/modules" \
    "$pkg/usr/share/doc/$pkg_name"
install -m 644 arch/arm64/boot/Image "$pkg/boot/vmlinuz-$release"
install -m 644 .config "$pkg/boot/config-$release"
install -m 644 System.map "$pkg/boot/System.map-$release"

# Install and strip all modules into /usr/lib/modules/<release>.
make INSTALL_MOD_PATH="$pkg/usr" INSTALL_MOD_STRIP=1 modules_install
rm -f "$pkg/usr/lib/modules/$release/build" "$pkg/usr/lib/modules/$release/source"

# Run depmod with a temporary /lib -> usr/lib symlink so depmod finds /usr/lib/modules cleanly.
ln -s usr/lib "$pkg/lib"
depmod -ae -F System.map -b "$pkg" "$release" 2>"$out/build/depmod.log" || {
    cat "$out/build/depmod.log" >&2
    exit 1
}
if [[ -s "$out/build/depmod.log" ]]; then
    cat "$out/build/depmod.log" >&2
    exit 1
fi

# Verify all modules and PCI/USB aliases required by Couchmix check_rootfs.py.
for mod in \
    tun nf_tables nf_conntrack nft_ct nf_conncount nft_connlimit \
    panthor linlon_dp trilin_dpsub snd-soc-sky1-sound-card snd-soc-hdmi-codec snd-soc-cdns-i2s-mc \
    arm-dma350 r8169 sbsa_gwdt iwlwifi iwlmvm rtw89_8852be rtw89_8852bu \
    mt7921e mt7921u ath10k_pci ath9k_htc brcmfmac brcmfmac-wcc brcmfmac-cyw \
    btusb btintel btrtl btmtk btqca btbcm \
    uhid hid-generic hid-playstation hid-sony hid-nintendo hid-microsoft xpad \
    zram nvme sd_mod usb_storage uas; do
    modprobe -d "$pkg" --set-version "$release" --show-depends "$mod" >/dev/null || {
        echo "Module $mod failed to resolve in built kernel $release" >&2
        exit 1
    }
done

check_alias() {
    local alias=$1 want=$2 got
    got=$(modprobe -d "$pkg" --set-version "$release" --resolve-alias "$alias")
    if ! printf '%s\n' $got | grep -Fxq "$want"; then
        echo "Alias $alias resolved to '$got', expected '$want'" >&2
        exit 1
    fi
}
check_alias "pci:v00008086d00002725sv00000000sd00000000bc02sc80i00" iwlwifi
check_alias "pci:v000010ECd0000B852sv00000000sd00000000bc02sc80i00" rtw89_8852be
check_alias "pci:v000014C3d00007961sv00000000sd00000000bc02sc80i00" mt7921e
check_alias "pci:v000014C3d00000616sv00000000sd00000000bc02sc80i00" mt7921e
check_alias "pci:v0000168Cd0000003Esv00000000sd00000000bc02sc80i00" ath10k_pci
check_alias "pci:v000014E4d000043ECsv00000000sd00000000bc02sc80i00" brcmfmac
check_alias "usb:v05E3p0761d0000dc00dsc00dp00ic08isc06ip50in00" usb_storage
check_alias "usb:v8087p0032d0000dc00dsc00dp00icE0isc01ip01in00" btusb
check_alias "usb:v0BDApB852d0000dc00dsc00dp00icFFiscFFipFFin00" rtw89_8852bu
check_alias "usb:v0E8Dp7961d0000dc00dsc00dp00icFFiscFFipFFin00" mt7921u
check_alias "usb:v0CF3p9271d0000dc00dsc00dp00icFFiscFFipFFin00" ath9k_htc
check_alias "usb:v0A5CpBD1Ed0000dc00dsc00dp00icFFiscFFipFFin00" brcmfmac

rm -f "$pkg/lib"

cat >"$pkg/usr/share/doc/$pkg_name/copyright" <<EOF
Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: Linux kernel (CIX Sky1 / Orange Pi 6)
Source:
 https://cdn.kernel.org/pub/linux/kernel/v7.x/linux-$version.tar.xz
 https://github.com/cixtech/cix-linux-main/tree/$cix_rev
 https://github.com/couchmix/couchmix/tree/main/image/boards/opi6/patches

Files: *
Copyright: 1991-2026 Linus Torvalds and Linux kernel contributors
           2024-2026 Cix Technology Group Co., Ltd.
           2026 Couchmix contributors
License: GPL-2.0-only WITH Linux-syscall-note
 On Debian systems, the complete text of the GNU General Public License
 version 2 can be found in /usr/share/common-licenses/GPL-2.
EOF

cat >"$pkg/DEBIAN/postinst" <<EOF
#!/bin/sh
set -e
version=$release
image=/boot/vmlinuz-\$version
depmod -a "\$version"
if [ -d /etc/kernel/postinst.d ]; then
    DEB_MAINT_PARAMS="\$*" run-parts --report --exit-on-error --arg="\$version" --arg="\$image" /etc/kernel/postinst.d
fi
EOF
cat >"$pkg/DEBIAN/postrm" <<EOF
#!/bin/sh
set -e
version=$release
image=/boot/vmlinuz-\$version
if [ -d /etc/kernel/postrm.d ]; then
    DEB_MAINT_PARAMS="\$*" run-parts --report --exit-on-error --arg="\$version" --arg="\$image" /etc/kernel/postrm.d
fi
EOF
chmod 0755 "$pkg/DEBIAN/postinst" "$pkg/DEBIAN/postrm"

installed_kb=$(du -sk "$pkg/boot" "$pkg/usr" | awk '{sum += $1} END {print sum}')
cat >"$pkg/DEBIAN/control" <<EOF
Package: $pkg_name
Version: $pkg_version
Architecture: arm64
Maintainer: Couchmix <dev@couchmix.gg>
Installed-Size: $installed_kb
Depends: kmod, linux-base (>= 4.3~)
Recommends: initramfs-tools | linux-initramfs-tool
Provides: linux-image
Section: kernel
Priority: optional
Homepage: https://github.com/couchmix/couchmix
Description: Linux $release kernel for Orange Pi 6 (CIX Sky1)
 Upstream Linux $version with CIX Sky1 patches ($cix_rev) and Couchmix
 Orange Pi 6 ACPI PCIe split-PHY, Mali-G720 Panthor coherency/cache,
 and HDA CMA DMA pool fixes.
EOF

(cd "$pkg" && find boot usr -type f -print0 | LC_ALL=C sort -z | xargs -0 md5sum > DEBIAN/md5sums)
chmod 0644 "$pkg/DEBIAN/md5sums"

deb="$out/${pkg_name}_${pkg_version}_arm64.deb"
dpkg-deb --root-owner-group -Zxz --build "$pkg" "$deb"

# Bundle the exact Couchmix patches + build script for corresponding-source distribution.
src_tar="$out/couchmix-opi6-kernel-patches-${pkg_version}.tar.gz"
tar --sort=name --mtime="@$SOURCE_DATE_EPOCH" --owner=0 --group=0 --numeric-owner \
    -czf "$src_tar" -C "$here" build-kernel.sh patches

echo "Built:"
ls -lh "$deb" "$src_tar"
sha256sum "$deb" "$src_tar"
stat -c '%s %n' "$deb" "$src_tar"
