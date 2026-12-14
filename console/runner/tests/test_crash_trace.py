"""Store traces are best effort, and never log a game's executable identity."""

import ctypes
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

CONSOLE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CONSOLE))
from runner import crash, jail, manifest  # noqa: E402


class TraceJail(unittest.TestCase):
    def launch(self, flags, shim=None, kind="native"):
        game = manifest.Manifest({"entry": "index.html"} if kind == "web" else {"exec": ["game"]})
        game.static_elf = kind == "static"
        if kind == "web":
            game.arch = "web"
        host = {"COUCHMIX_CRASH_TRACE": "1", "COUCHMIX_DEV_TRACE": "1", "LD_PRELOAD": "/unknown"}
        return jail.Jail("/game", None, game, environ=host, extra_env=flags, dri=[],
                         web_runtime="/runtime", shim=shim)

    def test_only_explicit_dynamic_traces_preload(self):
        with tempfile.NamedTemporaryFile() as shim:
            for kind in ("native", "static", "web"):
                for dev, crash in (("0", "0"), ("0", "1"), ("1", "0"), ("1", "1")):
                    with self.subTest(kind=kind, dev=dev, crash=crash):
                        flags = {"COUCHMIX_DEV_TRACE": dev, "COUCHMIX_CRASH_TRACE": crash}
                        job = self.launch(flags, shim.name, kind)
                        argv = job.argv(10, 11, 12, 13)
                        if kind == "native" and "1" in (dev, crash):
                            self.assertEqual(job.env()["LD_PRELOAD"], jail.JAIL_SHIM)
                            self.assertEqual(argv[argv.index(shim.name) - 1],
                                             "--ro-bind" if dev == "1" else "--ro-bind-try")
                        else:
                            self.assertNotIn("LD_PRELOAD", job.env())
                            self.assertNotIn(jail.JAIL_SHIM, argv)
                        if kind != "native":
                            self.assertFalse(flags.keys() & job.env().keys())
            self.assertNotIn("LD_PRELOAD", self.launch({}, shim.name).env())

    @mock.patch.object(jail, "SHIM_PLACES", ())
    def test_absent_shim_is_required_only_in_development(self):
        for shim in (None, "/nonexistent/shim.so"):
            store = self.launch({"COUCHMIX_CRASH_TRACE": "1"}, shim)
            self.assertNotIn("LD_PRELOAD", store.env())
            self.assertNotIn("COUCHMIX_CRASH_TRACE", store.env())
            self.assertNotIn(jail.JAIL_SHIM, store.argv(10, 11, 12, 13))
            if jail.seccomp:
                try:
                    store.build()
                finally:
                    store.release()
            dev = self.launch({"COUCHMIX_DEV_TRACE": "1", "COUCHMIX_CRASH_TRACE": "1"}, shim)
            with self.assertRaisesRegex(RuntimeError, "development tracer"):
                dev.build()


PROBE = r"""
#include <dlfcn.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdio_ext.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <unistd.h>

static void handle(int signum) { _exit(42); }
static struct sigaction previous;
static volatile sig_atomic_t chained;
static void chain(int signum, siginfo_t *info, void *ctx) {
    if (chained) _exit(43);
    chained = 1;
    previous.sa_sigaction(signum, info, ctx);
}
volatile int *invalid;
int main(int argc, char **argv) {
    struct rlimit limit = {0, 0};
    if (setrlimit(RLIMIT_CORE, &limit) != 0) return 2;
    if (!strcmp(argv[1], "buffer")) {
        puts("line");
        return !!__flbf(stdout);
    }
    fputs("unfinished game output", stderr);
    fclose(stderr);
    if (!strcmp(argv[1], "custom")) signal(SIGSEGV, handle);
    if (!strcmp(argv[1], "chain")) {
        struct sigaction action = {.sa_sigaction = chain, .sa_flags = SA_SIGINFO};
        sigemptyset(&action.sa_mask);
        if (sigaction(SIGSEGV, &action, &previous) || !(previous.sa_flags & SA_SIGINFO)) return 5;
    }
    if (!strcmp(argv[1], "reuse")) {
        int save = open("scratch.sav", O_WRONLY | O_CREAT | O_TRUNC, 0600);
        if (save < 0 || dup2(save, 3) != 3 || write(3, "save", 4) != 4) return 6;
    }
    if (!strcmp(argv[1], "abort")) abort();
    if (argv[1][0] == '/') {
        void *library = dlopen(argv[1], RTLD_NOW);
        if (!library) return 3;
        int (*draw)(void) = dlsym(library, "draw");
        if (!draw) return 4;
        volatile int result = draw();
        return result;
    }
    return *invalid;
}
"""


