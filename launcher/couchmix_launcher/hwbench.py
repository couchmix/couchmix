"""First-boot, pre-Home, and Settings hardware performance check screen.

Mixed into Console (console.py). While the benchmark runs, the screen is
completely static (no animated spinner) so Qt Quick uses zero GPU/CPU while
`couchmix-hw-bench` measures the console.
"""

import re

# Wait past Fader.qml's 180 ms screen crossfade before starting measurement so
# Qt Quick does not composite frames against the GPU benchmark.
HWBENCH_SETTLE_S = 0.35
HWBENCH_RETRY_SETTLE_S = 0.12

_NOMINAL_RAM_GB = (1, 2, 3, 4, 6, 8, 12, 16, 24, 32, 48, 64, 96, 128)
_ARCH_LABELS = {"arm64": "ARM64", "aarch64": "ARM64", "amd64": "x86-64", "x86_64": "x86-64"}
# Minimum console capability for suggesting 4K at 60 Hz on a 4K60 TV.
# Nominal 8 GiB RAM uses the same 0.82x floor as _format_ram_gb so real 8 GB
# systems with firmware/iGPU UMA carveouts qualify while 6 GB and smaller do not.
FOUR_K_MIN_GPU_TIER = 4
FOUR_K_MIN_MEMORY_MB = 6718


def _clean_gpu_name(name):
    """Strip Mesa/driver parentheticals so a GPU name fits cleanly on a card."""
    if not isinstance(name, str) or not name.strip():
        return ""
    text = re.sub(r"\s*\([^)]*\)\s*", " ", name).strip()
    text = re.sub(r"\s+", " ", text)
    if len(text) > 22 and text.endswith(" Graphics"):
        text = text[:-9].strip()
    return text


