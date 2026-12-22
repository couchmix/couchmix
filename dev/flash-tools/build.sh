#!/usr/bin/env bash
# Build in an empty work directory. Native Linux/macOS; Windows is cross-built
# with pinned LLVM-MinGW on Linux. No USB hardware or elevation is required.
set -eo pipefail
target=${1:?target}
out=$(mkdir -p "${2:?output directory}" && cd "$2" && pwd)
recipe=$(cd "$(dirname "$0")" && pwd)
pi_rev=2a2d584a5d9c292ce9f82add97a7af4a561574d3
rk_rev=304f073752fd25c854e1bcf05d8e7f925b1f4e14
radxa_rev=69de99907a4b51e4012c704502d234ea3c0f0423
usb_sha=5977fc950f8d1395ccea9bd48c06b3f808fd3c2c961b44b0c2e6e29fc3a70a85
llvm_sha=a6e2251b0e80035795726afe6b8f5be7c095826ff28434188ce18c4b82f0802b

source_tree() {
    git init -q "$1"
    git -C "$1" fetch -q --depth 1 "https://github.com/$2.git" "$3"
    git -C "$1" checkout --quiet --detach FETCH_HEAD
    test "$(git -C "$1" rev-parse HEAD)" = "$3"
}

download() {
    curl -fsSL --retry 3 --proto '=https' --proto-redir '=https' "$2" -o "$1"
    python3 -c 'import hashlib,pathlib,sys
if hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest() != sys.argv[2]:
    raise SystemExit("download checksum mismatch for " + sys.argv[1])' "$1" "$3"
}

source_tree pi raspberrypi/usbboot "$pi_rev"
source_tree rk rockchip-linux/rkdeveloptool "$rk_rev"
download libusb.tar.bz2 https://github.com/libusb/libusb/releases/download/v1.0.29/libusb-1.0.29.tar.bz2 "$usb_sha"
tar -xjf libusb.tar.bz2

