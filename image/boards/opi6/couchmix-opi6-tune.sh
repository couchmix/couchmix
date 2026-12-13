#!/bin/sh
# Runtime memory tuning (64 KiB ARM64 contpte mTHP and LZ4 ZRAM swap) for Orange Pi 6.
# Sysctl settings live in 60-couchmix-opi6-perf.conf and storage queues in
# 65-couchmix-opi6-storage.rules; this script only configures knobs without native files.
set -u

SYSFS_ROOT=${SYSFS_ROOT:-/sys}
PROC_ROOT=${PROC_ROOT:-/proc}

write_if() {
    if [ ! -e "$1" ]; then
        return 0
    fi
    if ! printf '%s\n' "$2" >"$1"; then
        echo "couchmix-opi6-tune: failed to write '$2' to $1" >&2
    fi
}

# 1. ARM64 64 KiB contiguous PTE (contpte) mTHP + async THP defrag + shmem within_size.
thp="$SYSFS_ROOT/kernel/mm/transparent_hugepage"
write_if "$thp/enabled" always
write_if "$thp/defrag" defer+madvise
write_if "$thp/shmem_enabled" within_size
write_if "$thp/hugepages-64kB/enabled" always
write_if "$thp/hugepages-128kB/enabled" madvise
write_if "$thp/hugepages-256kB/enabled" madvise
write_if "$thp/hugepages-512kB/enabled" madvise
write_if "$thp/hugepages-2048kB/enabled" inherit

# 2. Compressed LZ4 ZRAM swap (up to half of RAM, capped at 4 GiB) if no swap exists.
swaps="$PROC_ROOT/swaps"
zram="$SYSFS_ROOT/block/zram0"
if [ ! -s "$swaps" ] || [ "$(wc -l <"$swaps")" -le 1 ]; then
    if [ -e "$zram/disksize" ] || modprobe zram num_devices=1 2>/dev/null; then
        if [ -w "$zram/disksize" ] && [ "$(cat "$zram/disksize" 2>/dev/null || echo 0)" = 0 ]; then
            mem_kb=$(awk '/^MemTotal:/ {print $2; exit}' "$PROC_ROOT/meminfo" 2>/dev/null || echo 0)
            zram_bytes=$(( (mem_kb / 2) * 1024 ))
            max_bytes=$(( 4 * 1024 * 1024 * 1024 ))
            if [ "$zram_bytes" -gt "$max_bytes" ]; then
                zram_bytes=$max_bytes
            fi
            if [ "$zram_bytes" -ge $(( 256 * 1024 * 1024 )) ]; then
                write_if "$zram/comp_algorithm" lz4
                write_if "$zram/disksize" "$zram_bytes"
                if command -v mkswap >/dev/null 2>&1 && command -v swapon >/dev/null 2>&1; then
                    mkswap -q /dev/zram0 && swapon -p 100 /dev/zram0 || \
                        echo "couchmix-opi6-tune: failed to activate /dev/zram0" >&2
                fi
            fi
        fi
    fi
fi

exit 0
