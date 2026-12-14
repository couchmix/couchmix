"""Read the store shim's small, untrusted trace record without a symbolizer."""

import os
import re
import stat


# These are public library families, not arbitrary names supplied by a game.
# A legitimate but unknown library still leaves the game offsets and signal.
LIBRARY = re.compile(
    r"(?:lib(?:vulkan(?:_panfrost|_radeon|_broadcom|_freedreno|_intel|_lvp|_virtio)?"
    r"|EGL(?:_mesa)?|GLESv(?:1(?:_CM)?|2)|GL(?:X(?:_mesa)?|dispatch)?|drm(?:_amdgpu)?|gbm|mali"
    r"|dril_dri|VkLayer_couchmix_vram|LLVM(?:-?[0-9]{1,2})?"
    r"|gallium(?:-[0-9]{1,3}(?:\.[0-9]{1,3}){0,2}"
    r"(?:-devel|-rc[0-9]{1,2}|-[0-9]{1,3}(?:\+deb[0-9]{1,2}u[0-9]{1,3}|~bpo[0-9]{1,2}\+[0-9]{1,3})?)?)?"
    r"|wayland-(?:client|egl|cursor)|decor-0|SDL[23](?:-2\.0)?|pipewire-0\.3"
    r"|pulse(?:-simple)?|asound|openal|spa-(?:alsa|audioconvert|audiomixer|bluez5|support)"
    r"|c|m|pthread|dl|stdc\+\+|gcc_s|unity|godot)|UnityPlayer|ld-linux-(?:aarch64|x86-64)"
    r"|(?:panfrost|v3d|radeonsi|iris|zink|swrast|msm)_dri)\.so(?:\.[0-9]{1,5}){0,3}"
)
OFFSET = re.compile(r"0x[0-9a-f]{16}")
MARKER = re.compile(
    rb"^couchmix-backtrace:((?: [0-9a-f]{16}){0,25})\n"
    rb"(?:couchmix-fault-lib: ([A-Za-z0-9_.+~-]{1,96}) (0x[0-9a-f]{16})\n)?", re.M
)


def checked_trace(data):
    """Apply the same bounds at log ingestion and at the upload boundary."""
    result = {}
    offsets = data.get("crash_offsets")
    if (isinstance(offsets, list) and 1 <= len(offsets) <= 25
            and all(isinstance(v, str) and OFFSET.fullmatch(v) for v in offsets)):
        result["crash_offsets"] = offsets
    lib, offset = data.get("fault_lib"), data.get("fault_offset")
    if (isinstance(lib, str) and len(lib) <= 96 and LIBRARY.fullmatch(lib)
            and isinstance(offset, str) and OFFSET.fullmatch(offset)):
        result.update(fault_lib=lib, fault_offset=offset)
    return result


def store_trace(log_path):
    try:
        fd = os.open(log_path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as log:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode):
                return {}
            log.seek(max(0, meta.st_size - 8192))
            matches = MARKER.findall(log.read(8192))
    except OSError:
        return {}
    if not matches:
        return {}
    offsets, lib, offset = matches[-1]
    return checked_trace({"crash_offsets": ["0x" + pc for pc in offsets.decode("ascii").split()],
                          "fault_lib": lib.decode("ascii"), "fault_offset": offset.decode("ascii")})
