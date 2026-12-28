"""Offline checks for the screenshot and game smoke-test commands."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from idle_timer import IdleTimer
from test_tool import cmdev


class Screenshot(unittest.TestCase):
    def setUp(self):
        self.runtime = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(mock.patch.dict("os.environ", XDG_RUNTIME_DIR=self.runtime))

    def capture_client(self, power, fail=False, outputs=""):
        calls = []
        def run(argv, **kwargs):
            calls.append(list(argv))
            if argv[0] == "wlopm":
                return subprocess.CompletedProcess(argv, 0, power.encode())
            if argv[0] == "wlr-randr":
                return subprocess.CompletedProcess(argv, 0, outputs.encode())
            return subprocess.CompletedProcess(argv, int(fail), stderr=b"failed to copy output HDMI-A-1")
        client = {}
        with mock.patch.object(subprocess, "run", side_effect=run):
            try:
                exec(cmdev.CAPTURE, client)
            except SystemExit as e:
                return calls, str(e)
            finally:
                if "holding" in client:
                    client["holding"].close()
        return calls, None

    def test_sleeping_display_is_reported_without_waking_it(self):
        calls, err = self.capture_client("HDMI-A-1 off\n")
        self.assertIn("powered off HDMI-A-1", err)
        self.assertEqual(calls, [["wlopm"]])
        calls, err = self.capture_client("HDMI-A-1 off\nHDMI-A-2 on\n")
        self.assertIsNone(err)
        self.assertEqual(calls, [["wlopm"], ["grim", "-t", "png", "-o", "HDMI-A-2", "-"]])

    def test_a_dimmed_game_brightens_first(self):
        for inhibited, waits in ((False, [mock.call(.4)]), (True, [])):  # held already: it isn't dim
            with self.subTest(inhibited=inhibited), tempfile.TemporaryDirectory() as runtime, \
                    mock.patch.dict("os.environ", XDG_RUNTIME_DIR=runtime), \
                    mock.patch("time.sleep") as sleep:
                timer = IdleTimer(runtime, inhibited)
                self.addCleanup(timer.close)
                sleep.side_effect = lambda _: self.assertEqual(timer.log, ["hold screenshot"])
                calls, err = self.capture_client("HDMI-A-1 on\n")
                self.assertIsNone(err)
                self.assertEqual(calls, [["wlopm"], ["grim", "-t", "png", "-"]])
                self.assertEqual(sleep.call_args_list, waits)
                self.assertEqual(timer.log[0], "hold screenshot")

    def test_disconnected_and_unknown_outputs_keep_distinct_diagnostics(self):
        _, err = self.capture_client("", fail=True, outputs="[]")
        self.assertIn("no enabled output", err)
        _, err = self.capture_client("", fail=True)
        self.assertEqual(err, "failed to copy output HDMI-A-1")
        calls, err = self.capture_client("")
        self.assertIsNone(err)
        self.assertEqual(calls, [["wlopm"], ["grim", "-t", "png", "-"]])

    def test_frame_and_truncation(self):
        from test_tool import png_bytes
        data = png_bytes()
        target = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "shot.png"
            idat = data.index(b"IDAT")
            damaged = bytearray(data)
            damaged[idat + 4] ^= 0xff
            for current in (data, data[:24], bytes(damaged), data[:33] + data[-12:]):
                source = Path(tmp) / "from-compositor"
                source.write_bytes(current)
                target.python.return_value = [
                    sys.executable, "-c", "import sys; from pathlib import Path; "
                    "sys.stdout.buffer.write(Path(sys.argv[1]).read_bytes())", str(source)]
                reply = io.StringIO()
                with contextlib.redirect_stdout(reply):
                    rc = cmdev.cmd_screenshot(SimpleNamespace(json=True, output=output), target, None)
                message = json.loads(reply.getvalue())
                if current == data:
                    self.assertEqual(rc, 0)
                    self.assertGreater(message["width"] * message["height"], 1)
                else:
                    self.assertEqual(rc, 1)
                    self.assertFalse(message["ok"])
                self.assertEqual(output.read_bytes(), data)
                self.assertEqual(set(Path(tmp).iterdir()), {output, source})
