# Keep the selector's progress and diagnostics on the UART.
setenv stdout serial
setenv stderr serial

# First script on p1. The pinned vendor distro boot sets these to the medium
# and partition from which it loaded us, including for NVMe and USB.
setenv cmx_card ${devnum}:${distro_bootpart}

# Four-byte records "CMXA", "CMXB", and "CMX-" in the vendor's scratch RAM
# below ramdisk_addr_r. FAT DMA may touch a sector or cache line beyond
# a four-byte read; keep each reference on a separate 4 KiB boundary.
# Bounded reads reject extra or truncated bytes. Rockchip's vendor U-Boot
# formats filesize with a 0x prefix ("0x4"), while mainline U-Boot emits "4".
mw.l 0x09001000 41584d43 1
mw.l 0x09002000 42584d43 1
mw.l 0x09003000 2d584d43 1
setenv cmx_read 'setenv cmx_value invalid; if fatload ${devtype} ${cmx_card} 0x09000000 ${cmx_name} 5 && test "${filesize}" = "4" -o "${filesize}" = "0x4"; then if cmp.b 0x09000000 0x09001000 4; then setenv cmx_value A; elif cmp.b 0x09000000 0x09002000 4; then setenv cmx_value B; elif cmp.b 0x09000000 0x09003000 4; then setenv cmx_value clear; fi; fi'

setenv cmx_name default.env
run cmx_read
if test "${cmx_value}" != A && test "${cmx_value}" != B; then
    setenv cmx_name backup.env
    run cmx_read
fi
if test "${cmx_value}" = A || test "${cmx_value}" = B; then
    setenv cmx_slot ${cmx_value}
    setenv cmx_trial 0
    setenv cmx_name try.env
    run cmx_read
    if test "${cmx_value}" = A || test "${cmx_value}" = B; then
        setenv cmx_wanted ${cmx_value}
        if fatwrite ${devtype} ${cmx_card} 0x09003000 try.env 4; then
            run cmx_read
            if test "${cmx_value}" = clear; then
                setenv cmx_slot ${cmx_wanted}
                setenv cmx_trial 1
            fi
        fi
    fi

    # This U-Boot predates "part number". Resolve the ROOT_A/ROOT_B GPT
    # identifiers from the image builder against this medium's partition list.
    if test "${cmx_slot}" = A; then
        setenv cmx_target @ROOT_A@
    else
        setenv cmx_target @ROOT_B@
    fi
    setenv cmx_rootpart
    setenv cmx_parts
    if part list ${devtype} ${devnum} cmx_parts; then
        for cmx_p in ${cmx_parts}; do
            if part uuid ${devtype} ${devnum}:${cmx_p} cmx_uuid && test "${cmx_uuid}" = "${cmx_target}"; then
                setenv cmx_rootpart ${cmx_p}
            fi
        done
    fi
    if test -n "${cmx_rootpart}"; then
        setenv distro_bootpart ${cmx_rootpart}
        setenv prefix /boot/
        # A host repair may install a previous ROCK release, which reads
        # the spike_* spellings. Both pairs describe this same handoff.
        setenv extraboardargs "couchmix.trial=${cmx_trial} couchmix.slot=${cmx_slot} couchmix.spike_trial=${cmx_trial} couchmix.spike_slot=${cmx_slot}"
        if load ${devtype} ${devnum}:${distro_bootpart} 0x09100000 /boot/boot.scr; then
            source 0x09100000
        fi
    fi
fi
# A failed script must not let distro boot scan other partitions or media.
# A valid trial was cleared before any component of the trial slot was read.
echo Couchmix boot failed, restarting
reset
