"""Extensible thumbstick RGB LED control for couchmix-system.

Boards declare a stick-lights backend in their device profile (under
``leds.stick_lights``), or use ``backend: "auto"`` for runtime-probed
handhelds (e.g. x86 PC handhelds with USB HID or vendor WMI drivers).

Adding support for another handheld:
  - Linux multicolor sysfs LEDs (``/sys/class/leds/<name>`` with
    ``multi_index`` / ``multi_intensity`` / ``brightness``): declare
    ``backend: "sysfs-multicolor"`` and its LED device names in the board's
    profile JSON; channel order (RGB, BGR, etc.) and ``max_brightness`` are
    discovered dynamically from sysfs.
  - Discrete R/G/B sysfs LEDs or vendor HID / WMI protocols: subclass
    ``StickLightsBackend``, register a factory in ``BACKENDS`` (and, if
    runtime-probed on generic x86_64 images, append a prober to
    ``AUTO_PROBERS``).

Degrades to a no-op when a board has no stick-lights config or no matching
hardware is present.
"""

import os
import re

BRIGHTNESS_STEP = 5
BRIGHTNESS_MIN_PCT = 5
BRIGHTNESS_MAX_PCT = 100
DEFAULT_ENABLED = False
DEFAULT_COLOR = "#ff6b2c"  # Couchmix signal orange
DEFAULT_BRIGHTNESS = 50
DEFAULT_MODE = "solid"

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def _read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def _read_int(path):
    raw = _read_text(path)
    if raw is None:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _safe_led_name(name):
    return isinstance(name, str) and bool(name) and "/" not in name and name not in (".", "..") and ".." not in name


def normalize_color(value):
    """Return lowercase '#rrggbb' for a valid hex color, else None."""
    if isinstance(value, str) and _COLOR_RE.fullmatch(value):
        return value.lower()
    return None


def parse_rgb(color):
    """Decode '#rrggbb' into an (r, g, b) tuple of 0..255 ints."""
    h = color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def snap_brightness(value):
    """Clamp and round a brightness percentage to 5..100 in 5% steps."""
    return max(BRIGHTNESS_MIN_PCT, min(BRIGHTNESS_MAX_PCT,
                                       int(round(value / BRIGHTNESS_STEP)) * BRIGHTNESS_STEP))


class StickLightsBackend:
    """Hardware backend interface for stick RGB lighting."""

    name = ""
    modes = (DEFAULT_MODE,)

    def probe(self):
        """Return True if matching hardware is present and usable."""
        raise NotImplementedError

    def writable(self):
        """Return True if the current process has permission to update the hardware."""
        raise NotImplementedError

    def apply(self, enabled, rgb, brightness, mode=DEFAULT_MODE):
        """Apply state to hardware. Returns (ok, error_detail)."""
        raise NotImplementedError


class SysfsMulticolorBackend(StickLightsBackend):
    """Linux LED multicolor class backend (/sys/class/leds/<name>).

    Reads each LED's ``multi_index`` (e.g. ``blue green red`` on AYN Odin 2
    Portal, ``red green blue`` on others) and ``max_brightness`` dynamically so
    any board using ``leds-group-multicolor`` or native multicolor LED drivers
    works without code changes.
    """

    name = "sysfs-multicolor"
    modes = ("solid",)

    def __init__(self, devices, *, sys_leds="/sys/class/leds"):
        self.device_names = tuple(d for d in (devices or ()) if _safe_led_name(d))
        self.sys_leds = sys_leds
        self._leds = []

    def _discover(self):
        found = []
        for name in self.device_names:
            d = os.path.join(self.sys_leds, name)
            bpath = os.path.join(d, "brightness")
            mpath = os.path.join(d, "max_brightness")
            ipath = os.path.join(d, "multi_index")
            vpath = os.path.join(d, "multi_intensity")
            if not all(os.path.isfile(p) for p in (bpath, mpath, ipath, vpath)):
                continue
            raw_index = _read_text(ipath)
            max_b = _read_int(mpath)
            if not raw_index or not max_b or max_b <= 0:
                continue
            channels = tuple(ch.lower() for ch in raw_index.split())
            if not any(ch in ("red", "green", "blue") for ch in channels):
                continue
            found.append({
                "name": name,
                "brightness": bpath,
                "multi_intensity": vpath,
                "max_brightness": max_b,
                "channels": channels,
            })
        return found

    def probe(self):
        self._leds = self._discover()
        return bool(self._leds)

    def writable(self):
        if not self._leds:
            return False
        return all(
            os.access(led["brightness"], os.W_OK) and os.access(led["multi_intensity"], os.W_OK)
            for led in self._leds
        )

    def apply(self, enabled, rgb, brightness, mode=DEFAULT_MODE):
        if mode not in self.modes:
            return False, f"unsupported mode: {mode}"
        if not self._leds and not self.probe():
            return False, "no stick light LEDs found"
        r, g, b = rgb
        channel_values = {"red": r, "green": g, "blue": b}
        try:
            for led in self._leds:
                if not enabled or brightness <= 0:
                    with open(led["brightness"], "w", encoding="ascii") as f:
                        f.write("0\n")
                else:
                    intensities = " ".join(str(channel_values.get(ch, 0)) for ch in led["channels"])
                    raw = max(1, min(led["max_brightness"], int(round(led["max_brightness"] * brightness / 100))))
                    # Kernel multicolor LED contract: write multi_intensity first,
                    # then brightness to commit both to hardware.
                    with open(led["multi_intensity"], "w", encoding="ascii") as f:
                        f.write(f"{intensities}\n")
                    with open(led["brightness"], "w", encoding="ascii") as f:
                        f.write(f"{raw}\n")
        except OSError as e:
            return False, str(e)
        return True, None


