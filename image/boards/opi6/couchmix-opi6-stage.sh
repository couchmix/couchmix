#!/bin/sh
# Staged display, Mali-G720 GPU, and M.2 E-key wireless bring-up for Orange Pi 6 (CIX Sky1).
# Probes linlon_dp -> trilin_dpsub -> panthor in order, falls back to software Qt if
# Panthor is unavailable, and binds the deferred sky1-radio-pending PCIe host once the
# shared regulator settles. No-ops cleanly outside Sky1 hardware (containers, QEMU).
set -u

SYSFS_ROOT=${SYSFS_ROOT:-/sys}
PROC_ROOT=${PROC_ROOT:-/proc}
RUN_ROOT=${RUN_ROOT:-/run}
MODPROBE=${MODPROBE:-/sbin/modprobe}
SLEEP=${SLEEP:-sleep}

have_sky1_display=no
for dev in "$SYSFS_ROOT"/bus/platform/devices/CIXH5010:* "$SYSFS_ROOT"/bus/platform/devices/CIXH5000:*; do
    if [ -e "$dev" ]; then
        have_sky1_display=yes
        break
    fi
done

if [ "$have_sky1_display" = yes ]; then
    "$MODPROBE" linlon_dp || echo "couchmix-opi6-stage: linlon_dp failed" >&2
    "$SLEEP" 1
    "$MODPROBE" trilin_dpsub || echo "couchmix-opi6-stage: trilin_dpsub failed" >&2
    "$SLEEP" 1
    "$MODPROBE" panthor || echo "couchmix-opi6-stage: panthor failed" >&2

    have_gpu=no
    for _ in 1 2 3 4 5; do
        for rnode in "$SYSFS_ROOT"/class/drm/renderD*; do
            [ -L "$rnode/device/driver" ] || continue
            drv=$(readlink "$rnode/device/driver") || continue
            if [ "${drv##*/}" = panthor ]; then
                have_gpu=yes
                break
            fi
        done
        [ "$have_gpu" = yes ] && break
        "$SLEEP" 1
    done

    if [ "$have_gpu" != yes ]; then
        mkdir -p "$RUN_ROOT/systemd/user/couchmix-launcher.service.d"
        cat >"$RUN_ROOT/systemd/user/couchmix-launcher.service.d/cmx-raster.conf" <<'EOF'
[Service]
Environment=QT_QUICK_BACKEND=software
Environment=LIBGL_ALWAYS_SOFTWARE=1
EOF
    fi
fi

# Bind the deferred M.2 E-key wireless PCIe host (controller 4 / pcie_wifibt_power).
radio_port=
for node in "$SYSFS_ROOT"/bus/platform/devices/sky1-pcie.*; do
    [ -r "$node/driver_override" ] || continue
    [ "$(cat "$node/driver_override")" = sky1-radio-pending ] || continue
    if [ -n "$radio_port" ]; then
        echo "couchmix-opi6-stage: ambiguous E-key slot, skipped" >&2
        radio_port=
        break
    fi
    radio_port=$node
done

if [ -n "$radio_port" ] && [ ! -L "$radio_port/driver" ]; then
    while :; do
        up=$(awk '{print int($1)}' "$PROC_ROOT/uptime" 2>/dev/null || echo 11)
        [ "$up" -ge 11 ] && break
        "$SLEEP" 1
    done
    "$MODPROBE" btusb || true
    "$MODPROBE" iwlwifi || true
    if printf '%s\n' sky1-pcie-cix >"$radio_port/driver_override"; then
        printf '%s\n' "${radio_port##*/}" >"$SYSFS_ROOT/bus/platform/drivers_probe" || \
            echo "couchmix-opi6-stage: wireless slot probe failed" >&2
    fi
fi

exit 0
