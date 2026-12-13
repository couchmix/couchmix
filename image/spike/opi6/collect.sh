#!/bin/bash
# Run as the console user on the Orange Pi 6, locally or through ssh ... bash -s.
# Keep going after a failed probe so a partial boot still gives a useful report.
set -u
export LC_ALL=C
if ! grep -qx BOARD=opi6 /etc/couchmix-release 2>/dev/null; then
    echo "Run this on a Couchmix Orange Pi 6 image." >&2
    exit 1
fi
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
if [[ -z ${WAYLAND_DISPLAY:-} ]]; then
    display=$(systemctl --user show-environment | sed -n 's/^WAYLAND_DISPLAY=//p')
    if [[ -n $display ]]; then export WAYLAND_DISPLAY="$display"; fi
fi

probe() {
    printf '\n== %s\n' "$*"
    timeout 30s "$@" 2>&1 || printf 'Probe exited with status %d\n' "$?"
}

probe cat /etc/couchmix-release
probe uname -r
probe getconf PAGE_SIZE
probe grep -H . /sys/class/dmi/id/{board_name,product_name,bios_version}
probe ls -d /sys/firmware/efi /sys/firmware/acpi/tables/DSDT
probe lsblk -o NAME,TRAN,SIZE,LOG-SEC,PARTLABEL,MOUNTPOINT
# Compare two reports from the same boot. A SCSI count includes commands
# sent during device discovery, so capture the request totals as well.
for counter in /sys/block/sd*/device/io{err,tmo,request,done}_cnt \
    /sys/fs/ext4/*/errors_count /sys/class/net/wl*/statistics/{rx,tx}_{errors,dropped}; do
    if [[ -r $counter ]]; then printf '%s %s\n' "$counter" "$(<"$counter")"; fi
done
probe systemctl --failed --no-pager
probe systemctl --user --failed --no-pager
# Include unbound devices. A combo card needs both PCIe Wi-Fi and USB
# Bluetooth, which can be missing independently. Avoid serials and addresses.
printf '\n== PCIe controllers and radio buses\n'
for dev in /sys/bus/platform/devices/sky1-pcie* /sys/bus/{pci,usb}/devices/*; do
    [[ -d $dev ]] || continue
    driver=unbound
    if [[ -L $dev/driver ]]; then
        driver=$(readlink "$dev/driver")
        driver=${driver##*/}
    fi
    if [[ -r $dev/idVendor && -r $dev/idProduct ]]; then
        printf '%s %s:%s\n' "$dev" "$(<"$dev/idVendor")" "$(<"$dev/idProduct")"
    elif [[ -r $dev/modalias ]]; then
        printf '%s %s %s\n' "$dev" "$driver" "$(<"$dev/modalias")"
    fi
done
probe grep -H . /sys/class/regulator/*/{name,state,num_users}
probe grep -H . /sys/class/thermal/thermal_zone*/{type,temp}
printf '\n== Display and render drivers\n'
for dev in /sys/class/drm/{card[0-9]*,renderD*}; do
    [[ -r $dev/dev && -L $dev/device/driver ]] || continue
    printf '%s %s\n' "$dev" "$(readlink "$dev/device/driver")"
done
if ! compgen -G '/dev/dri/renderD*' >/dev/null; then echo "No DRM render node"; fi
probe grep -H . /sys/class/drm/card*-*/status
probe wlr-randr
probe cat /proc/asound/cards /proc/asound/pcm
probe aplay -l
probe alsaucm listcards
probe wpctl status
printf '\n== Default audio buffer settings\n'
timeout 5s wpctl inspect @DEFAULT_AUDIO_SINK@ 2>/dev/null |
    grep -E 'api\.alsa\.(path|period-size|headroom) =' || echo "No ALSA sink settings available"
probe couchmix-hw-check --json
