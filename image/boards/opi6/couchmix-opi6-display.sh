# Hardware GPU (Panthor + Linlon-DP) display selection for Orange Pi 6.
# Sourced before /etc/profile.d/couchmix-session.sh on /dev/tty1.
if [ "$(id -un)" = couchmix ] && [ -z "${WAYLAND_DISPLAY:-}" ] && [ "$(tty 2>/dev/null)" = /dev/tty1 ]; then
    # Linlon exposes a separate DRM device per display engine. Pick the single
    # one driving the connected TV so wlroots 0.18 avoids opening unconnected
    # engines or spawning secondary multi-GPU renderers.
    for cmx_status in /sys/class/drm/card[0-9]*-*/status; do
        [ -r "$cmx_status" ] || continue
        case "$cmx_status" in *-Writeback-*) continue ;; esac
        read -r cmx_connection < "$cmx_status" || continue
        [ "$cmx_connection" = connected ] || continue
        cmx_output=${cmx_status%/status}
        cmx_output=${cmx_output##*/}
        cmx_card=/dev/dri/${cmx_output%%-*}
        [ -c "$cmx_card" ] || continue
        export WLR_DRM_DEVICES="$cmx_card"
        break
    done
    # Select the Panthor render node for hardware Mali-G720 GLES2 compositing,
    # falling back to software rendering when no Panthor render node is present.
    for cmx_rnode in /sys/class/drm/renderD*; do
        [ -L "$cmx_rnode/device/driver" ] || continue
        cmx_drv=$(readlink "$cmx_rnode/device/driver") || continue
        [ "${cmx_drv##*/}" = panthor ] || continue
        cmx_render=/dev/dri/${cmx_rnode##*/}
        [ -c "$cmx_render" ] || continue
        export WLR_RENDER_DRM_DEVICE="$cmx_render"
        break
    done
    if [ -z "${WLR_RENDER_DRM_DEVICE:-}" ]; then
        export WLR_RENDERER=pixman LIBGL_ALWAYS_SOFTWARE=1
    fi
fi
