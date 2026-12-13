"""The display mode: what the TV offers (wlr-randr), which mode to use, and
setting it.

A console can't assume one TV: the dev Pi's prefers 4K at 30 Hz, where
nothing reaches 60 fps. So every enabled output, at start and whenever an
output changes, gets:

  1. the player's choice for this display, if it still lists that mode
     (kept per display by its EDID name: make, model and serial);
  2. else 1920x1080 at 60 Hz, or 59.94 (or the highest refresh rate at
     1920x1080 on a high-refresh internal handheld panel such as 120 Hz);
  3. else the largest mode at or below 1080p at 50 Hz or more. If any of
     those has the shape of the TV's preferred mode, only those count: the
     launcher is laid out for 16:9, and a 5:4 PC mode would be stretched
     across the screen;
  4. else the TV's preferred mode.

A mode the kernel command line made up for a TV that doesn't list it isn't
the TV's, and is left out of its list (edid.py).

Each output's scale goes with its mode: the whole number of 1920x1080s the
mode holds each way, at least 1 (scale_for). A 4K TV is at scale 2, so its
logical size, the size labwc gives a fullscreen window, is 1920x1080. A
game draws that and labwc scales it up to the TV, where at scale 1 a game
drew 3840x2160: four times the fill and the memory. (Told the scale, some
would still draw at the TV's own pixels: the Wayland proxy reports scale 1 to them.) The
launcher draws at the TV's own pixels either way: Qt honours the scale.
1080p, 1440p and 720p are at scale 1. A whole number, since
wl_output tells a client a fraction as the next one up, and an integer
scale stays sharp. A scale changed alone is no modeset: the TV doesn't
resync.

Modes keep wlroots' integer refresh in mHz (59940). wlr-randr prints it
through a float (59.939999) and matches --mode on the exact mHz, after
rounding what it's given: three decimals round-trip.
"""

import glob
import hashlib
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field

from .scanout import Scanout

AUTO = "auto"
TRIAL_S = 15  # a chosen mode goes back by itself unless kept within this
RETRY_S = 300  # a mode that wouldn't apply is asked for again after this, not on every poll
SCANOUT_SETTLE_S = 0.1  # let a transient post-modeset frame settle before recovery
SHAPE_SLACK = 0.02  # aspect ratios this close count as the same shape
# Common names for sizes, for the Settings screen.
NAMES = {(3840, 2160): "4K", (2560, 1440): "1440p", (1920, 1080): "1080p", (1280, 720): "720p",
         (720, 576): "576p", (720, 480): "480p"}
ROTATED_TRANSFORMS = frozenset({"90", "270", "flipped-90", "flipped-270"})
INTERNAL_CONNECTORS = ("DSI-", "eDP-", "LVDS-")


def is_rotated(transform):
    return transform in ROTATED_TRANSFORMS


def is_internal_output(name):
    return bool(name) and name.startswith(INTERNAL_CONNECTORS)


def logical_size(mode, transform="normal"):
    """Logical (width, height) after output rotation."""
    if mode is None:
        return 0, 0
    return (mode.height, mode.width) if is_rotated(transform) else (mode.width, mode.height)


@dataclass(frozen=True)
class Mode:
    width: int
    height: int
    mhz: int = 0  # 0: not known (a custom mode)

    @property
    def key(self):
        """How the mode goes over the socket and into settings.json."""
        return f"{self.width}x{self.height}@{self.mhz}"

    @classmethod
    def from_key(cls, key):
        m = re.fullmatch(r"(\d{1,5})x(\d{1,5})@(\d{1,7})", key) if isinstance(key, str) else None
        return cls(int(m[1]), int(m[2]), int(m[3])) if m else None

    def arg(self):
        """wlr-randr's --mode argument."""
        size = f"{self.width}x{self.height}"
        return f"{size}@{self.mhz / 1000:.3f}Hz" if self.mhz else size

    def label(self, transform="normal"):
        width, height = logical_size(self, transform)
        size = f"{width}x{height}"
        name = NAMES.get((width, height))
        text = f"{name} ({size})" if name else size
        if self.mhz:
            text += ", " + f"{self.mhz / 1000:.2f}".rstrip("0").rstrip(".") + " Hz"
        return text

    def wire(self, transform="normal"):
        width, height = logical_size(self, transform)
        return {"id": self.key, "width": width, "height": height, "hz": round(self.mhz / 1000, 3),
                "label": self.label(transform)}


