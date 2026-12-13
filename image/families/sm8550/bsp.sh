# SM8550 target chroot. All vendor bytes were verified before entering it.
# Only the installed kernel and DTBs may come from Armbian APT.
# shellcheck source=image/families/arm64-uefi/bsp.sh
source "$CM_REPO/image/families/arm64-uefi/bsp.sh"

install_sm8550_kernel() {
    local dtb=${1:?DTB relative to /boot/dtb, e.g. qcom/qcs8550-ayn-odin2portal.dtb}
    local bsp=/tmp/couchmix-bsp
    local kernel=linux-image-current-sm8550 dtbs=linux-dtb-current-sm8550
    local pkg version abi
    apt-get update -qq
    apt-get install -y --no-install-recommends \
        initramfs-tools busybox grub-efi-arm64-bin grub-common qrtr-tools alsa-ucm-conf \
        "$(realpath "$bsp/$kernel")" "$(realpath "$bsp/$dtbs")"
    # Install from the verified files before adding the vendor index. APT can
    # retain a locked version even after the vendor prunes it from that index.
    install -D -m 644 "$CM_REPO/image/keys/armbian.gpg" /usr/share/keyrings/couchmix-armbian.gpg
    echo 'deb [signed-by=/usr/share/keyrings/couchmix-armbian.gpg] https://apt.armbian.com trixie main' \
        >/etc/apt/sources.list.d/armbian.list
    {
        for pkg in "$kernel" "$dtbs"; do
            version=$(dpkg-deb -f "$bsp/$pkg" Version)
            printf 'Package: %s\nPin: version %s\nPin-Priority: 990\n\n' "$pkg" "$version"
        done
        printf 'Package: *\nPin: origin apt.armbian.com\nPin-Priority: -1\n'
    } >/etc/apt/preferences.d/60-couchmix-armbian
    install -D -m 644 "$CM_REPO/image/families/sm8550/sources" /usr/share/doc/couchmix-bsp/sources
    install -d /etc/couchmix
    printf '%s\n' "$dtb" >/etc/couchmix/sm8550-dtb
    abi=$(basename "$(readlink -f /boot/Image)")
    abi=${abi#vmlinuz-}
    test -s "/boot/vmlinuz-$abi"
    test -s "/boot/dtb-$abi/$dtb"
    install_arm64_grub
    # Load Qualcomm nvmem reboot-mode (so "systemctl reboot bootloader" lands
    # back in OpenABL Fastboot hands-free) and PWM fan early. qcom_q6v5_pas and
    # qcom_battmgr are loaded by the board firmware service after /data mounts.
    cat >/etc/modules-load.d/couchmix-sm8550.conf <<'MODS'
nvmem-reboot-mode
pwm-fan
MODS
}
