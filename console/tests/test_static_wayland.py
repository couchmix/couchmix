"""A static game using the Wayland socket directly, on a private 4K labwc output."""
import os
import platform
from pathlib import Path
import select
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

from game_fixture import CONSOLE, FIXTURES, Supervisor, stage_game
from runner import jail, wayland


def stop(process):
    if process.poll() is None:
        process.kill()
    process.wait(timeout=5)


def until(predicate, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := predicate():
            return value
        time.sleep(0.025)
    return None


@unittest.skipUnless(all(shutil.which(cmd) for cmd in ("cc", "wlrctl", "wlr-randr", "labwc")),
                     "needs labwc, wlr-randr, wlrctl and the native C toolchain")
class StaticWayland(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cm-static-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        config = self.root / "labwc"
        config.mkdir()
        shutil.copy(Path(CONSOLE, "setup/labwc/rc.xml"), config)
        self.display = self.root / "wayland-0"
        self.env = dict(os.environ, WAYLAND_DISPLAY=str(self.display))
        env = dict(self.env, XDG_RUNTIME_DIR=tmp.name, HOME=tmp.name, XDG_CONFIG_HOME=tmp.name,
                   WLR_BACKENDS="headless", WLR_RENDERER="pixman", WLR_LIBINPUT_NO_DEVICES="1",
                   WLR_HEADLESS_OUTPUTS="1")
        compositor = subprocess.Popen(["labwc", "-C", config], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(stop, compositor)
        self.assertTrue(until(self.display.is_socket), "private headless compositor failed to start")
        subprocess.run(["wlr-randr", "--output", "HEADLESS-1", "--custom-mode", "3840x2160",
                        "--scale", "2"], check=True, env=self.env, timeout=10)
        self.binary = self.root / "game"
        subprocess.run(["cc", "-Os", "-static", "-Wl,-z,max-page-size=65536", "-o", self.binary,
                        FIXTURES / "static_wayland.c"], check=True)

    def assert_window(self):
        subprocess.run(["wlrctl", "toplevel", "waitfor", "app_id:couchmix-game"],
                       env=self.env, check=True, timeout=5)

    def assert_output(self, text):
        self.assertIn("static: output 1920x1080 scale 1, window 1920x1080 fullscreen 1", text)
        self.assertIn("static: received window close", text)

    def test_raw_client_through_real_compositor(self):
        # Also exercises this path on non-ARM development machines.
        ctx = wayland.SecurityContext.open(str(self.display), str(self.root / "upstream"))
        self.addCleanup(ctx.close)
        proxy = wayland.GameProxy.open(jail.find_wlproxy(), ctx, self.root,
                                       ("--app-id", "couchmix-game", "--hide-cursor",
                                        "--hide-scale", "--fullscreen"))
        self.addCleanup(proxy.close)
        game = subprocess.Popen([self.binary], env=dict(self.env, WAYLAND_DISPLAY=proxy.path),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(stop, game)
        with proxy.take_notification() as notify:
            self.assertTrue(select.select([notify], [], [], 5)[0], "window never mapped")
            self.assertEqual(notify.read(2), b"M\n")
        self.assert_window()
        proxy.set_frozen(True)
        game.send_signal(signal.SIGSTOP)
        subprocess.run(["wlrctl", "toplevel", "close", "app_id:couchmix-game"],
                       env=self.env, check=True, timeout=5)
        game.send_signal(signal.SIGCONT)
        proxy.set_frozen(False)
        stdout, _ = game.communicate(timeout=5)
        self.assertEqual(game.returncode, 0, stdout)
        self.assert_output(stdout)

    @unittest.skipUnless(platform.machine() in ("aarch64", "arm64") and shutil.which("bwrap")
                         and jail.seccomp is not None, "needs native ARM64 bwrap and python3-seccomp")
    def test_real_supervisor_pause_resume_quit(self):
        if subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"],
                          capture_output=True).returncode:
            self.skipTest("bwrap cannot create a user namespace")
        scope = os.environ.get("COUCHMIX_TEST_SCOPE") == "1"
        # An absolute WAYLAND_DISPLAY keeps this private while allowing the
        # supervisor to reach the user's real scope manager and audio server.
        env = dict(self.env)
        env.setdefault("XDG_RUNTIME_DIR", str(self.root))
        sup = Supervisor(str(self.root), scope=scope, env=env,
                         extra=("--focus", "wlrctl", "--fullscreen", "--allow-software-gpu", "--dev-backtraces"))
        self.addCleanup(sup.cleanup)
        client = sup.start()
        stage_game(sup.dirs["dev"], "static", {"exec": ["bin/game"]}, self.binary.read_bytes())
        reg = client.call("dev_register", slug="static", title="Static game", pinned=True)
        self.assertTrue(reg["ok"], reg)
        since = client.mark()
        launch = client.call("launch", game=reg["id"])
        self.assertTrue(launch["ok"], launch)
        self.assertIsNotNone(client.wait_event("loaded", since, timeout=15), sup.output())
        self.assert_window()
        pid = until(lambda: (sup.pidfile() or {}).get("game"))
        self.assertTrue(pid, sup.output())
        if scope:
            cg = next(line[3:] for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines()
                      if line.startswith("0::"))
            cg_events = Path("/sys/fs/cgroup", cg.lstrip("/"), "cgroup.events")
            self.assertIn("couchmix-game-", cg)
        self.assertTrue(client.call("home")["ok"])
        if scope:
            self.assertTrue(until(lambda: "frozen 1" in cg_events.read_text()), cg_events.read_text())
        else:
            self.assertTrue(until(lambda: "\nState:\tT" in Path(f"/proc/{pid}/status").read_text()))
        self.assertEqual(client.call("status")["state"], "paused")
        self.assertTrue(client.call("resume")["ok"])
        if scope:
            self.assertTrue(until(lambda: "frozen 0" in cg_events.read_text()), cg_events.read_text())
        self.assertTrue(client.call("quit")["ok"])
        ended = client.wait_event("terminated", since)
        self.assertIsNotNone(ended, sup.output())
        self.assertEqual(ended["reason"], "quit", ended)
        events = sup.events()
        self.assertEqual(next(e["rc"] for e in events if e["kind"] == "terminated"), 0)
        log = next(e["log"] for e in events if e["kind"] == "launch")
        self.assert_output(Path(log).read_text())