def scale_for(mode, transform="normal"):
    """The scale an output in mode is put at (above): 2 for 4K."""
    if mode is None:
        return 1
    width, height = logical_size(mode, transform)
    return max(1, min(width // 1920, height // 1080))


def scale_arg(scale):
    """wlr-randr's --scale argument: 2, or 1.5."""
    return f"{scale:g}"


@dataclass
class Output:
    name: str  # the connector, e.g. HDMI-A-1
    make: str = None
    model: str = None
    serial: str = None
    enabled: bool = True
    modes: list = field(default_factory=list)  # in wlr-randr's order, without repeats
    preferred: Mode = None
    current: Mode = None
    scale: float = 1.0
    transform: str = "normal"

    @property
    def display(self):
        """The EDID name: which TV this is, whichever port it's on."""
        return " ".join(p for p in (self.make, self.model, self.serial) if p) or self.name

    def add(self, mode, preferred=False, current=False):
        if mode not in self.modes:
            self.modes.append(mode)
        if preferred:
            self.preferred = mode
        if current:
            self.current = mode

    def fingerprint(self):
        """Everything but the current mode: when this changes, it's another
        TV, cable or port, and the mode is picked again."""
        return (self.name, self.display, self.enabled, tuple(self.modes), self.preferred, self.transform)


def text_or_none(v):
    return None if v in (None, "") else str(v)


def parse_json(text):
    """wlr-randr --json."""
    out = []
    for h in json.loads(text):
        o = Output(str(h["name"]), text_or_none(h.get("make")), text_or_none(h.get("model")),
                   text_or_none(h.get("serial")), bool(h.get("enabled")))
        o.scale = float(h.get("scale") or 1.0)
        o.transform = str(h.get("transform") or "normal")
        for m in h.get("modes") or []:
            mode = Mode(int(m["width"]), int(m["height"]), round(float(m.get("refresh") or 0) * 1000))
            o.add(mode, bool(m.get("preferred")), bool(m.get("current")))
        out.append(o)
    return out


def same_shape(a, b):
    return abs(a.width * b.height - b.width * a.height) <= SHAPE_SLACK * b.width * a.height


def pick(output, override=None, transform=None, *, prefer_high_refresh=False):
    """(mode, why) for an output, by the rules above; (None, None) when no
    rule applies (a headless output with one custom mode, say). why is
    "yours", "1080p", "1080p60", "largest" or "preferred"."""
    modes = output.modes
    rot = output.transform if transform is None else transform
    if override is not None and override in modes:
        return override, "yours"
    if prefer_high_refresh:
        high = [m for m in modes if logical_size(m, rot) == (1920, 1080) and m.mhz >= 59500]
        if high:
            best = max(high, key=lambda m: (m.mhz, m == output.preferred))
            rule = "1080p60" if abs(best.mhz - 60000) <= 500 else "1080p"
            return best, rule
    hd = [m for m in modes if logical_size(m, rot) == (1920, 1080) and abs(m.mhz - 60000) <= 500]
    if hd:
        return min(hd, key=lambda m: abs(m.mhz - 60000)), "1080p60"
    fit = [m for m in modes
           if logical_size(m, rot)[0] <= 1920 and logical_size(m, rot)[1] <= 1080 and m.mhz >= 49500]
    pref = output.preferred
    if pref:
        fit = [m for m in fit if same_shape(m, pref)] or fit
    if fit:
        if prefer_high_refresh:
            return max(fit, key=lambda m: (m.width * m.height, m.mhz, m == pref)), "largest"
        return max(fit, key=lambda m: (m.width * m.height, -abs(m.mhz - 60000))), "largest"
    if pref:
        return pref, "preferred"
    return None, None


class Randr:
    """wlr-randr, run as a subprocess. run has subprocess.run's signature,
    so tests can hand it recorded output."""

    def __init__(self, cmd="wlr-randr", run=subprocess.run, timeout=5.0):
        self.cmd, self.run, self.timeout = cmd, run, timeout
        self.error = None

    def call(self, args):
        """(stdout, None) or (None, why)."""
        try:
            r = self.run([self.cmd, *args], capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError:
            return None, "wlr-randr isn't installed"
        except subprocess.TimeoutExpired:
            return None, "wlr-randr didn't answer"
        except OSError as e:
            return None, str(e)
        if r.returncode != 0:
            return None, (r.stderr or "").strip()[:300] or f"wlr-randr exited with {r.returncode}"
        return r.stdout, None

    def outputs(self):
        """Every output, or None (and self.error says why)."""
        out, err = self.call(["--json"])
        if out is None:
            self.error = err
            return None
        try:
            return parse_json(out)
        except (ValueError, KeyError, TypeError):
            self.error = "wlr-randr's output couldn't be read"
            return None

    def set_mode(self, output, mode, scale=None, transform=None):
        """(True, None), or (False, why). With a scale or transform, apply in one commit."""
        args = ["--output", output, "--mode", mode.arg()]
        if scale is not None:
            args += ["--scale", scale_arg(scale)]
        if transform is not None:
            args += ["--transform", transform]
        out, err = self.call(args)
        return out is not None, err

    def set_scale(self, output, scale):
        """(True, None), or (False, why). No modeset."""
        out, err = self.call(["--output", output, "--scale", scale_arg(scale)])
        return out is not None, err

    def set_enabled(self, output, enabled):
        """(True, None), or (False, why). Enable or disable a dockable output."""
        out, err = self.call(["--output", output, "--on" if enabled else "--off"])
        return out is not None, err

    def recreate(self, output):
        """Rebuild one output's resources while retaining its mode and scale.
        Restore an enabled output if the requested configuration fails."""
        if not output.enabled or output.current is None:
            return False, "The output has no enabled mode to restore"
        out, err = self.call(["--output", output.name, "--off"])
        if out is None:
            return False, err
        args = ["--output", output.name, "--on", "--mode", output.current.arg(),
                "--scale", scale_arg(output.scale)]
        if output.transform != "normal":
            args += ["--transform", output.transform]
        out, err = self.call(args)
        if out is not None:
            return True, None
        restored, restore_err = self.call(args)
        if restored is not None:
            return False, err
        enabled, enable_err = self.call(["--output", output.name, "--on"])
        detail = f"{err}; restoring the output failed: {restore_err}"
        if enabled is None:
            detail += f"; enabling the output failed: {enable_err}"
        return False, detail


class Wlopm:
    """wlopm, for wlroots' output power management: an output turned off
    stops sending a signal, so the TV can sleep, and wlr-randr still lists
    it as enabled, in its mode. run as for Randr."""

    def __init__(self, cmd="wlopm", run=subprocess.run, timeout=5.0):
        self.cmd, self.run, self.timeout = cmd, run, timeout

    def call(self, args):
        """(stdout, None) or (None, why)."""
        try:
            r = self.run([self.cmd, *args], capture_output=True, text=True, timeout=self.timeout)
        except FileNotFoundError:
            return None, "wlopm isn't installed"
        except subprocess.TimeoutExpired:
            return None, "wlopm didn't answer"
        except OSError as e:
            return None, str(e)
        if r.returncode != 0:
            return None, (r.stderr or "").strip()[:300] or f"wlopm exited with {r.returncode}"
        return r.stdout, None

    def read(self):
        """({output: True if on}, None), or (None, why). wlopm prints a
        line per output: "HDMI-A-1 on"."""
        out, err = self.call([])
        if out is None:
            return None, err
        power = {}
        for line in out.splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[1] in ("on", "off"):
                power[parts[0]] = parts[1] == "on"
        return power, None

    def set(self, output, on):
        """(True, None), or (False, why)."""
        out, err = self.call(["--on" if on else "--off", output])
        return out is not None, err


def connectors(root="/sys/class/drm"):
    """{connector: (status, EDID digest)} for every DRM connector. Reading
    these doesn't probe the hardware, so polling them is cheap; a change
    means a TV was plugged, unplugged or swapped."""
    out = {}
    for path in glob.glob(os.path.join(root, "card*-*", "status")):
        d = os.path.dirname(path)
        try:
            with open(path) as f:
                status = f.read().strip()
            with open(os.path.join(d, "edid"), "rb") as f:
                edid = hashlib.sha1(f.read()).hexdigest()[:12]
        except OSError:
            continue
        out[os.path.basename(d)] = (status, edid)
    return out


class Display:
    """Keeps each enabled output in the mode the rules pick. A mode the
    player chooses is a trial first: it goes back by itself after TRIAL_S
    unless kept, in case the TV shows nothing in it."""

    def __init__(self, randr, settings, log, clock, invented=None, scanout=None,
                 *, internal_panel=False, dockable=False, internal_transform="90"):
        self.randr, self.settings, self.log, self.clock = randr, settings, log, clock
        self.scanout = scanout
        self.internal_panel = internal_panel
        self.dockable = dockable
        self.internal_transform = internal_transform
        # connector -> (width, height, Hz) of a mode the kernel command line
        # made up that the TV doesn't list (see edid.py), or None.
        self.invented = invented or (lambda name: None)
        self.dropped = {}  # what was left out of each output's list, as last logged
        self.outputs = []
        self.error = None
        self.failed = {}  # (fingerprint, mode) that wouldn't apply on that output -> when
        self.trial = None  # {"output", "display", "mode", "until"}

    def overrides(self):
        return self.settings.data["display"]["overrides"]

    def override(self, o):
        return Mode.from_key(self.overrides().get(o.display))

    def desired_transform(self, o):
        """Portrait handheld panels without compositor-applied rotation default to landscape."""
        if (self.internal_panel and is_internal_output(o.name) and o.transform == "normal"
                and o.preferred and o.preferred.width < o.preferred.height):
            return self.internal_transform
        return o.transform

    def _prefer_high_refresh(self, o):
        return bool(self.internal_panel and is_internal_output(o.name))

    def want(self, o):
        if self.trial and self.trial["output"] == o.name and self.trial["mode"] in o.modes:
            return self.trial["mode"], "trial"
        return pick(o, self.override(o), transform=self.desired_transform(o),
                    prefer_high_refresh=self._prefer_high_refresh(o))

    def _sync_docking(self, outputs, why):
        if not self.dockable or not outputs:
            return outputs
        internal = [o for o in outputs if is_internal_output(o.name)]
        external = [o for o in outputs if not is_internal_output(o.name)]
        if not internal:
            return outputs
        toggled = False
        if external:
            external_active = any(o.enabled for o in external)
            for o in external:
                if not o.enabled and not self.failed_lately(o, ("enabled", True)):
                    ok, err = self.randr.set_enabled(o.name, True)
                    self.log("dock_output", output=o.name, enabled=True, why=why, ok=ok, error=err)
                    toggled = True
                    if ok:
                        external_active = True
                    else:
                        self.failed[(o.fingerprint(), ("enabled", True))] = self.clock()
            if external_active:
                for o in internal:
                    if o.enabled and not self.failed_lately(o, ("enabled", False)):
                        ok, err = self.randr.set_enabled(o.name, False)
                        self.log("dock_output", output=o.name, enabled=False, why=why, ok=ok, error=err)
                        toggled = True
                        if not ok:
                            self.failed[(o.fingerprint(), ("enabled", False))] = self.clock()
            else:
                for o in internal:
                    if not o.enabled and not self.failed_lately(o, ("enabled", True)):
                        ok, err = self.randr.set_enabled(o.name, True)
                        self.log("dock_output", output=o.name, enabled=True, why=why, ok=ok, error=err)
                        toggled = True
                        if not ok:
                            self.failed[(o.fingerprint(), ("enabled", True))] = self.clock()
        else:
            for o in internal:
                if not o.enabled and not self.failed_lately(o, ("enabled", True)):
                    ok, err = self.randr.set_enabled(o.name, True)
                    self.log("dock_output", output=o.name, enabled=True, why=why, ok=ok, error=err)
                    toggled = True
                    if not ok:
                        self.failed[(o.fingerprint(), ("enabled", True))] = self.clock()
        if toggled:
            again = self.randr.outputs()
            if again:
                self.drop_invented(again)
                return again
        return outputs

    def refresh(self, why):
        """Read the outputs and put each in its mode. True if any changed."""
        outputs = self.randr.outputs()
        if outputs is None:
            changed = self.outputs != [] or self.error != self.randr.error
            self.outputs, self.error = [], self.randr.error
            return changed
        self.drop_invented(outputs)
        outputs = self._sync_docking(outputs, why)
        t = self.trial
        if t and not any(o.enabled and o.name == t["output"] and o.display == t["display"] for o in outputs):
            # The TV on trial went, or another took its port: the trial was
            # for that TV, and Keep mustn't remember the mode for it.
            self.trial = None
            self.log("mode_reverted", output=t["output"], mode=t["mode"].key, why="display_changed")
        tried, scaled = {}, {}
        for o in outputs:
            if not o.enabled:
                continue
            mode, rule = self.want(o)
            want_transform = self.desired_transform(o)
            need_transform = want_transform != o.transform
            if mode is not None and (mode != o.current or need_transform) and not self.failed_lately(o, mode):
                scale = scale_for(mode, want_transform)
                if need_transform:
                    ok, err = self.randr.set_mode(o.name, mode, scale, transform=want_transform)
                else:
                    ok, err = self.randr.set_mode(o.name, mode, scale)
                self.log("mode_set", output=o.name, display=o.display, mode=mode.key, rule=rule, why=why,
                         was=o.current.key if o.current else None, scale=scale, ok=ok, error=err)
                tried[o.name] = mode
                if not ok:
                    self.failed[(o.fingerprint(), mode)] = self.clock()
                continue
            # The mode stays (or can't be had): its scale, if it hasn't
            # it. A console updated while at 4K, a mode chosen outside the
            # rules (the dev console's, say), or a scale someone changed.
            scale = scale_for(o.current, o.transform)
            if o.current is None or o.scale == scale or self.failed_lately(o, ("scale", scale)):
                continue
            ok, err = self.randr.set_scale(o.name, scale)
            self.log("scale_set", output=o.name, display=o.display, mode=o.current.key, scale=scale,
                     was=o.scale, why=why, ok=ok, error=err)
            scaled[o.name] = scale
            if not ok:
                self.failed[(o.fingerprint(), ("scale", scale))] = self.clock()
        if tried or scaled:
            again = self.randr.outputs()
            if again:
                self.drop_invented(again)
                outputs = again
            # Said yes but kept another mode or scale: don't ask again
            # every poll.
            for o in outputs:
                if o.name in tried and o.current != tried[o.name]:
                    self.failed[(o.fingerprint(), tried[o.name])] = self.clock()
                if o.name in scaled and o.scale != scaled[o.name]:
                    self.failed[(o.fingerprint(), ("scale", scaled[o.name]))] = self.clock()
        if self.recover_scanout(outputs, why):
            again = self.randr.outputs()
            if again:
                self.drop_invented(again)
                outputs = again
        changed = outputs != self.outputs or self.error is not None
        self.outputs, self.error = outputs, None
        return changed

    def recover_scanout(self, outputs, why):
        """Recreate a confirmed primary plane that exceeds its HDMI mode.
        A large source scaled into the mode does not need recovery."""
        if self.scanout is None:
            self.scanout = Scanout()
        attempted = False
        for o in outputs:
            if not o.enabled or o.current is None:
                continue
            key = ("scanout", o.current)
            if self.failed_lately(o, key):
                continue
            observed = self.oversized_scanout(o)
            if observed is None:
                continue
            time.sleep(SCANOUT_SETTLE_S)
            confirmed = self.oversized_scanout(o)
            if confirmed is None or any(observed.get(k) != confirmed.get(k)
                                        for k in ("connector", "crtc", "mode", "destination", "plane")):
                continue
            # Recovery must not blank a persistently failing output every poll.
            self.failed[(o.fingerprint(), key)] = self.clock()
            ok, err = self.randr.recreate(o)
            self.log("scanout_recovery", output=o.name, display=o.display,
                     mode=o.current.key, scale=o.scale, why=why, observed=confirmed,
                     ok=ok, error=err)
            attempted = True
        return attempted

    def oversized_scanout(self, output):
        """Return an oversized primary destination in the reported mode."""
        observed = self.scanout.read(output.name)
        if observed is None or observed.get("mode") != [output.current.width, output.current.height]:
            return None
        destination = observed.get("destination", [])
        if len(destination) != 4:
            return None
        if destination[2] > output.current.width or destination[3] > output.current.height:
            return observed
        return None

    def failed_lately(self, o, what):
        """A mode (or ("scale", n)) that wouldn't apply on this output
        within RETRY_S."""
        failed = self.failed.get((o.fingerprint(), what))
        return failed is not None and self.clock() < failed + RETRY_S

    def drop_invented(self, outputs):
        """Take the kernel's made-up mode out of each output's list: the TV
        doesn't offer it, so it's neither picked nor offered."""
        for o in outputs:
            fake = self.invented(o.name)
            gone = [m for m in o.modes if fake and (m.width, m.height) == fake[:2]
                    and round(m.mhz / 1000) == fake[2]]
            o.modes = [m for m in o.modes if m not in gone]
            keys = [m.key for m in gone]
            if keys != self.dropped.get(o.name, []):
                self.dropped[o.name] = keys
                self.log("modes_invented", output=o.name, display=o.display, modes=keys)

    def first(self, name=None):
        """The output by name, or the first enabled one."""
        return next((o for o in self.outputs if o.enabled and (name is None or o.name == name)), None)

    def choose(self, name, key):
        """The player's choice: a mode's key, or AUTO for the rules. A
        mode is a trial until confirmed. Returns an error, or None."""
        o = self.first(name)
        if o is None:
            return "No display is connected."
        mode = Mode.from_key(key)
        if key != AUTO and (mode is None or mode not in o.modes):
            return "This display doesn't offer that mode."
        self.trial = None
        if key == AUTO:
            self.overrides().pop(o.display, None)
            self.settings.save()
        else:
            self.trial = {"output": o.name, "display": o.display, "mode": mode,
                          "until": self.clock() + TRIAL_S}
        self.log("mode_chosen", output=o.name, display=o.display, mode=key)
        self.try_again(o.name)
        self.refresh("chosen")
        now = self.first(o.name)
        if key != AUTO and (now is None or now.current != mode):
            # Refused: nothing to keep, and nothing to remember.
            self.trial = None
            return "The display didn't take that mode."
        return None

    def keep(self):
        t, self.trial = self.trial, None
        if not t:
            return "There's no mode to keep."
        self.overrides()[t["display"]] = t["mode"].key
        self.settings.save()
        self.log("mode_kept", output=t["output"], display=t["display"], mode=t["mode"].key)
        return None

    def revert(self, why="asked"):
        t, self.trial = self.trial, None
        if t:
            self.log("mode_reverted", output=t["output"], mode=t["mode"].key, why=why)
            self.try_again(t["output"])
            self.refresh("reverted")

    def try_again(self, name):
        """Forget the modes that wouldn't apply on this output. Polls don't
        ask for them again, but the player choosing a mode, or a trial
        going back, must really try: one failure (a moment the compositor
        said no) mustn't leave the screen in a mode that was on trial."""
        self.failed = {f: t for f, t in self.failed.items() if f[0][0] != name}

    def wire(self):
        outs = []
        for o in self.outputs:
            if not o.enabled:
                continue
            auto, rule = pick(o, prefer_high_refresh=self._prefer_high_refresh(o))
            mine = self.override(o)
            t = o.transform
            outs.append({"name": o.name, "display": o.display,
                         "mode": o.current.wire(t) if o.current else None, "scale": o.scale,
                         "auto": auto.wire(t) if auto else None, "rule": rule,
                         "override": mine.wire(t) if mine in o.modes else None,
                         "preferred": o.preferred.wire(t) if o.preferred else None,
                         "modes": [m.wire(t) for m in o.modes]})
        trial = None
        if self.trial:
            out_obj = self.first(self.trial["output"])
            t = out_obj.transform if out_obj else "normal"
            trial = {"output": self.trial["output"], "mode": self.trial["mode"].wire(t),
                     "seconds": max(0, round(self.trial["until"] - self.clock(), 1))}
        return {"outputs": outs, "trial": trial, "error": self.error}
