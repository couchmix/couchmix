#!/usr/bin/env python3
"""Give labwc a transparent pointer even when no desktop theme is installed."""

from pathlib import Path
import struct
import sys


def install(icons):
    # XCURSOR_SIZE=1 alone still gives wlroots a visible built-in arrow.
    # Include the XDG "grab" icon or labwc falls back to X11 cursor names.
    cursors = icons / "couchmix-blank" / "cursors"
    cursors.mkdir(parents=True, exist_ok=True)
    blank = cursors / "blank"
    # Xcursor 1.0: 16B header + 12B TOC + 36B 1x1 image header + 4B transparent ARGB.
    blank.write_bytes(
        struct.pack("<4sIII", b"Xcur", 16, 0x00010000, 1)
        + struct.pack("<III", 0xfffd0002, 1, 28)
        + struct.pack("<9II", 36, 0xfffd0002, 1, 1, 1, 1, 0, 0, 0, 0x00000000)
    )
    blank.chmod(0o644)
    # labwc selects this theme explicitly. Leave the system's default theme
    # alone (its index.theme can be a symlink managed by Debian alternatives).
    for name in ("default", "left_ptr", "arrow", "pointer", "hand2",
                 "wait", "watch", "progress", "left_ptr_watch",
                 "grab", "grabbing", "text", "move", "crosshair",
                 "e-resize", "n-resize", "ne-resize", "nw-resize",
                 "s-resize", "se-resize", "sw-resize", "w-resize"):
        link = cursors / name
        if link.exists() or link.is_symlink():
            link.unlink()
        link.symlink_to("blank")


if __name__ == "__main__":
    install(Path(sys.argv[1]))
