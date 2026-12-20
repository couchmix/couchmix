"""First-boot, pre-Home, and Settings hardware performance check screen.

Mixed into Console (console.py). While the benchmark runs, the screen is
completely static (no animated spinner) so Qt Quick uses zero GPU/CPU while
`couchmix-hw-bench` measures the console.
"""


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
    for key in ("gpu_tier", "cpu_tier", "memory_max_mb", "memory_total_mb"):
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
    return out


class HardwareBenchScreen:
    """Static performance check screen for first-boot setup, pre-Home hardware
    changes, and Settings -> About -> Re-run performance test."""

    def init_hwbench(self):
        self.hardware = {}
        self.hwbench = None
        self.hwbench_dismissed = False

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
                and self.whos is None and self.look() == "content"):
            self.open_hwbench("recheck")

    def open_hwbench(self, source):
        if source == "settings" and self.state != "idle":
            self.say("Close the running game before testing performance.")
            return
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
        self.start_hwbench()

    def start_hwbench(self):
        b = self.hwbench
        if not b:
            return
        b["state"] = "running"
        b["focus"] = 0
        b["detail"] = ""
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
            b["gpu_tier"] = msg.get("gpu_tier") if type(msg.get("gpu_tier")) is int else self.hardware.get("gpu_tier")
            b["cpu_tier"] = msg.get("cpu_tier") if type(msg.get("cpu_tier")) is int else self.hardware.get("cpu_tier")
            b["throttled"] = bool(msg.get("throttled"))
            b["focus"] = 0
            if msg.get("save_error"):
                self.say("Performance measured, but couldn't save results to storage.")
            if b["source"] in ("setup", "recheck"):
                self._finish_hwbench()
            else:
                b["state"] = "done"
                self.check_no_pad()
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
        on_screen = self.screen == "hwbench"
        source = b["source"]
        self.hwbench = None
        if not on_screen:
            return
        if source == "setup":
            self.setup_go("done")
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
        if state == "done":
            return ["Done"]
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
            if b["state"] == "done":
                self._finish_hwbench()
            elif b["source"] == "settings":
                self.hwbench = None
                self.set_screen("settings")
        elif action == "confirm" and buttons:
            idx = max(0, min(b["focus"], len(buttons) - 1))
            if b["state"] == "done":
                self._finish_hwbench()
            elif idx == 0:
                self.start_hwbench()
            elif b["state"] == "warning":
                if not self.sup.send(cmd="accept_hardware_bench"):
                    b["state"] = "error"
                    b["focus"] = 0
                    b["detail"] = "Couldn't reach the console service."
            else:
                if b["source"] == "settings":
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
            line = "Measuring graphics and processor speed. This takes about 10 seconds."
            tone = ""
        elif state == "done":
            title = "Performance check complete"
            line = tier_summary or "Console performance updated."
            tone = "ok"
        elif state == "warning":
            title = "Performance check interrupted"
            line = b["detail"]
            if tier_summary:
                line = f"{line} Measured {tier_summary}."
            tone = "bad"
        else:
            title = "Performance check unavailable"
            line = b["detail"] or "Couldn't measure console performance."
            tone = "bad"
        return {
            "state": state,
            "title": title,
            "line": self.safe_text(line, 300),
            "tone": tone,
            "buttons": buttons,
            "focus": max(0, min(b["focus"], len(buttons) - 1)) if buttons else 0,
        }