def _build_sysfs_multicolor(config, *, sys_leds):
    devices = config.get("devices")
    if not isinstance(devices, list) or not devices:
        return None
    return SysfsMulticolorBackend(devices, sys_leds=sys_leds)


class SysfsDiscreteRgbBackend(StickLightsBackend):
    """Discrete monochrome R/G/B sysfs LED backend (/sys/class/leds/<name>).

    Drives boards like the AYN Odin 3 (HTR3212) that expose separate monochrome
    red, green, and blue LED devices instead of Linux multicolor LED groups.
    """

    name = "sysfs-discrete-rgb"
    modes = ("solid",)

    def __init__(self, channels, *, sys_leds="/sys/class/leds"):
        self.channels = {
            ch: tuple(d for d in (channels.get(ch) or ()) if _safe_led_name(d))
            for ch in ("red", "green", "blue")
        }
        self.sys_leds = sys_leds
        self._leds = []

    def _discover(self):
        found = []
        for ch in ("red", "green", "blue"):
            for name in self.channels[ch]:
                d = os.path.join(self.sys_leds, name)
                bpath = os.path.join(d, "brightness")
                mpath = os.path.join(d, "max_brightness")
                if not all(os.path.isfile(p) for p in (bpath, mpath)):
                    continue
                max_b = _read_int(mpath)
                if not max_b or max_b <= 0:
                    continue
                found.append({
                    "name": name,
                    "channel": ch,
                    "brightness": bpath,
                    "max_brightness": max_b,
                })
        return found

    def probe(self):
        self._leds = self._discover()
        return bool(self._leds)

    def writable(self):
        if not self._leds:
            return False
        return all(os.access(led["brightness"], os.W_OK) for led in self._leds)

    def apply(self, enabled, rgb, brightness, mode=DEFAULT_MODE):
        if mode not in self.modes:
            return False, f"unsupported mode: {mode}"
        if not self._leds and not self.probe():
            return False, "no stick light LEDs found"
        r, g, b = rgb
        channel_values = {"red": r, "green": g, "blue": b}
        try:
            for led in self._leds:
                if not enabled or brightness <= 0:
                    raw = 0
                else:
                    ch_val = channel_values[led["channel"]]
                    if ch_val <= 0:
                        raw = 0
                    else:
                        raw = int(round(ch_val * led["max_brightness"] * brightness / (255 * 100)))
                        raw = max(1, min(led["max_brightness"], raw))
                with open(led["brightness"], "w", encoding="ascii") as f:
                    f.write(f"{raw}\n")
        except OSError as e:
            return False, str(e)
        return True, None


def _build_sysfs_discrete_rgb(config, *, sys_leds):
    channels = config.get("channels")
    if not isinstance(channels, dict) or not channels:
        return None
    if not any(isinstance(channels.get(ch), list) and channels[ch] for ch in ("red", "green", "blue")):
        return None
    return SysfsDiscreteRgbBackend(channels, sys_leds=sys_leds)


# Runtime auto-probers for generic images (e.g. x86_64 PC handhelds). Each
# callable accepts (*, sys_leds) and returns a probed StickLightsBackend or None.
AUTO_PROBERS = []


def _probe_auto(config, *, sys_leds):
    for prober in AUTO_PROBERS:
        backend = prober(sys_leds=sys_leds)
        if backend is not None and backend.probe():
            return backend
    return None


BACKENDS = {
    "sysfs-multicolor": _build_sysfs_multicolor,
    "sysfs-discrete-rgb": _build_sysfs_discrete_rgb,
    "auto": _probe_auto,
}


def create_backend(config, *, sys_leds="/sys/class/leds"):
    """Instantiate and probe the configured stick-lights backend, or return None."""
    if not isinstance(config, dict):
        return None
    factory = BACKENDS.get(config.get("backend"))
    if factory is None:
        return None
    backend = factory(config, sys_leds=sys_leds)
    if backend is None or not backend.probe():
        return None
    return backend


