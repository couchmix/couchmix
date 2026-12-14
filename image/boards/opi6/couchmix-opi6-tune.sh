#!/bin/sh
# Runtime CPU, GPU, IRQ, and memory tuning for Orange Pi 6 (CIX P1 / Sky1).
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

pin_irq_list() {
    pat=$1
    target=$2
    interrupts="$PROC_ROOT/interrupts"
    [ -r "$interrupts" ] || return 0
    awk -v p="$pat" '$0 ~ p { sub(/:$/, "", $1); if ($1 ~ /^[0-9]+$/) print $1 }' "$interrupts" | \
    while read -r irq; do
        write_if "$PROC_ROOT/irq/$irq/smp_affinity_list" "$target"
    done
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
if [ ! -r "$swaps" ] || [ "$(wc -l <"$swaps")" -le 1 ]; then
    if [ -e "$zram/disksize" ] || modprobe zram num_devices=1 2>/dev/null; then
        if [ -w "$zram/disksize" ] && [ "$(cat "$zram/disksize" 2>/dev/null || echo 0)" = 0 ]; then
            mem_kb=$(awk '/^MemTotal:/ {print $2; exit}' "$PROC_ROOT/meminfo" 2>/dev/null || echo 0)
            zram_bytes=$(( (mem_kb / 2) * 1024 ))
            max_bytes=$(( 4 * 1024 * 1024 * 1024 ))
            if [ "$zram_bytes" -gt "$max_bytes" ]; then
                zram_bytes=$max_bytes
            fi
            if [ "$zram_bytes" -ge $(( 256 * 1024 * 1024 )) ]; then
                algos=$(cat "$zram/comp_algorithm" 2>/dev/null || true)
                case " $algos " in
                    *" lz4 "*|*" [lz4] "*) write_if "$zram/comp_algorithm" lz4 ;;
                    *" lzo-rle "*|*" [lzo-rle] "*) write_if "$zram/comp_algorithm" lzo-rle ;;
                esac
                write_if "$zram/disksize" "$zram_bytes"
                if command -v mkswap >/dev/null 2>&1 && command -v swapon >/dev/null 2>&1; then
                    mkswap -q /dev/zram0 && swapon -p 100 /dev/zram0 || \
                        echo "couchmix-opi6-tune: failed to activate /dev/zram0" >&2
                fi
            fi
        fi
    fi
fi

# 3. Lock all CPU clusters to performance without clamping scaling_min_freq so
#    ACPI Processor thermal cooling stays unconstrained, and disable deep
#    cpuidle LPI-1/LPI-2 states (360-500 us exit latency) while keeping LPI-0/WFI.
for policy in "$SYSFS_ROOT"/devices/system/cpu/cpufreq/policy*; do
    [ -d "$policy" ] || continue
    write_if "$policy/scaling_governor" performance
done
for state in "$SYSFS_ROOT"/devices/system/cpu/cpu*/cpuidle/state[1-9]*/disable; do
    [ -e "$state" ] || continue
    write_if "$state" 1
done

# 4. Keep Mali-G720 (CIXH5000:00) runtime-active to reduce idle-resume stalls
#    (~54 ms -> ~28 ms after 7 s idle) and raise its devfreq floor to 600 MHz
#    when available — eliminating sluggish 72 MHz ramp frames while preserving
#    asymmetric 600-1000 MHz SCMI DVFS and keeping idle GPU temp within +1-2 C
#    of stock (vs +5 C when pinned at 1000 MHz).
write_if "$SYSFS_ROOT/bus/platform/devices/CIXH5000:00/power/control" on
gpu_df="$SYSFS_ROOT/class/devfreq/CIXH5000:00"
if [ -d "$gpu_df" ]; then
    avail_freqs=$(cat "$gpu_df/available_frequencies" 2>/dev/null || true)
    case " $avail_freqs " in
        *" 600000000 "*)
            write_if "$gpu_df/min_freq" 600000000
            ;;
    esac
fi

# 5. Spread hot Sky1 hardware IRQs off the primary 2.6 GHz A720 core (CPU 0):
#    - CPU 6 (2.3 GHz A720): Panthor Mali-G720 GPU IRQs
#    - CPU 7 (2.3 GHz A720): Linlon DPU display vblank IRQs
#    - CPU 2 (1.8 GHz A520): USB / microSD reader xHCI IRQs
pin_irq_list "panthor-(job|gpu|mmu)" 6
pin_irq_list "CIXH5010:" 7
pin_irq_list "xhci-hcd:usb" 2

exit 0
