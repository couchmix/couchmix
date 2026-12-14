# Shared helpers for family and board BSP scripts running inside the target chroot.

# Keep tty1 empty for labwc. The Rockchip boot script supplies a serial
# console itself. PCs also log to serial, with /dev/console on tty3.
# systemd.show_status=auto stays silent on a clean boot while still writing
# failed units and slow start jobs to /dev/console (tty3 or serial) if needed.
quiet_boot_args() {
    local args=(quiet loglevel=3 logo.nologo vt.global_cursor_default=0 fbcon=nodefer
                systemd.show_status=auto rd.udev.log_level=3 udev.log_level=3)
    case ${1:?packer} in
        rk3588) ;;
        x86_64) args+=("console=ttyS0,115200n8" console=tty3) ;;
        *) args+=(console=tty3) ;;
    esac
    printf '%s\n' "${args[*]}"
}

install_rootfs_tree() {
    local src=${1:?rootfs tree} dest=${2:-/} file rel mode owner=()
    [ -d "$src" ] || return 0
    [ "$(id -u)" != 0 ] || owner=(-o root -g root)
    while IFS= read -r -d '' file; do
        rel=${file#"$src"/}
        mode=0644
        [ ! -x "$file" ] || mode=0755
        install -D "${owner[@]}" -m "$mode" "$file" "${dest%/}/$rel"
    done < <(find "$src" -type f -print0 | sort -z)
}