@unittest.skipUnless(sys.platform.startswith("linux") and platform.machine() in ("x86_64", "aarch64")
                     and shutil.which("cc") and shutil.which("make"), "needs a supported Linux build toolchain")
class NativeTrace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory(prefix="private player ")
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cls.shim = root / "couchmix-shim.so"
        cls.game = root / "private-game"
        cls.driver = root / "libvulkan_panfrost.so.1.2"
        for source in ("shim.c", "Makefile"):
            shutil.copyfile(CONSOLE / "runner" / source, root / source)
        subprocess.run(["make", "-s", cls.shim.name], cwd=root, check=True)
        subprocess.run(["cc", "-fno-omit-frame-pointer", "-fPIE", "-pie", "-x", "c", "-", "-ldl", "-o", cls.game],
                       input=PROBE, text=True, check=True)
        subprocess.run(["cc", "-fno-omit-frame-pointer", "-shared", "-fPIC", "-x", "c", "-", "-o", cls.driver],
                       input="volatile int *invalid; int draw(void) { return *invalid; }", text=True, check=True)

    def probe(self, command, expected, dev="0", crash="1"):
        with tempfile.TemporaryFile() as log:
            result = subprocess.run([self.game, command], stderr=log, stdout=subprocess.PIPE, cwd=self.game.parent,
                                    timeout=5, env={"LD_PRELOAD": "./" + self.shim.name, "COUCHMIX_DEV_TRACE": dev,
                                                    "COUCHMIX_CRASH_TRACE": crash})
            log.seek(0)
            output = log.read()
        self.assertEqual(result.returncode, expected, output)
        return output.removeprefix(b"unfinished game output")

    def test_only_dev_modifies_buffering_and_exposes_executable_identity(self):
        for dev in ("0", "1"):
            for crash in ("0", "1"):
                with self.subTest(dev=dev, crash=crash):
                    self.probe("buffer", int(dev), dev, crash)
                    out = self.probe("draw", -signal.SIGSEGV, dev, crash)
                    if dev == "1":
                        self.assertIn(b"couchmix-executable:", out)
                        self.assertIn(b"couchmix-backtrace:", out)
                    elif crash == "1":
                        self.assertRegex(out, rb"^\ncouchmix-backtrace:(?: [0-9a-f]{16}){1,25}\n\Z")
                    else:
                        self.assertEqual(out, b"")

    def test_dlopen_fault_reports_file_offset_and_basename_only(self):
        out = self.probe(self.driver, -signal.SIGSEGV)
        match = re.fullmatch(rb"\ncouchmix-backtrace:(?: [0-9a-f]{16}){0,25}"
                             rb"\ncouchmix-fault-lib: libvulkan_panfrost\.so\.1\.2 0x([0-9a-f]{16})\n", out)
        self.assertIsNotNone(match, out)
        # Check the file offset against another mapping at a different address.
        draw = ctypes.cast(ctypes.CDLL(str(self.driver)).draw, ctypes.c_void_p).value
        for line in Path("/proc/self/maps").read_bytes().splitlines():
            region, _, offset, *_ = line.split()
            start, end = (int(addr, 16) for addr in region.split(b"-"))
            if start <= draw < end:
                entry = draw - start + int(offset, 16)
                self.assertIn(int(match[1], 16), range(entry, entry + 128))
                return
        self.fail("driver mapping missing")

    def test_unusable_or_private_basenames_are_omitted(self):
        for name in ("Private Name.so", "private@example.so", "private\n.so", "libc.so.invalid",
                     ".hidden.so", "libexample.so.5.", "x" * 94 + ".so", "private-plugin"):
            with self.subTest(name=name):
                path = self.driver.with_name(name)
                shutil.copyfile(self.driver, path)
                out = self.probe(path, -signal.SIGSEGV)
                self.assertNotIn(b"couchmix-fault-lib", out)
                self.assertNotIn(b"private", out.lower())

    def test_backported_mesa_name_survives_the_shim_and_reader(self):
        # The Orange Pi images use Mesa from Debian backports.
        driver = self.driver.with_name("libgallium-26.1.6-1~bpo13+1.so")
        shutil.copyfile(self.driver, driver)
        log = self.game.with_suffix(".log")
        log.write_bytes(self.probe(driver, -signal.SIGSEGV))
        self.assertEqual(crash.store_trace(log)["fault_lib"], driver.name)

    def test_engine_disposition_and_abort_signal_are_preserved(self):
        self.assertEqual(self.probe("custom", 42), b"")
        self.assertEqual(self.probe("chain", -signal.SIGSEGV).count(b"couchmix-backtrace:"), 1)
        out = self.probe("abort", -signal.SIGABRT)
        if platform.libc_ver()[0] == "glibc":
            self.assertRegex(out, rb"\ncouchmix-fault-lib: libc\.so\.6 0x[0-9a-f]{16}\n\Z")

    def test_reused_log_descriptor_cannot_append_to_a_save(self):
        for dev in ("0", "1"):
            with self.subTest(dev=dev):
                self.assertEqual(self.probe("reuse", -signal.SIGSEGV, dev=dev), b"")
                self.assertEqual((self.game.parent / "scratch.sav").read_bytes(), b"save")

    @unittest.skipUnless(shutil.which("bwrap") and jail.seccomp, "needs bwrap and python3-seccomp")
    def test_sandbox_allows_late_mapping_lookup_and_preserves_exit_status(self):
        if subprocess.run(["bwrap", "--unshare-user", "--ro-bind", "/", "/", "true"],
                          capture_output=True, timeout=5).returncode:
            self.skipTest("needs unprivileged user namespaces")
        for arg in ("draw", "/app/" + self.driver.name):
            with self.subTest(arg=arg), tempfile.TemporaryDirectory() as scratch:
                man = manifest.Manifest({"exec": [self.game.name, arg]})
                job = jail.Jail(self.game.parent, None, man, network=False, dri=[],
                                environ={"XDG_RUNTIME_DIR": scratch}, shim=str(self.shim),
                                extra_env={"COUCHMIX_CRASH_TRACE": "1"})
                log = Path(scratch) / "run.log"
                try:
                    cmd, fds = job.build()
                    with log.open("ab") as out:
                        result = subprocess.run(cmd, pass_fds=fds, stdin=subprocess.DEVNULL,
                                                stdout=out, stderr=subprocess.STDOUT, timeout=6)
                finally:
                    job.release()
                self.assertEqual(result.returncode, 128 + signal.SIGSEGV, log.read_bytes())
                trace = crash.store_trace(log)
                if arg == "draw":
                    self.assertTrue(trace["crash_offsets"])
                    self.assertNotIn("fault_lib", trace)
                else:
                    self.assertEqual(trace["fault_lib"], self.driver.name)
                self.assertNotIn(b"couchmix-executable", log.read_bytes())