if [[ "$target" == common ]]; then
    cp pi/mass-storage-gadget64/boot.img "$out/pi5-boot.img"
    cp pi/mass-storage-gadget64/config.txt "$out/pi5-config.txt"
    cp pi/firmware/bootfiles.bin "$out/pi5-bootfiles.bin"
    # Extract Pi's signed driver catalog and unmodified INF from the official
    # Imager installer. This build never executes the installer.
    download imager.exe https://github.com/raspberrypi/rpi-imager/releases/download/v2.0.12/imager-v2.0.12.exe \
        98bff90afe23339d0768915f6f68d35ac254740ec1eac2082ebeaa9ba41bc8e3
    source_tree inno russellbanks/inno 28093a681b94c74d24eb3ca9ca5b420a75f2b74c
    cargo run --quiet --locked --manifest-path inno/Cargo.toml -- imager.exe -e "$out" -f 'rpiboot-winusb\.(cat|inf)$'
    test -s "$out/rpiboot-winusb.cat" && test -s "$out/rpiboot-winusb.inf"
    # This version is byte-identical to Radxa's ROCK 5C recommended loader.
    download "$out/rk3588_spl_loader_v1.22.114.bin" \
        "https://raw.githubusercontent.com/radxa/rkbin/$radxa_rev/bin/rk35/rk3588_spl_loader_v1.22.114.bin" \
        a18c9a2f50df132242e3fb1d770672d829872a6bfffae1997e64cb6cfeb1d932
    source_tree rkbin radxa/rkbin "$radxa_rev"
    # Build the verified RAM repartition bootstrappers for AYN Odin 2 Portal
    # (SM8550) and AYN Odin 3 (SM8750) from pinned Armbian kernel/DTB mirrors
    # and Debian Trixie arm64 busybox-static + gdisk runtime packages.
    sm8550_mirror=https://github.com/couchmix/flash-tools/releases/download/bsp-sm8550-26.11.6
    sm8750_mirror=https://github.com/couchmix/flash-tools/releases/download/bsp-sm8750-26.11.9
    deb_snap=https://snapshot.debian.org/archive/debian/20261115T083001Z
    mkdir -p odin-boot/sysroot odin-boot/kroot odin3-boot/kroot
    download odin-boot/linux-image.deb \
        "$sm8550_mirror/linux-image-current-sm8550_26.11.6_arm64__6.18.67-S1843-D0000-P8ff9-Cbe55-He211-HKff8b-Vc222-Bb2d8-CVE7c36-R448a.deb" \
        1d74bb3e9a72f0ea256680605101240e1b9081d21a775314ffbc148d6a636eb6
    download odin-boot/linux-dtb.deb \
        "$sm8550_mirror/linux-dtb-current-sm8550_26.11.6_arm64__6.18.67-S1843-D0000-P8ff9-Cbe55-He211-HKff8b-Vc222-Bb2d8-CVE7c36-R448a.deb" \
        2b05c40a5557ea43a01bf21970254cb7b0953df48824f46e8a0f84615a7549a2
    dpkg-deb -x odin-boot/linux-image.deb odin-boot/kroot
    dpkg-deb -x odin-boot/linux-dtb.deb odin-boot/kroot
    download odin3-boot/linux-image.deb \
        "$sm8750_mirror/linux-image-edge-sm8750_26.11.9_arm64__7.3.7-Sc75c-D0000-P1973-Ce542-H118d-HKff8b-Vc222-B4b46-R448a.deb" \
        323b01277fd05eba2cf2472a17db7a12153ca4b1d338587f81aae1af1967d14a
    download odin3-boot/linux-dtb.deb \
        "$sm8750_mirror/linux-dtb-edge-sm8750_26.11.9_arm64__7.3.7-Sc75c-D0000-P1973-Ce542-H118d-HKff8b-Vc222-B4b46-R448a.deb" \
        12bc5b0d6342477754b144267a9203a46f80291649545cf814aec6ad7479af3b
    dpkg-deb -x odin3-boot/linux-image.deb odin3-boot/kroot
    dpkg-deb -x odin3-boot/linux-dtb.deb odin3-boot/kroot
    download odin-boot/busybox-static.deb "$deb_snap/pool/main/b/busybox/busybox-static_1.37.0-6+b9_arm64.deb" \
        c833be48abfa16bc19c4966ec93e289ff1ce5d2f1476cad3a57bd105378cd15c
    download odin-boot/gdisk.deb "$deb_snap/pool/main/g/gdisk/gdisk_1.0.10-2+b1_arm64.deb" \
        b6b48390e63bff9d18b32be3270910fab83f8c14117d49ada13cba8a2a75c7e9
    download odin-boot/libc6.deb "$deb_snap/pool/main/g/glibc/libc6_2.41-12+deb13u4_arm64.deb" \
        8784eda966b189c777a384dac5ce009e8fc9b52d006926c5a013e7fa8aa688cc
    download odin-boot/libgcc-s1.deb "$deb_snap/pool/main/g/gcc-14/libgcc-s1_14.2.0-19_arm64.deb" \
        1108bc87879833d6d9a145f22a4a15cddb34e065b4b5f4b97bee586adbac2851
    download odin-boot/libstdc++6.deb "$deb_snap/pool/main/g/gcc-14/libstdc++6_14.2.0-19_arm64.deb" \
        6669b0c52a2e7c6af9adfdabce3ff6e286065cdfbc7b85280862b5f799daebee
    download odin-boot/libpopt0.deb "$deb_snap/pool/main/p/popt/libpopt0_1.19+dfsg-2_arm64.deb" \
        b58ba178effc24280c4c6be3cf2c93a34607e18ad76b2f74b2de818136699076
    download odin-boot/libuuid1.deb "$deb_snap/pool/main/u/util-linux/libuuid1_2.41.5-0+deb13u1_arm64.deb" \
        448ad6b190184dbff24508ef2eda88bd737a5ffc0f9750eb779fcf9885292bea
    for deb in odin-boot/busybox-static.deb odin-boot/gdisk.deb odin-boot/libc6.deb \
               odin-boot/libgcc-s1.deb odin-boot/libstdc++6.deb odin-boot/libpopt0.deb odin-boot/libuuid1.deb; do
        dpkg-deb -x "$deb" odin-boot/sysroot
    done
    repo_root=$(cd "$recipe/../.." && pwd)
    odin_kernel=$(echo odin-boot/kroot/boot/vmlinuz-*)
    odin_dtb=$(echo odin-boot/kroot/boot/dtb-*/qcom/qcs8550-ayn-odin2portal.dtb)
    odin3_kernel=$(echo odin3-boot/kroot/boot/vmlinuz-*)
    odin3_dtb=$(echo odin3-boot/kroot/boot/dtb-*/qcom/cq8725s-ayn-odin3.dtb)
    odin_bb=$(test -x odin-boot/sysroot/usr/bin/busybox && echo odin-boot/sysroot/usr/bin/busybox || echo odin-boot/sysroot/bin/busybox)
    odin_sgdisk=$(test -x odin-boot/sysroot/usr/sbin/sgdisk && echo odin-boot/sysroot/usr/sbin/sgdisk || echo odin-boot/sysroot/sbin/sgdisk)
    python3 "$repo_root/image/boards/odin2portal/build-bootstrap.py" \
        --kernel "$odin_kernel" \
        --dtb "$odin_dtb" \
        --busybox "$odin_bb" \
        --sgdisk "$odin_sgdisk" \
        --sysroot odin-boot/sysroot \
        -o "$out/odin2portal-bootstrap.img"
    test -s "$out/odin2portal-bootstrap.img"
    python3 "$repo_root/image/boards/odin3/build-bootstrap.py" \
        --kernel "$odin3_kernel" \
        --dtb "$odin3_dtb" \
        --busybox "$odin_bb" \
        --sgdisk "$odin_sgdisk" \
        --sysroot odin-boot/sysroot \
        -o "$out/odin3-bootstrap.img"
    test -s "$out/odin3-bootstrap.img"
    cat pi/LICENSE pi/LICENSE.firmware rk/license.txt libusb-1.0.29/COPYING rkbin/LICENSE > "$out/LICENSES.txt"
    printf '\nRaspberry Pi Imager WinUSB driver files, Copyright (C) 2025 Raspberry Pi Ltd, Apache-2.0.\n' >> "$out/LICENSES.txt"
    printf '\nOdin 2 Portal RAM repartition bootstrapper bundles Armbian Linux 6.18.67-current-sm8550 (GPL-2.0), Debian Trixie arm64 busybox-static (GPL-2.0), gdisk/sgdisk (GPL-2.0), glibc/libstdc++/libgcc_s (LGPL/GPL-3.0-with-GCC-exception), libpopt0 (MIT), and libuuid1 (BSD-3-Clause).\n' >> "$out/LICENSES.txt"
    printf '\nOdin 3 UEFI RAM repartition bootstrapper bundles Armbian Linux 7.3.7-edge-sm8750 (GPL-2.0) and the same Debian Trixie arm64 busybox-static, gdisk/sgdisk, glibc, libstdc++, libgcc_s, libpopt0, and libuuid1 runtime.\n' >> "$out/LICENSES.txt"
    cp pi/mass-storage-gadget64/README.md "$out/firmware-sources.txt"
    printf '\nPi firmware and blobs: https://github.com/raspberrypi/usbboot/tree/%s\nRadxa RK3588 loader: https://github.com/radxa/rkbin/tree/%s\nOdin 2 Portal bootstrap kernel/DTB: %s\nOdin 3 bootstrap kernel/DTB: %s\nOdin bootstrap userspace: %s\n' \
        "$pi_rev" "$radxa_rev" "$sm8550_mirror" "$sm8750_mirror" "$deb_snap" >> "$out/firmware-sources.txt"
    mkdir sources
    git -C pi archive --prefix=usbboot/ HEAD -- '*.c' '*.h' LICENSE LICENSE.firmware Makefile msd/bootcode.bin msd/start.elf | tar x -C sources
    git -C rk archive --prefix=rkdeveloptool/ HEAD | tar x -C sources
    cp libusb.tar.bz2 "$recipe"/*.patch "$recipe/build.sh" "$recipe/windows-stream.h" "$recipe/windows.manifest" "$recipe/"*bind-rockusb.c sources/
    cp "$repo_root/image/boards/odin2portal/build-bootstrap.py" sources/odin2portal-build-bootstrap.py
    cp "$repo_root/image/boards/odin3/build-bootstrap.py" sources/odin3-build-bootstrap.py
    tar czf "$out/flash-tools-source.tar.gz" -C sources .
    exit
fi

git -C pi apply "$recipe/rpiboot.patch"
git -C rk apply "$recipe/rkdeveloptool.patch"
cp "$recipe/windows-stream.h" pi/
prefix="$PWD/local"
configure=()
link=()
resource=()
suffix=
case "$target" in
    linux-*) configure+=(--disable-udev); link+=(-static) ;;
    darwin-*) export MACOSX_DEPLOYMENT_TARGET=12.0 ;;
    windows-*)
        llvm=llvm-mingw-20261202-ucrt-ubuntu-22.04-x86_64
        download llvm.tar.xz "https://github.com/mstorsjo/llvm-mingw/releases/download/20261202/$llvm.tar.xz" "$llvm_sha"
        tar xJf llvm.tar.xz
        export PATH="$PWD/$llvm/bin:$PATH"
        case "$target" in
            windows-arm64) host=aarch64-w64-mingw32 ;;
            windows-x64) host=x86_64-w64-mingw32 ;;
            *) exit 2 ;;
        esac
        export CC=$host-gcc CXX=$host-g++
        configure+=("--host=$host")
        link+=(-static)
        suffix=.exe
        cp "$recipe/windows.manifest" .
        echo '1 24 "windows.manifest"' > manifest.rc
        "$host-windres" manifest.rc -o manifest.o
        resource+=("$PWD/manifest.o")
        binder="$out/bind-rockusb-$target.exe"
        binding_flags=(-municode -O2 -Wall -Wextra -static)
        binding_libs=(manifest.o -lsetupapi -lcfgmgr32 -ladvapi32)
        "$CC" "${binding_flags[@]}" "$recipe/bind-rockusb.c" "${binding_libs[@]}" -o "$binder"
        if [[ -n "${WINDOWS_SMOKE_DIR:-}" ]]; then
            mkdir -p "$WINDOWS_SMOKE_DIR"
            "$CC" "${binding_flags[@]}" "$recipe/test-bind-rockusb.c" "${binding_libs[@]}" \
                -o "$WINDOWS_SMOKE_DIR/test-bind-rockusb.exe"
        fi
        ;;
    *) exit 2 ;;
esac

(cd libusb-1.0.29 && ./configure --prefix="$prefix" --disable-shared --enable-static "${configure[@]}" && make -j4 && make install)
export PKG_CONFIG_LIBDIR="$prefix/lib/pkgconfig"
# pkg-config emits linker tokens (including platform framework pairs).
read -r -a usb_libs <<< "$(pkg-config --static --libs libusb-1.0)"
# Do not embed earlier boards' default firmware in the executable. Pi 5 always
# gets bootcode from the pinned bootfiles.bin and uses the supplied boot.img.
echo 'unsigned char msd_bootcode_bin[] = {0}; unsigned int msd_bootcode_bin_len = 0;' > pi/msd/bootcode.h
echo 'unsigned char msd_start_elf[] = {0}; unsigned int msd_start_elf_len = 0;' > pi/msd/start.h
echo '#define PACKAGE_VERSION "1.32 (Couchmix 304f0737)"' > rk/config.h
pi="$out/rpiboot-$target$suffix"
rk="$out/rkdeveloptool-$target$suffix"
"${CC:-cc}" -O2 -I"$prefix/include/libusb-1.0" -DGIT_VER='"2a2d584a"' -DPKG_VER='"couchmix"' \
    -DBUILD_DATE='"2026/12/02"' -DDEFAULT_MSG_DIR='"mass-storage-gadget64/"' \
    pi/main.c pi/bootfiles.c pi/decode_duid.c "${resource[@]}" "${usb_libs[@]}" "${link[@]}" -o "$pi"
"${CXX:-c++}" -std=gnu++11 -O2 -fno-strict-aliasing -D_FILE_OFFSET_BITS=64 -D_LARGE_FILE \
    -I"$prefix/include/libusb-1.0" rk/*.cpp "${resource[@]}" "${usb_libs[@]}" "${link[@]}" -o "$rk"
if [[ "$target" == darwin-* ]]; then
    for binary in "$pi" "$rk"; do
        codesign --force --sign - "$binary"
        codesign --verify "$binary"
        if otool -L "$binary" | tail -n +2 | grep -Ev '^[[:space:]]+(/System/Library/|/usr/lib/)'; then
            echo "unexpected external dylib" >&2; exit 1
        fi
    done
elif [[ "$target" == windows-* ]]; then
    for binary in "$pi" "$rk" "$binder"; do
        if "$host-objdump" -p "$binary" | grep -Ei 'DLL Name: (lib|cyg|msys)'; then
            echo "unexpected external DLL" >&2; exit 1
        fi
    done
elif readelf -l "$pi" "$rk" | grep -q INTERP; then
    echo "unexpected dynamic ELF interpreter" >&2; exit 1
fi
