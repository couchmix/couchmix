"""Tests for the standalone console/runner/hw_bench.c calibration benchmark."""

import json
import os
from pathlib import Path
import subprocess
import unittest


RUNNER_DIR = Path(__file__).resolve().parents[1]
BINARY = RUNNER_DIR / "couchmix-hw-bench"


def _ensure_built():
    subprocess.run(["make", "-s", "-C", str(RUNNER_DIR), "couchmix-hw-bench"], check=True)


class HwBenchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _ensure_built()

    def _run(self, *args, env=None, check=True):
        run_env = os.environ.copy()
        if env:
            run_env.update(env)
        return subprocess.run(
            [str(BINARY), *args],
            capture_output=True,
            text=True,
            timeout=30,
            env=run_env,
            check=check,
        )

    def test_cpu_only_quick_json_and_scaling(self):
        proc = self._run("--cpu-only", "--quick")
        data = json.loads(proc.stdout)
        self.assertEqual(data["bench_version"], 1)
        self.assertGreaterEqual(data["online_cpus"], 1)
        self.assertIsInstance(data["stable"], bool)
        self.assertIsInstance(data["unstable_reasons"], list)
        self.assertNotIn("gpu", data)
        for key in ("cpu_1t", "cpu_4t"):
            section = data[key]
            self.assertEqual(len(section["passes_chunks_s"]), 3)
            self.assertIsInstance(section["pinned_cpus"], list)
            self.assertGreaterEqual(len(section["pinned_cpus"]), 1)
            self.assertEqual(len(section["pinned_cpus"]), len(set(section["pinned_cpus"])))
            self.assertEqual(section["attempts"], 1)
            self.assertIsInstance(section["stable"], bool)
            self.assertGreater(section["cpu_util_pct"], 0.0)
            self.assertLessEqual(section["cpu_util_pct"], 100.0)
            if "other_cpu_cores" in section:
                self.assertGreaterEqual(section["other_cpu_cores"], 0.0)
            self.assertGreater(section["best_chunks_s"], 0.0)
            self.assertGreater(section["median_chunks_s"], 0.0)
            self.assertGreaterEqual(section["best_chunks_s"], section["median_chunks_s"])
            self.assertGreaterEqual(section["cv_pct"], 0.0)
            self.assertNotEqual(section["checksum"], "0x0000000000000000")
        expected_threads = min(4, data["online_cpus"])
        self.assertEqual(data["cpu_4t"]["threads"], expected_threads)
        # Only assert multi-thread speedup when threads weren't CPU-quota/load throttled.
        if (expected_threads >= 2 and data["cpu_4t"]["cpu_util_pct"] >= 90.0
                and data["cpu_4t"].get("other_cpu_cores", 0.0) <= 0.5):
            self.assertGreater(data["cpu_4t"]["best_chunks_s"], data["cpu_1t"]["best_chunks_s"] * 1.25)

    def test_software_gpu_rejected_unless_allowed(self):
        sw_env = {"LIBGL_ALWAYS_SOFTWARE": "1", "EGL_LOG_LEVEL": "fatal"}
        rejected = self._run("--gpu-only", "--quick", env=sw_env, check=False)
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("no hardware OpenGL ES 3.0 GPU", rejected.stderr)

        allowed = self._run("--gpu-only", "--quick", "--fbo-size", "256", "--allow-software", env=sw_env, check=False)
        if allowed.returncode != 0 and "dlopen" in allowed.stderr:
            self.skipTest("libEGL/libGLESv2 unavailable in test environment")
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        data = json.loads(allowed.stdout)
        self.assertNotIn("cpu_1t", data)
        gpu = data["gpu"]
        self.assertTrue(gpu["software"])
        self.assertEqual(gpu["api"], "gles")
        self.assertIn("drm_render_node", gpu)
        if gpu["drm_render_node"] is not None:
            self.assertTrue(gpu["drm_render_node"].startswith("/dev/dri/"))
        self.assertEqual(gpu["fbo_size"], 256)
        self.assertEqual(gpu["layers_per_draw"], 8)
        self.assertEqual(gpu["attempts"], 1)
        self.assertIsInstance(gpu["stable"], bool)
        self.assertEqual(len(gpu["passes_mpix_s"]), 3)
        self.assertGreater(gpu["best_mpix_s"], 0.0)
        self.assertNotEqual(gpu["checksum"], "0x00000000")

    def test_strict_stability_gate_and_retries(self):
        proc = self._run(
            "--cpu-only", "--quick", "--max-cv-pct", "0", "--retries", "1", "--strict",
            check=False,
        )
        self.assertEqual(proc.returncode, 3, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data["stable"])
        self.assertTrue(data["unstable_reasons"])
        self.assertEqual(data["cpu_1t"]["attempts"], 2)
        self.assertEqual(data["cpu_4t"]["attempts"], 2)

    def test_invalid_arguments(self):
        for bad in (
            ("--cpu-only", "--gpu-only"),
            ("--passes", "0"),
            ("--passes", "99"),
            ("--fbo-size", "300"),
            ("--max-cv-pct", "-1"),
            ("--min-cpu-util-pct", "105"),
            ("--max-other-cpu-cores", "-0.5"),
            ("--retries", "9"),
            ("--bogus",),
        ):
            with self.subTest(args=bad):
                proc = self._run(*bad, check=False)
                self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()