class TraceReader(unittest.TestCase):
    def test_mapped_library_names_and_debian_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "run.log"
            for name in ("libSDL2-2.0.so.0.3200.4", "libpipewire-0.3.so.0.1402.0",
                         "libgallium-25.0.7-2+deb13u1.so", "libgallium-25.0.0-rc1.so",
                         "libgallium-26.0.0-devel.so", "libdril_dri.so", "libGLESv1_CM.so.1.2.0",
                         "libVkLayer_couchmix_vram.so"):
                with self.subTest(library=name):
                    log.write_text(f"couchmix-backtrace:\ncouchmix-fault-lib: {name} 0x0000000000001234\n")
                    self.assertEqual(crash.store_trace(log)["fault_lib"], name)

    def test_only_bounded_complete_records_from_the_current_log(self):
        store_trace = crash.store_trace

        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "run.log"
            marker = "couchmix-backtrace: 000000000000abcd\n"
            library = "couchmix-fault-lib: libpipewire-0.3.so.0 0x0000000000001234\n"
            log.write_text("noise" * 2000 + "\n" + marker + library)
            self.assertEqual(store_trace(log), {"crash_offsets": ["0x000000000000abcd"],
                                                "fault_lib": "libpipewire-0.3.so.0",
                                                "fault_offset": "0x0000000000001234"})
            log.write_text("couchmix-backtrace:\n" + library)
            self.assertEqual(store_trace(log)["fault_lib"], "libpipewire-0.3.so.0")
            for invalid in ("", "path " + marker, marker.rstrip(), marker + "x" * 8192,
                            "couchmix-backtrace:" + " 0123456789abcdef" * 26 + "\n",
                            "couchmix-backtrace:\n" + library.replace("libpipewire-0.3", "Private"),
                            "couchmix-backtrace:\n" + library.replace("libpipewire-0.3", "libspa-private"),
                            "couchmix-backtrace:\n" + library.replace("libpipewire-0.3", "libgallium-192.168.1.1"),
                            "couchmix-backtrace:\n" + library.replace("libpipewire-0.3", "libgallium-25.0.7-private"),
                            "couchmix-backtrace:\n" + library.replace("so.0", "so.192.168.1.1"),
                            "couchmix-backtrace:\n" + library.replace("libpipewire", "/home/libpipewire")):
                log.write_text(invalid)
                self.assertEqual(store_trace(log), {})
            log.write_text(marker)
            alias = log.with_suffix(".link")
            alias.symlink_to(log)
            self.assertEqual(store_trace(alias), {})