def _clean_cpu_name(name):
    """Trim trademark markers and integrated-GPU suffixes from a CPU model."""
    if not isinstance(name, str) or not name.strip():
        return ""
    text = name.replace("(R)", "").replace("(TM)", "").replace("(tm)", "")
    text = re.sub(r"\s+w/\s+.*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+CPU\s*@.*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+\d+-Core\s+Processor$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s+Processor$", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip()


def _format_ram_gb(total_mb):
    """Format total RAM MiB into a clean living-room label like '8 GB RAM'."""
    if type(total_mb) is not int or total_mb <= 0:
        return ""
    gib = total_mb / 1024.0
    for nominal in _NOMINAL_RAM_GB:
        if nominal * 0.82 <= gib <= nominal * 1.05:
            return f"{nominal} GB RAM"
    if gib >= 10:
        return f"{round(gib)} GB RAM"
    return f"{gib:.1f} GB RAM"


def _hardware_cards(hw, safe):
    """Build the three static hardware cards (Graphics, Processor, Memory)."""
    details = hw.get("details") if isinstance(hw.get("details"), dict) else {}
    graphics = hw.get("graphics") if isinstance(hw.get("graphics"), dict) else {}

    gpu_raw = details.get("vulkan_device") or details.get("gl_renderer") or ""
    gpu_val = safe(_clean_gpu_name(gpu_raw), 48) or "Hardware GPU"
    api_parts = []
    if isinstance(graphics.get("vulkan"), str) and graphics["vulkan"]:
        api_parts.append(f"Vulkan {graphics['vulkan']}")
    if isinstance(graphics.get("gles"), str) and graphics["gles"]:
        api_parts.append(f"GLES {graphics['gles']}")
    elif isinstance(graphics.get("gl"), str) and graphics["gl"]:
        api_parts.append(f"GL {graphics['gl']}")
    gpu_sub = safe(" · ".join(api_parts), 48) or "Shader & texture speed"

    arch_label = _ARCH_LABELS.get((hw.get("arch") or "").lower(), (hw.get("arch") or "").upper())
    cpu_model = safe(_clean_cpu_name(details.get("cpu_model") or ""), 48)
    cores = details.get("cpu_cores") if type(details.get("cpu_cores")) is int and details["cpu_cores"] > 0 else None
    if cpu_model:
        cpu_val = cpu_model
        cpu_parts = []
        if cores:
            cpu_parts.append(f"{cores} core" if cores == 1 else f"{cores} cores")
        if arch_label:
            cpu_parts.append(arch_label)
        cpu_sub = safe(" · ".join(cpu_parts), 48) or "Single & multi-core"
    elif cores and arch_label:
        cpu_val = f"{cores}-core {arch_label}"
        cpu_sub = "Single & multi-core"
    elif arch_label:
        cpu_val = arch_label
        cpu_sub = "Single & multi-core"
    else:
        cpu_val = "Console CPU"
        cpu_sub = "Single & multi-core"

    total_mb = hw.get("memory_total_mb")
    max_mb = hw.get("memory_max_mb")
    mem_val = _format_ram_gb(total_mb) or "System memory"
    if type(max_mb) is int and max_mb > 0:
        mem_sub = f"{max_mb / 1024.0:.1f} GB for games"
    else:
        mem_sub = "Game memory budget"

    return [
        {"kind": "gpu", "label": "Graphics", "value": gpu_val, "detail": gpu_sub},
        {"kind": "cpu", "label": "Processor", "value": cpu_val, "detail": cpu_sub},
        {"kind": "memory", "label": "Memory", "value": mem_val, "detail": mem_sub},
    ]


def clean_hardware(hw):
    """Sanitize a supervisor `hardware` profile dict before views read it."""
    if not isinstance(hw, dict):
        return {}
    out = {}
    if isinstance(hw.get("arch"), str):
        out["arch"] = hw["arch"]
    if isinstance(hw.get("graphics"), dict):
        out["graphics"] = dict(hw["graphics"])
    elif "graphics" in hw and hw["graphics"] is None:
        out["graphics"] = None
    for key in ("gpu_tier", "cpu_tier", "memory_total_mb", "memory_max_mb"):
        val = hw.get(key)
        if type(val) is int:
            out[key] = val
        elif key in hw and val is None:
            out[key] = None
    for key in ("bench_needed", "bench_throttled", "bench_degraded", "bench_fallback", "software_gpu"):
        if key in hw:
            out[key] = bool(hw[key])
    if isinstance(hw.get("preferred_graphics"), str):
        out["preferred_graphics"] = hw["preferred_graphics"]
    if isinstance(hw.get("details"), dict):
        d = hw["details"]
        clean_d = {}
        for key in ("gl_renderer", "vulkan_device", "cpu_model"):
            if isinstance(d.get(key), str) and d[key].strip():
                clean_d[key] = d[key].strip()[:120]
        if type(d.get("cpu_cores")) is int and d["cpu_cores"] > 0:
            clean_d["cpu_cores"] = d["cpu_cores"]
        if clean_d:
            out["details"] = clean_d
    return out


class HardwareBenchScreen:
    """Static performance check screen for first-boot setup, pre-Home hardware
    changes, and Settings -> About -> Re-run performance test."""

    def init_hwbench(self):
        self.hardware = {}
        self.hwbench = None
        self.hwbench_dismissed = False
        self.hwbench_seq = 0

    def on_hardware_profile(self, hw):
        if isinstance(hw, dict):
            self.hardware = clean_hardware(hw)

    def hardware_bench_needed(self):
        return bool(self.hardware.get("bench_needed") is True and not self.hardware.get("software_gpu"))

    def hardware_bench_available(self):
        return bool(self.hardware and not self.hardware.get("software_gpu")
                    and isinstance(self.hardware.get("graphics"), dict))

    def hardware_performance_label(self):
        gpu = self.hardware.get("gpu_tier")
        cpu = self.hardware.get("cpu_tier")
        if type(gpu) is int and type(cpu) is int:
            label = f"GPU tier {gpu} · CPU tier {cpu}"
            if self.hardware.get("bench_fallback"):
                label += " (unmeasured)"
            elif self.hardware.get("bench_throttled"):
                label += " (throttled)"
            elif self.hardware.get("bench_degraded"):
                label += " (degraded)"
            return label
        if self.hardware.get("bench_fallback"):
            return "Not measured"
        if self.hardware.get("bench_needed"):
            return "Not measured yet"
        return None

    def check_hwbench(self):
        """Show the one-time performance check before Home on an already-set-up
        console when hardware or bench_version changed."""
        # Wait for couchmix-system's first state when it is up so first-boot
        # setup takes precedence over the standalone pre-Home check.
        if self.system.up and not self.sys:
            return
        if (self.screen == "home" and self.setup is None and not self.setup_wanted
                and not self.hwbench_dismissed and self.hardware_bench_needed()
                and self.state_known and self.state == "idle" and not self.powering
                and not self.switch and self.whos is None and self.look() == "content"):
            self.open_hwbench("recheck")

    def open_hwbench(self, source):
        if source == "settings" and self.state != "idle":
            self.say("Close the running game before testing performance.")
            return
        # Clear any active toast so its fade-out animation cannot fire during
        # the GPU measurement passes.
        self.toast = None
        self.hwbench = {
            "source": source,
            "state": "running",
            "focus": 0,
            "gpu_tier": None,
            "cpu_tier": None,
            "throttled": False,
            "detail": "",
        }
        self.picker = None
        self.set_screen("hwbench")
        self.log("hwbench_open", source=source)
        self.start_hwbench(settle=HWBENCH_SETTLE_S)

    def start_hwbench(self, settle=0.0):
        b = self.hwbench
        if not b:
            return
        self.hwbench_seq += 1
        seq = self.hwbench_seq
        b["state"] = "running"
        b["focus"] = 0
        b["detail"] = ""
        if settle > 0:
            self.timer(settle, lambda s=seq: self._send_hwbench_start(s))
        else:
            self._send_hwbench_start(seq)

    def _send_hwbench_start(self, seq):
        b = self.hwbench
        if seq != self.hwbench_seq or self.screen != "hwbench" or not b or b["state"] != "running":
            return
        if not self.sup.send(cmd="run_hardware_bench"):
            b["state"] = "error"
            b["detail"] = "Couldn't reach the console service."

    def on_hardware_bench_reply(self, rt, msg):
        if rt == "run_hardware_bench":
            if not msg.get("ok") and self.hwbench:
                self.hwbench["state"] = "error"
                self.hwbench["focus"] = 0
                self.hwbench["detail"] = self.safe_text(
                    msg.get("detail") or msg.get("error") or "Performance test couldn't start.", 240
                )
        elif rt == "accept_hardware_bench":
            if msg.get("ok"):
                if isinstance(msg.get("hardware"), dict):
                    self.on_hardware_profile(msg["hardware"])
                if self.hwbench:
                    self._finish_hwbench()
            elif self.hwbench:
                self.hwbench["state"] = "error"
                self.hwbench["focus"] = 0
                self.hwbench["detail"] = self.safe_text(
                    msg.get("detail") or msg.get("error") or "Couldn't save performance results.", 240
                )

    def on_hardware_bench_event(self, msg):
        state = msg.get("state")
        if isinstance(msg.get("hardware"), dict):
            self.on_hardware_profile(msg["hardware"])
        b = self.hwbench
        if not b:
            return
        if state == "running":
            b["state"] = "running"
            b["detail"] = ""
        elif state == "done":
            gpu = msg.get("gpu_tier") if type(msg.get("gpu_tier")) is int else self.hardware.get("gpu_tier")
            cpu = msg.get("cpu_tier") if type(msg.get("cpu_tier")) is int else self.hardware.get("cpu_tier")
            b["gpu_tier"] = gpu
            b["cpu_tier"] = cpu
            b["throttled"] = bool(msg.get("throttled"))
            b["focus"] = 0
            if msg.get("save_error"):
                self.say("Performance measured, but couldn't save results to storage.")
            elif b["source"] == "settings" and type(gpu) is int and type(cpu) is int:
                self.say(f"Performance updated: GPU tier {gpu} · CPU tier {cpu}.", quiet=True)
            self._finish_hwbench()
        elif state == "warning":
            b["state"] = "warning"
            b["gpu_tier"] = msg.get("gpu_tier") if type(msg.get("gpu_tier")) is int else None
            b["cpu_tier"] = msg.get("cpu_tier") if type(msg.get("cpu_tier")) is int else None
            b["throttled"] = bool(msg.get("throttled"))
            b["detail"] = self.safe_text(
                msg.get("detail") or "Console was throttled or busy during the test.", 240
            )
            b["focus"] = 0
            self.check_no_pad()
        elif state == "error":
            b["state"] = "error"
            b["detail"] = self.safe_text(
                msg.get("detail") or "Performance test failed.", 240
            )
            b["focus"] = 0
            self.check_no_pad()

    def _finish_hwbench(self):
        b = self.hwbench
        if not b:
            return
        self.hwbench_seq += 1
        on_screen = self.screen == "hwbench"
        source = b["source"]
        self.hwbench = None
        if not on_screen:
            return
        if source == "setup":
            self.setup_go("4k")
        elif source == "settings":
            self.set_screen("settings")
        else:
            self.to_home()
        self.check_no_pad()

    @staticmethod
    def _hwbench_buttons(b):
        state = b["state"]
        source = b["source"]
        if state == "running":
            return []
        if state == "warning":
            return ["Try again", "Keep result" if source == "settings" else "Continue anyway"]
        return ["Try again", "Back" if source == "settings" else "Skip for now"]

    def press_hwbench(self, action):
        b = self.hwbench
        if not b or b["state"] == "running":
            return
        buttons = self._hwbench_buttons(b)
        if action == "left" and buttons:
            b["focus"] = max(0, b["focus"] - 1)
        elif action == "right" and buttons:
            b["focus"] = min(len(buttons) - 1, b["focus"] + 1)
        elif action == "back":
            if b["source"] == "settings":
                self.hwbench_seq += 1
                self.hwbench = None
                self.set_screen("settings")
        elif action == "confirm" and buttons:
            idx = max(0, min(b["focus"], len(buttons) - 1))
            if idx == 0:
                self.start_hwbench(settle=HWBENCH_RETRY_SETTLE_S)
            elif b["state"] == "warning":
                if not self.sup.send(cmd="accept_hardware_bench"):
                    b["state"] = "error"
                    b["focus"] = 0
                    b["detail"] = "Couldn't reach the console service."
            else:
                if b["source"] == "settings":
                    self.hwbench_seq += 1
                    self.hwbench = None
                    self.set_screen("settings")
                else:
                    self.hwbench_dismissed = True
                    self.sup.send(cmd="accept_hardware_bench", fallback=True)
                    self._finish_hwbench()

    def hwbench_view(self):
        if self.screen != "hwbench" or not self.hwbench:
            return {}
        b = self.hwbench
        state = b["state"]
        buttons = self._hwbench_buttons(b)
        gpu, cpu = b.get("gpu_tier"), b.get("cpu_tier")
        tier_summary = f"GPU tier {gpu} · CPU tier {cpu}" if type(gpu) is int and type(cpu) is int else ""
        if state == "running":
            title = "Checking console performance"
            subtitle = "Matching games to your hardware so everything runs smoothly."
            line = "Measuring graphics and processor speed · about 10 seconds"
            tone = ""
            cards = _hardware_cards(self.hardware, self.safe_text)
        elif state == "warning":
            title = "Performance check interrupted"
            subtitle = "We couldn't get a steady reading right now."
            line = b["detail"]
            tone = "bad"
            cards = []
        else:
            title = "Performance check unavailable"
            subtitle = "We couldn't measure this console's hardware."
            line = b["detail"] or "Couldn't measure console performance."
            tone = "bad"
            cards = []
        return {
            "state": state,
            "title": title,
            "subtitle": subtitle,
            "line": self.safe_text(line, 300),
            "tierSummary": tier_summary,
            "cards": cards,
            "tone": tone,
            "buttons": buttons,
            "focus": max(0, min(b["focus"], len(buttons) - 1)) if buttons else 0,
        }
