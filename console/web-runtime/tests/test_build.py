"""Fast, offline checks for runtime packaging and publication."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build
import release


class RuntimeBuild(unittest.TestCase):
    def test_web_angle_env_selects_backend_and_preserves_entry_arguments(self):
        # Run the actual shell launcher with an Electron stub that records argv.
        launcher = Path(__file__).resolve().parents[1] / "couchmix-web"
        script = launcher.read_text().replace("/runtime/electron", "./electron")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stub = root / "electron"
            stub.write_text("#!/bin/sh\nprintf '%s\\0' \"$@\"\n")
            stub.chmod(0o755)
            for backend in (None, "gles", "vulkan", "unknown"):
                env = {k: v for k, v in os.environ.items() if k != "COUCHMIX_WEB_ANGLE"}
                if backend is not None:
                    env["COUCHMIX_WEB_ANGLE"] = backend
                for args in (["/app/game title.html"], ["--prepare", "/app/prepare.html"]):
                    with self.subTest(backend=backend, args=args):
                        out = subprocess.check_output(["/bin/sh", "-c", script, "couchmix-web", *args],
                                                      cwd=root, env=env, text=True)
                        argv = out.split("\0")[:-1]
                        flags = argv[:argv.index("--")]
                        self.assertEqual(argv[len(flags) + 1:], args)
                        if backend == "vulkan":
                            self.assertIn("--use-gl=angle", flags)
                            self.assertIn("--use-angle=vulkan", flags)
                            self.assertNotIn("--use-angle=gles", flags)
                        else:
                            self.assertIn("--use-angle=gles", flags)
                            self.assertNotIn("--use-angle=vulkan", flags)
                        self.assertIn("--disable-software-rasterizer", flags)
                        self.assertNotIn("--disable-gpu", flags)
                        self.assertNotIn("--disable-webgl", flags)
                        self.assertNotIn("--disable-gpu-compositing", flags)

    def test_session_probe_requires_a_claim_before_using_the_board(self):
        probe = Path(__file__).with_name("board.py")
        require_claim = runpy.run_path(str(probe))["require_claim"]
        source = probe.resolve().parents[2] / "setup/claim.py"
        for layout in ("setup", "pi"):
            with self.subTest(layout=layout), tempfile.TemporaryDirectory() as home, \
                    patch.dict(os.environ, HOME=home):
                console = Path(home) / "console"
                (console / layout).mkdir(parents=True)
                (console / layout / "claim.py").write_bytes(source.read_bytes())
                with self.assertRaisesRegex(RuntimeError, "claim this console first"):
                    require_claim(console, "tester")
                claim = Path(home) / "couchmix/claim.json"
                claim.parent.mkdir()
                claim.write_text(json.dumps({"who": "tester", "until": time.time() + 60}))
                with self.assertRaisesRegex(RuntimeError, "claim this console first"):
                    require_claim(console, "other")
                require_claim(console, "tester")

    def test_tampered_cached_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "input.zip"
            path.write_bytes(b"broken")
            with self.assertRaisesRegex(SystemExit, "SHA-256 mismatch"):
                build.fetch("https://example.org/input.zip", "1" * 64, path.parent)

    def test_unresolved_dependencies_are_fatal_even_if_loader_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "electron").write_bytes(b"\x7fELF")
            with patch.object(build.architecture, "host_arch", return_value="amd64"), \
                    patch.object(build.manifest, "elf_info"), \
                    patch.object(build.subprocess, "check_output", return_value="libfoo.so.1 => not found\n"):
                with self.assertRaisesRegex(SystemExit, "unresolved dependency: libfoo"):
                    build.verify("arm64", root, root / "base")

    def test_pack_is_deterministic_and_matches_pins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app = root / "stage/resources/app"
            app.mkdir(parents=True)
            (app / "pads").write_bytes(b"helper")
            (app / "pads").chmod(0o775)
            (root / "stage/version").write_text(build.VERSION)
            pin = build.package("amd64", root / "stage", root / "dist")
            (app / "pads").chmod(0o755)
            (root / "stage/version").touch()
            self.assertEqual(pin, build.package("amd64", root / "stage", root / "dist"))
            asset = root / "dist" / pin["asset"]
            self.assertEqual(release.inspect(asset), (build.VERSION, pin))
            self.assertEqual(pin["unpacked_size"], 6 + len(build.VERSION))
            with subprocess.Popen(["zstd", "-dc", asset], stdout=subprocess.PIPE) as proc:
                with tarfile.open(mode="r|", fileobj=proc.stdout) as archive:
                    self.assertEqual([(m.name, m.mode, m.uid, m.mtime) for m in archive],
                                     [("resources/app/pads", 0o755, 0, 0), ("version", 0o644, 0, 0)])
            (app / "link").symlink_to("pads")
            with self.assertRaisesRegex(ValueError, "link"):
                build.package("amd64", root / "stage", root / "dist")

    def test_only_successful_main_dispatch_can_be_published(self):
        with patch.object(release, "_gh", return_value=json.dumps({
            "path": ".github/workflows/web-runtime.yml", "conclusion": "success",
            "event": "pull_request", "head_branch": "main",
            "head_repository": {"full_name": release.pins.REPO},
        })) as gh:
            with self.assertRaisesRegex(ValueError, "successful web runtime build"):
                release.collect(42, Path("."))
            gh.assert_called_once()

    def test_mismatch_stops_before_any_release_change(self):
        with patch.object(release, "_release") as lookup:
            with self.assertRaisesRegex(ValueError, "differs from"):
                release.publish("sha", {}, release.pins.ELECTRON_VERSION, {"amd64": {}})
            lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
