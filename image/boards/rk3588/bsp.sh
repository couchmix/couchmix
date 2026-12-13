# RK3588 target chroot. All vendor bytes were verified before entering it.
# Only the installed kernel, DTBs and board U-Boot may come from Armbian APT.
install_rk3588_kernel() {
    local vendor_board=${1:?U-Boot target} dtb=${2:?DTB without suffix}
    local bsp=/tmp/couchmix-bsp cli=/tmp/rk3588-cli
    local kernel=linux-image-vendor-rk35xx dtbs=linux-dtb-vendor-rk35xx
    local uboot=linux-u-boot-$vendor_board-vendor board_cli=armbian-bsp-cli-$vendor_board-vendor
    local pkg version abi
    apt-get update -qq
    apt-get install -y --no-install-recommends initramfs-tools busybox u-boot-tools firmware-misc-nonfree \
        "$(realpath "$bsp/$kernel")" "$(realpath "$bsp/$dtbs")" "$(realpath "$bsp/$uboot")"
    # Install from the verified files before adding the vendor index. APT can
    # retain a locked version even after the vendor prunes it from that index.
    install -D -m 644 "$CM_REPO/image/keys/armbian.gpg" /usr/share/keyrings/couchmix-armbian.gpg
    echo 'deb [signed-by=/usr/share/keyrings/couchmix-armbian.gpg] https://apt.armbian.com trixie main' \
        >/etc/apt/sources.list.d/armbian.list
    {
        for pkg in "$kernel" "$dtbs" "$uboot"; do
            version=$(dpkg-deb -f "$bsp/$pkg" Version)
            printf 'Package: %s\nPin: version %s\nPin-Priority: 990\n\n' "$pkg" "$version"
        done
        printf 'Package: *\nPin: origin apt.armbian.com\nPin-Priority: -1\n'
    } >/etc/apt/preferences.d/60-couchmix-armbian
    # The CLI package depends on Armbian base-files, branding and services.
    # Extract only the boot script and the hardware glue used by this board.
    dpkg-deb -x "$bsp/$board_cli" "$cli"
    install -m 644 "$cli/usr/share/armbian/boot.cmd" /boot/boot.cmd
    install -D -m 644 "$CM_REPO/image/boards/rk3588/boot-script.copyright" \
        "/usr/share/doc/$board_cli/copyright"
    install -m 644 /usr/lib/u-boot/LICENSE "/usr/share/doc/$uboot/copyright"
    install -m 644 "$CM_REPO/image/boards/rk3588/LICENSE.rkbin" "/usr/share/doc/$uboot/"
    install -D -m 644 "$CM_REPO/image/boards/rk3588/sources" /usr/share/doc/couchmix-bsp/sources
    abi=$(basename "$(readlink -f /boot/Image)")
    abi=${abi#vmlinuz-}
    test -s "/boot/vmlinuz-$abi"
    test -s "/boot/initrd.img-$abi"
    test -s "/boot/dtb/rockchip/$dtb.dtb"
    test -s /boot/dtb/rockchip/overlay/rockchip-rk3588-panthor-gpu.dtbo
    test -s /usr/lib/firmware/arm/mali/arch10.8/mali_csffw.bin
    mkimage -A arm64 -O linux -T ramdisk -C none -n uInitrd -d "/boot/initrd.img-$abi" "/boot/uInitrd-$abi"
    ln -sfn "uInitrd-$abi" /boot/uInitrd
    install -D -m 644 "$CM_REPO/console/pi/boot/couchmix-no-hdmi-cec.dtbo" /boot/overlay-user/couchmix-no-hdmi-cec.dtbo
    cat >/boot/armbianEnv.txt <<BOOT
verbosity=1
console=serial
serialcon=ttyFIQ0
bootlogo=false
rootdev=PARTLABEL=ROOT_A
rootfstype=ext4
fdtfile=rockchip/$dtb.dtb
overlay_prefix=rockchip-rk3588
overlays=panthor-gpu
user_overlays=couchmix-no-hdmi-cec
extraargs=cma=256M cgroup_enable=memory video=HDMI-A-1:1920x1080@60 quiet
BOOT
    install_rk3588_tuning
}

install_rk3588_tuning() {
    local rk_dir=$CM_REPO/image/boards/rk3588

    # Hardware, GPU/Panthor, DDR/DMC, IRQ and storage tuning (udev-triggered for
    # loadable modules so there is no boot-order race with panthor).
    install -D -m 755 "$rk_dir/couchmix-rk3588-tune" /usr/local/libexec/couchmix-rk3588-tune
    install -D -m 644 "$rk_dir/couchmix-rk3588-tune.service" /etc/systemd/system/couchmix-rk3588-tune.service
    systemctl --no-reload enable couchmix-rk3588-tune.service
    install -D -m 644 "$rk_dir/60-couchmix-rk3588-tuning.rules" /etc/udev/rules.d/60-couchmix-rk3588-tuning.rules
    install -D -m 644 "$rk_dir/99-couchmix-rk3588-perf.conf" /etc/sysctl.d/99-couchmix-rk3588-perf.conf

    # Grant negative nice ONLY (no RTPRIO or elevated memlock) so labwc on tty1
    # (-10), couchmix-input (-12), and couchmix-launcher (-5) can run above
    # normal tasks while defaulting all other user services and games to nice 0.
    install -d /etc/security/limits.d /etc/systemd/user.conf.d
    cat > /etc/security/limits.d/30-couchmix-nice.conf <<'LIMITS'
couchmix - nice -12
LIMITS
    cat > /etc/systemd/user.conf.d/10-couchmix-default-nice.conf <<'CONF'
[Manager]
DefaultLimitNICE=0
CONF

    # Keep background daemons on Cortex-A55 little cores (0-3) and elevate input
    # and launcher responsiveness while keeping supervisor/games at nice 0.
    for svc in NetworkManager.service avahi-daemon.service wpa_supplicant.service bluetooth.service; do
        install -d "/etc/systemd/system/${svc}.d"
        cat > "/etc/systemd/system/${svc}.d/couchmix-little-cores.conf" <<'UNIT'
[Service]
AllowedCPUs=0-3
CPUAffinity=0-3
Nice=5
UNIT
    done
    install -d /etc/systemd/user/couchmix-input.service.d
    cat > /etc/systemd/user/couchmix-input.service.d/couchmix-perf.conf <<'UNIT'
[Service]
LimitNICE=-12
Nice=-12
CPUWeight=300
UNIT
    install -d /etc/systemd/user/couchmix-launcher.service.d
    cat > /etc/systemd/user/couchmix-launcher.service.d/couchmix-perf.conf <<'UNIT'
[Service]
LimitNICE=-5
Nice=-5
UNIT
    for svc in couchmix-system.service couchmix-bt.service; do
        install -d "/etc/systemd/user/${svc}.d"
        cat > "/etc/systemd/user/${svc}.d/couchmix-perf.conf" <<'UNIT'
[Service]
CPUAffinity=0-3
Nice=5
CPUWeight=50
UNIT
    done

    # Low-latency Bluetooth gamepad reconnection and BLE polling interval (7.5-11.25 ms).
    python3 - <<'PY'
import os
p = "/etc/bluetooth/main.conf"
txt = open(p).read() if os.path.exists(p) else "[General]\n[LE]\n"
marker = "# couchmix-lowlatency-bt"
if marker not in txt:
    lines = txt.splitlines(True)
    out = []
    has_gen = has_le = False
    for line in lines:
        out.append(line)
        s = line.strip()
        if s == "[General]":
            has_gen = True
            out.append(f"{marker}\nFastConnectable = true\n")
        elif s == "[LE]":
            has_le = True
            out.append(f"{marker}\nMinConnectionInterval=6\nMaxConnectionInterval=9\nConnectionLatency=0\nConnectionSupervisionTimeout=500\n")
    if not has_gen:
        out.append(f"\n[General]\n{marker}\nFastConnectable = true\n")
    if not has_le:
        out.append(f"\n[LE]\n{marker}\nMinConnectionInterval=6\nMaxConnectionInterval=9\nConnectionLatency=0\nConnectionSupervisionTimeout=500\n")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    open(p, "w").write("".join(out))
PY
}
