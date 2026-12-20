#!/usr/bin/env python3
"""Run Couchmix test suites locally or in CI."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Callable


ROOT = Path(__file__).resolve().parents[1]

SANITIZE_BASE_CFLAGS = (
    "-O1 -g -Wall -Wextra -Wno-unused-parameter -fPIC -fno-omit-frame-pointer"
)
BT_PURE_PYTHON_CLASSES = (
    "InputNodesOf",
    "FakeBackendTest",
    "FakeStaleTest",
    "LogFile",
    "AdapterEnvFallback",
    "ValidationAndSocketTest",
)


@dataclass(frozen=True)
class SuiteResult:
    name: str
    passed: bool
    duration_s: float


def _pythonpath_env(*entries: Path) -> dict[str, str]:
    env = os.environ.copy()
    parts = [str(p) for p in entries]
    if env.get("PYTHONPATH"):
        parts.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def _append_opt(env: dict[str, str], key: str, item: str) -> None:
    existing = env.get(key, "")
    if not existing:
        env[key] = item
    elif item not in existing.split(":"):
        env[key] = f"{existing}:{item}"


def _run_cmd(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> bool:
    print(f"+ (cd {shlex.quote(str(cwd))} && {shlex.join(cmd)})", flush=True)
    proc = subprocess.run(cmd, cwd=cwd, env=env)
    return proc.returncode == 0


def _unittest_discover(
    start_dir: str,
    *,
    cwd: Path,
    fail_fast: bool,
    env: dict[str, str] | None = None,
) -> bool:
    cmd = [sys.executable, "-m", "unittest", "discover"]
    if fail_fast:
        cmd.append("-f")
    cmd.extend(["-s", start_dir])
    return _run_cmd(cmd, cwd=cwd, env=env)


def _run_image(fail_fast: bool, _sanitize: bool) -> bool:
    suites = ["image/tests", "image/spike", "image/spike/pi5", "image/spike/rock5c"]
    return all(_unittest_discover(path, cwd=ROOT, fail_fast=fail_fast) for path in suites)


def _run_system(fail_fast: bool, _sanitize: bool) -> bool:
    return _unittest_discover("tests", cwd=ROOT / "system", fail_fast=fail_fast)


def _run_dev(fail_fast: bool, _sanitize: bool) -> bool:
    return _unittest_discover("dev/tests", cwd=ROOT, fail_fast=fail_fast)


def _run_runner_c(fail_fast: bool, sanitize: bool) -> bool:
    runner_src = ROOT / "console" / "runner"
    if not sanitize:
        return _run_cmd(["make", "-C", str(runner_src), "test"], cwd=ROOT)

    # Copy console/runner into temporary directories and run `make clean`
    # before each build so prebuilt artifacts in the working tree can never
    # cause Make to skip recompiling under different CFLAGS, and sanitizer
    # binaries never pollute the working tree.
    all_ok = True
    with tempfile.TemporaryDirectory(prefix="couchmix-runner-sanitize-") as tmp:
        tmp_path = Path(tmp)

        default_dir = tmp_path / "default"
        shutil.copytree(runner_src, default_dir)
        ok_default = _run_cmd(["make", "-C", str(default_dir), "clean"], cwd=ROOT) and _run_cmd(
            ["make", "-B", "-C", str(default_dir), "test"], cwd=ROOT
        )
        all_ok = all_ok and ok_default
        if not ok_default and fail_fast:
            return False

        ubsan_dir = tmp_path / "ubsan"
        shutil.copytree(runner_src, ubsan_dir)
        ubsan_cflags = (
            f"{SANITIZE_BASE_CFLAGS} -fsanitize=undefined -fno-sanitize-recover=all"
        )
        ubsan_env = os.environ.copy()
        _append_opt(ubsan_env, "UBSAN_OPTIONS", "print_stacktrace=1")
        ok_ubsan = _run_cmd(["make", "-C", str(ubsan_dir), "clean"], cwd=ROOT) and _run_cmd(
            ["make", "-B", "-C", str(ubsan_dir), "test", f"CFLAGS={ubsan_cflags}"],
            cwd=ROOT,
            env=ubsan_env,
        )
        all_ok = all_ok and ok_ubsan
        if not ok_ubsan and fail_fast:
            return False

        # Exercise the protocol proxy, Vulkan dispatch, and hardware benchmark under ASan and UBSan.
        asan_dir = tmp_path / "asan"
        shutil.copytree(runner_src, asan_dir)
        asan_cflags = f"{SANITIZE_BASE_CFLAGS} -fsanitize=address,undefined -fno-sanitize-recover=all"
        ok_asan = _run_cmd(
            ["make", "-B", "-C", str(asan_dir), "test-proxy", "test-vram", "test-hw-bench", f"CFLAGS={asan_cflags}"],
            cwd=ROOT,
        )
        all_ok = all_ok and ok_asan
    return all_ok


def _run_runner_py(fail_fast: bool, _sanitize: bool) -> bool:
    return _unittest_discover("console/runner/tests", cwd=ROOT, fail_fast=fail_fast)


def _run_console(fail_fast: bool, _sanitize: bool) -> bool:
    return _unittest_discover("console/tests", cwd=ROOT, fail_fast=fail_fast)


def _run_bt(fail_fast: bool, _sanitize: bool) -> bool:
    console_dir = ROOT / "console"
    bt_cmd = [sys.executable, "bt/test_couchmix_bt.py"]
    if fail_fast:
        bt_cmd.append("-f")
    bt_cmd.extend(BT_PURE_PYTHON_CLASSES)
    ok_bt = _run_cmd(bt_cmd, cwd=console_dir)
    if not ok_bt and fail_fast:
        return False

    lsto_cmd = [sys.executable, "bt/test_couchmix_lsto.py"]
    if fail_fast:
        lsto_cmd.append("-f")
    ok_lsto = _run_cmd(lsto_cmd, cwd=console_dir)
    return ok_bt and ok_lsto


def _run_input(fail_fast: bool, _sanitize: bool) -> bool:
    cmd = [sys.executable, "input/test_couchmix_input.py"]
    if fail_fast:
        cmd.append("-f")
    return _run_cmd(cmd, cwd=ROOT / "console")


def _run_launcher(fail_fast: bool, _sanitize: bool) -> bool:
    env = _pythonpath_env(ROOT / "launcher", ROOT / "console")
    return _unittest_discover(
        "launcher/tests", cwd=ROOT, fail_fast=fail_fast, env=env
    )


SUITES: list[tuple[str, str, Callable[[bool, bool], bool]]] = [
    ("image", "SD card image pipeline script checks", _run_image),
    ("system", "System service unit and integration tests", _run_system),
    ("dev", "Developer CLI tests", _run_dev),
    ("runner-c", "C runner tests (with --sanitize: UBSan + ASan)", _run_runner_c),
    ("runner-py", "Runner Python jail and native manifest tests", _run_runner_py),
    ("console", "Console library, supervisor, and setup tests", _run_console),
    ("bt", "Bluetooth FakeBackend and lsto helper tests", _run_bt),
    ("input", "Input service tests", _run_input),
    ("launcher", "Launcher Python and QML convention tests", _run_launcher),
]
SUITE_MAP = {name: fn for name, _desc, fn in SUITES}


def _select_suites(requested: list[str]) -> list[str]:
    if not requested:
        return [name for name, _desc, _fn in SUITES]
    selected: list[str] = []
    seen: set[str] = set()
    unknown: list[str] = []
    seen_unknown: set[str] = set()
    for name in requested:
        if name not in SUITE_MAP:
            if name not in seen_unknown:
                unknown.append(name)
                seen_unknown.add(name)
        elif name not in seen:
            selected.append(name)
            seen.add(name)
    if unknown:
        valid = ", ".join(name for name, _desc, _fn in SUITES)
        print(
            f"Unknown suite(s): {', '.join(unknown)}. Valid suites: {valid}",
            file=sys.stderr,
        )
        sys.exit(2)
    return selected


def _print_summary(results: list[SuiteResult]) -> None:
    name_w = max([len("SUITE"), *(len(r.name) for r in results)])
    print("\n" + "=" * 56)
    print(f"{'SUITE':<{name_w}}  {'STATUS':<6}  {'DURATION':>10}")
    print("-" * 56)
    total_s = 0.0
    for r in results:
        status = "PASS" if r.passed else "FAIL"
        total_s += r.duration_s
        print(f"{r.name:<{name_w}}  {status:<6}  {r.duration_s:>9.2f}s")
    print("-" * 56)
    overall = "PASS" if all(r.passed for r in results) else "FAIL"
    print(f"{'TOTAL':<{name_w}}  {overall:<6}  {total_s:>9.2f}s")
    print("=" * 56)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run Couchmix test suites.",
    )
    parser.add_argument(
        "suites",
        nargs="*",
        help="Optional suite names to run.",
    )
    parser.add_argument(
        "--suite",
        action="append",
        dest="suite_flags",
        default=[],
        help="Suite name to run (repeatable).",
    )
    parser.add_argument(
        "--list",
        action="store_true",
        help="List available test suites and exit.",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop after the first failing suite.",
    )
    parser.add_argument(
        "--sanitize",
        action="store_true",
        help="Run C runner tests under sanitizers in a temporary directory.",
    )
    args = parser.parse_args(argv)

    if args.list:
        name_w = max(len(name) for name, _desc, _fn in SUITES)
        for name, desc, _fn in SUITES:
            print(f"{name:<{name_w}}  {desc}")
        return 0

    selected = _select_suites([*args.suite_flags, *args.suites])
    if args.sanitize and "runner-c" not in selected:
        print(
            "Note: --sanitize only applies to the runner-c suite (not selected).",
            file=sys.stderr,
        )
    results: list[SuiteResult] = []
    try:
        for name in selected:
            print(f"\n==> Running suite: {name}", flush=True)
            t0 = time.monotonic()
            passed = SUITE_MAP[name](args.fail_fast, args.sanitize)
            duration_s = time.monotonic() - t0
            results.append(SuiteResult(name=name, passed=passed, duration_s=duration_s))
            if not passed and args.fail_fast:
                break
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130

    _print_summary(results)
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