class StickLights:
    """High-level stick RGB controller with settings persistence and screen-sleep blanking."""

    def __init__(self, settings, log, *, config=None, sys_leds="/sys/class/leds", backend=None):
        self.settings = settings
        self.log = log
        self.config = config
        self.sys_leds = sys_leds
        self._explicit_backend = backend
        self.backend = backend
        self.available = False
        self.writable = False
        self.enabled = DEFAULT_ENABLED
        self.color = DEFAULT_COLOR
        self.brightness = DEFAULT_BRIGHTNESS
        self.mode = DEFAULT_MODE
        self.suspended = False

    def _load_saved(self):
        saved = self.settings.data.get("stick_lights")
        if not isinstance(saved, dict):
            saved = {}
        self.enabled = saved["enabled"] if isinstance(saved.get("enabled"), bool) else DEFAULT_ENABLED
        self.color = normalize_color(saved.get("color")) or DEFAULT_COLOR
        br = saved.get("brightness")
        if isinstance(br, (int, float)) and not isinstance(br, bool) and BRIGHTNESS_MIN_PCT <= br <= BRIGHTNESS_MAX_PCT:
            self.brightness = snap_brightness(br)
        else:
            self.brightness = DEFAULT_BRIGHTNESS
        mode = saved.get("mode")
        modes = self.backend.modes if self.backend else (DEFAULT_MODE,)
        self.mode = mode if isinstance(mode, str) and mode in modes else modes[0]

    def _apply_current(self):
        active = self.enabled and not self.suspended
        return self.backend.apply(active, parse_rgb(self.color), self.brightness, self.mode)

    def refresh(self, *, apply_saved=False):
        if self._explicit_backend is not None:
            backend = self._explicit_backend if self._explicit_backend.probe() else None
        else:
            backend = create_backend(self.config, sys_leds=self.sys_leds)
        if backend is None:
            self.backend = None
            self.available = False
            self.writable = False
            return False
        self.backend = backend
        self.available = True
        self._load_saved()
        self.writable = backend.writable()
        if apply_saved and self.writable:
            ok, err = self._apply_current()
            if not ok:
                self.writable = backend.writable()
                self.log("stick_lights_error", phase="restore", error=err)
        return True

    def configure(self, *, enabled=None, color=None, brightness=None, step=None, mode=None, persist=True):
        if not self.available or not self.backend:
            return False, "No adjustable stick lights are available."
        if enabled is None and color is None and brightness is None and step is None and mode is None:
            return False, "stick_lights requires at least one setting to change."

        nxt_enabled = self.enabled
        nxt_color = self.color
        nxt_brightness = self.brightness
        nxt_mode = self.mode

        if enabled is not None:
            if not isinstance(enabled, bool):
                return False, "enabled must be true or false."
            nxt_enabled = enabled
        if color is not None:
            norm = normalize_color(color)
            if norm is None:
                return False, "color must be a #rrggbb hex string."
            nxt_color = norm
        if step is not None:
            if not isinstance(step, int) or isinstance(step, bool):
                return False, "step must be an integer."
            nxt_brightness = snap_brightness(self.brightness + step * BRIGHTNESS_STEP)
        elif brightness is not None:
            if not isinstance(brightness, int) or isinstance(brightness, bool):
                return False, "brightness must be an integer."
            nxt_brightness = snap_brightness(brightness)
        if mode is not None:
            if not isinstance(mode, str) or mode not in self.backend.modes:
                return False, "Unsupported stick light effect."
            nxt_mode = mode

        active = nxt_enabled and not self.suspended
        ok, err = self.backend.apply(active, parse_rgb(nxt_color), nxt_brightness, nxt_mode)
        if not ok:
            self.writable = self.backend.writable()
            self.log("stick_lights_error", enabled=nxt_enabled, color=nxt_color,
                     brightness=nxt_brightness, mode=nxt_mode, error=err)
            return False, "Could not adjust stick lights."

        self.writable = True
        self.enabled = nxt_enabled
        self.color = nxt_color
        self.brightness = nxt_brightness
        self.mode = nxt_mode
        if persist:
            self.settings.data["stick_lights"] = {
                "enabled": self.enabled,
                "mode": self.mode,
                "color": self.color,
                "brightness": self.brightness,
            }
            self.settings.save()
        self.log("stick_lights", enabled=self.enabled, color=self.color,
                 brightness=self.brightness, mode=self.mode)
        return True, None

    def suspend(self):
        """Temporarily turn off LEDs while the display sleeps without changing saved settings."""
        self.suspended = True
        if self.available and self.backend and self.writable and self.enabled:
            ok, err = self.backend.apply(False, parse_rgb(self.color), 0, self.mode)
            if not ok:
                self.log("stick_lights_error", phase="suspend", error=err)

    def resume(self):
        """Restore LEDs when the display wakes."""
        was = self.suspended
        self.suspended = False
        if was and self.available and self.backend and self.writable and self.enabled:
            ok, err = self._apply_current()
            if not ok:
                self.log("stick_lights_error", phase="resume", error=err)

    def wire(self):
        if not self.available or not self.backend:
            return None
        return {
            "enabled": self.enabled,
            "mode": self.mode,
            "modes": list(self.backend.modes),
            "color": self.color,
            "brightness": self.brightness,
            "writable": self.writable,
            "backend": self.backend.name,
        }
