#!/bin/sh
# Runtime THP and compressed ZRAM swap tuning for x86_64 consoles.
# Sysctl settings live in 60-couchmix-x86-perf.conf; in-game C-state latency
# capping is handled per-game via /dev/cpu_dma_latency by couchmix-supervisor.
set -u

PATH="$PATH:/usr/sbin:/sbin"
export PATH

SYSFS_ROOT=${SYSFS_ROOT:-/sys}
PROC_ROOT=${PROC_ROOT:-/proc}

write_if() {
    if [ -w "$1" ]; then
        printf '%s' "$2" >"$1" 2>/dev/null || true
    fi
}

# 1. Transparent Huge Pages: keep anonymous THP always-on with async defrag
#    (avoids direct-compaction pauses during allocations) and enable shmem THP
#    within_size for Wayland/Mesa shared buffers.
thp="$SYSFS_ROOT/kernel/mm/transparent_hugepage"
write_if "$thp/enabled" always
write_if "$thp/defrag" defer+madvise
write_if "$thp/shmem_enabled" within_size

# 2. Compressed ZRAM swap: 50% of RAM capped at 4 GiB, preferring LZ4 (built
#    into Debian's amd64 kernel) with lzo-rle / zstd fallback. Idempotent if
#    swap is already active.
swaps="$PROC_ROOT/swaps"
zram="$SYSFS_ROOT/block/zram0"
if [ ! -r "$swaps" ] || [ "$(wc -l <"$swaps")" -le 1 ]; then
    if [ ! -d "$zram" ] && command -v modprobe >/dev/null 2>&1; then
        modprobe zram num_devices=1 2>/dev/null || true
    fi
    if [ -w "$zram/disksize" ] && [ -r "$PROC_ROOT/meminfo" ]; then
        mem_kb=$(awk '/^MemTotal:/ { print $2; exit }' "$PROC_ROOT/meminfo")
        if [ -n "${mem_kb:-}" ] && [ "$mem_kb" -gt 0 ]; then
            zram_bytes=$(( mem_kb * 512 ))
            max_bytes=$(( 4 * 1024 * 1024 * 1024 ))
            if [ "$zram_bytes" -gt "$max_bytes" ]; then
                zram_bytes=$max_bytes
            fi
            if [ "$zram_bytes" -ge $(( 256 * 1024 * 1024 )) ]; then
                algos=$(cat "$zram/comp_algorithm" 2>/dev/null || true)
                case " $algos " in
                    *" lz4 "*|*" [lz4] "*) write_if "$zram/comp_algorithm" lz4 ;;
                    *" lzo-rle "*|*" [lzo-rle] "*) write_if "$zram/comp_algorithm" lzo-rle ;;
                    *" zstd "*|*" [zstd] "*) write_if "$zram/comp_algorithm" zstd ;;
                esac
                write_if "$zram/disksize" "$zram_bytes"
                if command -v mkswap >/dev/null 2>&1 && command -v swapon >/dev/null 2>&1; then
                    mkswap -q /dev/zram0 && swapon -p 100 /dev/zram0 || \
                        echo "couchmix-x86-tune: zram0 swap activation failed" >&2
                fi
                write_if "$PROC_ROOT/sys/vm/page-cluster" 0
            fi
        fi
    fi
fi

exit 0
