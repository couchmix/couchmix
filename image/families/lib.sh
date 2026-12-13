# Shared helpers for family and board BSP scripts running inside the target chroot.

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
