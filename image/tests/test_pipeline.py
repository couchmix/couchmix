#!/usr/bin/env python3
"""Host-side checks for native Debian console builds and their rootfs verifier."""

import os
from pathlib import Path
import re
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def read(*path):
    with open(os.path.join(REPO, *path)) as f:
        return f.read()


def excludes(text, dest):
    """The --exclude patterns of the rsync that copies to DEST/ (couchmix-console, say)."""
    for line in text.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("rsync") and f"{dest}/" in line:
            return sorted(p.strip("'\"") for p in re.findall(r"--exclude\s+(\S+)", line))
    raise AssertionError(f"no rsync to {dest}/")


class Layout(unittest.TestCase):
    def test_labwc_cursor_is_one_transparent_pixel(self):
        install = runpy.run_path(os.path.join(REPO, "image/install-blank-cursor.py"))["install"]
        env = read("console/setup/labwc/environment").splitlines()
        self.assertIn("XCURSOR_THEME=couchmix-blank", env)
        with tempfile.TemporaryDirectory() as tmp:
            icons = Path(tmp)
            default = icons / "default/index.theme"
            default.parent.mkdir()
            default.write_text("[Icon Theme]\nInherits=Adwaita\n")
            install(icons)
            install(icons)  # Reinstall over existing aliases.
            self.assertEqual(default.read_text(), "[Icon Theme]\nInherits=Adwaita\n")
            theme = icons / "couchmix-blank/cursors"
            for name in ("default", "left_ptr", "arrow", "pointer", "wait", "progress",
                         "grab", "grabbing", "text", "nw-resize"):
                self.assertEqual((theme / name).readlink(), Path("blank"))
            data = (theme / "default").read_bytes()
            self.assertEqual(struct.unpack_from("<4s6I", data), (b"Xcur", 16, 65536, 1, 0xfffd0002, 1, 28))
            self.assertEqual(struct.unpack("<10I", data[28:]), (36, 0xfffd0002, 1, 1, 1, 1, 0, 0, 0, 0))

    def test_loop_allocated_after_container_start(self):
        entry = next(Path("/sys/class/block").glob("loop[0-9]*/dev"), None)
        if entry is None:
            self.skipTest("needs Linux loop device metadata")
        device = f"/dev/{entry.parent.name}"
        major, minor = entry.read_text().strip().split(":")
        # Simulate util-linux's missing-node report without attaching a block
        # device. Container /dev may have or lack this entry on the test host.
        subprocess.run(["bash", "-eu", "-c", """
            expected=$1
            nodespec="$1 b $2 $3"
            losetup() {
                if [[ $1 == -f ]]; then printf '%s (lost)\\n' "$expected"
                else [[ ${@: -2:1} == "$expected" ]]; fi
            }
            mknod() { [[ $* == "$nodespec" ]]; }
            source image/loop.sh
            IMG=fixture
            loop result 1 4 -r
            [[ $result == "$expected" && ${loops[0]} == "$expected" ]]
        """, "loop-test", device, major, minor], cwd=REPO, check=True)

    def test_rootfs_verifier_ignores_paths_outside_packaged_trees(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs

        for path in ("", "README.md", "dev/tool.py", "console/", "console/web-runtime/main.cjs"):
            with self.subTest(path=path):
                self.assertFalse(check_rootfs.packaged(path))

    def test_itch_image_paths_and_imports(self):
        from unittest.mock import patch

        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs

        for name in ("console/library/itch_store.py", "console/library/itch_player.py",
                     "console/supervisor/itch_credentials.py", "console/supervisor/itch_config.py",
                     "console/supervisor/itch_service.py",
                     "launcher/couchmix_launcher/itch_ui.py", "launcher/qml/ItchDialog.qml"):
            self.assertTrue(check_rootfs.packaged(name))
        for name in ("console/tests/test_itch_supervisor.py", "sites/couchmix.gg/pairing-tests/report.cjs"):
            self.assertFalse(check_rootfs.packaged(name))
        for unit in ("console/setup/systemd/couchmix-supervisor.service", "launcher/systemd/couchmix-launcher.service"):
            self.assertIn("LimitCORE=0", read(unit).splitlines())
        with tempfile.TemporaryDirectory() as tmp:
            img = check_rootfs.Image(tmp, tmp)
            vault = Path(img.p(check_rootfs.HOME + "/couchmix/.itch-credentials"))
            vault.mkdir(mode=0o700, parents=True)
            Path(tmp, "opt").mkdir()
            Path(tmp, "opt/couchmix").symlink_to(REPO)
            results = {}
            registration = {}

            def local(*argv):
                script = argv[-1].replace("/opt/couchmix/", REPO + "/")
                if registration:
                    script = (f"import sys; sys.path.insert(0, {os.path.join(REPO, 'console')!r}); "
                              f"from supervisor import itch_config; vars(itch_config).update({registration!r}); "
                              + script)
                return subprocess.run([*argv[:-1], script], text=True, capture_output=True)

            with patch.multiple(check_rootfs, UID=os.getuid(), GID=os.getgid()), patch.object(img, "run", local), \
                    patch.object(check_rootfs, "check", lambda name, ok, detail="": results.update({name: ok})):
                check_rootfs.check_itch(img, REPO)
                self.assertTrue(results and all(results.values()), results)
                for registration in (dict(CLIENT_ID="bad client"), dict(CLIENT_ID="x" * 257),
                                     dict(CLIENT_ID="á"), dict(CLIENT_ID="client\n"),
                                     dict(CLIENT_ID="", BUY_INSTALL=True),
                                     dict(REDIRECT_URI="https://example.org/"),
                                     dict(SCOPES="profile:me profile:owned game:view:uploads game:write")):
                    with self.subTest(registration=registration):
                        check_rootfs.check_itch(img, REPO)
                        self.assertFalse(all(results.values()), results)
                registration = dict(CLIENT_ID="!" * 255 + "~", BUY_INSTALL=True)
                check_rootfs.check_itch(img, REPO)
                self.assertTrue(all(results.values()), results)
                with patch.object(check_rootfs, "GID", os.getgid() + 1):
                    check_rootfs.check_itch(img, REPO)
                    self.assertFalse(all(results.values()), results)
                vault.chmod(0o755)
                check_rootfs.check_itch(img, REPO)
                self.assertFalse(all(results.values()))
                vault.chmod(0o700)
                (vault / "forbidden").touch()
                check_rootfs.check_itch(img, REPO)
                self.assertFalse(all(results.values()))

    @unittest.skipUnless(shutil.which("rsync"), "needs rsync")
    def test_rootfs_verifier_matches_the_rsync_rules(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs

        cases = ("runtime.py", "bt/test_bt.py", "bt/Dockerfile.test", "bt/run-tests.sh",
                 "web-runtime/main.cjs", "web-runtime/probe/index.html", "runner/web_runtime_pins.py",
                 "input/test_input.py", "bench/soak.py", "carts/probe/couchmix.json", "runner/tests/test.py",
                 "runner/couchmix-shim.so", "runner/couchmix-wlproxy", "runner/couchmix-audio-fader",
                 "runner/couchmix-hw-bench",
                 "runner/libVkLayer_couchmix_vram.so", "runner/VkLayer_couchmix_vram.json", "nested/__pycache__/compiled.pyc",
                 "tests/test_ui.py", "sim/Dockerfile", "pi/check_display.py", "results/log")
        script = read("image", "mmdebstrap.sh")
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "src")
            for path in cases:
                target = os.path.join(source, path)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                open(target, "a").close()
            for tree in ("console", "launcher", "system"):
                dest = os.path.join(tmp, tree)
                args = ["rsync", "-a"]
                for pattern in excludes(script, f"$app/{tree}"):
                    args.extend(["--exclude", pattern])
                subprocess.run([*args, source + "/", dest], check=True)
                for path in cases:
                    self.assertEqual(check_rootfs.packaged(f"{tree}/{path}"),
                                     os.path.isfile(os.path.join(dest, path)), f"{tree}/{path}")


class Profiles(unittest.TestCase):
    def test_default_matrix_uses_release_boards_and_manual_builds_accept_other_profiles(self):
        from runpy import run_path
        matrix = run_path(os.path.join(REPO, "image", "board_matrix.py"))["matrix"]
        rows = matrix(REPO, "all")["include"]
        self.assertEqual({r["board"] for r in rows}, {"x86_64", "pi5", "rock5c", "opi5b", "opi6", "odin2portal", "odin3"})
        self.assertEqual(matrix(REPO, "all", release=True)["include"], rows)
        for row in rows:
            arch = "amd64" if row["board"] == "x86_64" else "arm64"
            self.assertEqual(row["arch"], arch)
            self.assertEqual(row["runner"], "ubuntu-24.04" if arch == "amd64" else "ubuntu-24.04-arm")
            self.assertEqual(matrix(REPO, row["board"])["include"], [row])
        with tempfile.TemporaryDirectory() as tmp:
            draft = os.path.join(tmp, "image", "boards", "draft")
            os.makedirs(draft)
            with open(os.path.join(draft, "board.conf"), "w") as out:
                out.write("BOARD=draft\nBOARD_FAMILY=rk3588\nARCH=arm64\nRELEASE=0\n")
            self.assertEqual(matrix(tmp, "all")["include"], [])
            self.assertEqual(matrix(tmp, "draft")["include"], [
                {"board": "draft", "arch": "arm64", "runner": "ubuntu-24.04-arm"}])
            with self.assertRaisesRegex(ValueError, "unavailable"):
                matrix(tmp, "draft", release=True)
        with self.assertRaises(ValueError):
            matrix(REPO, "../pi5")


class Build(unittest.TestCase):
    def test_report_key_only_enters_the_staged_console(self):
        from runpy import run_path

        # Exercise the build step without contacting Sentry or building an OS.
        script = read("image", "mmdebstrap.sh")
        start = script.index('if [[ -n ${COUCHMIX_SENTRY_CONSOLE_DSN:-} ]]')
        step = script[start:script.index("\nfi\n", start) + 3]
        source = Path(REPO, "console/reporter/config.py")
        dsn = "https://" + "a" * 32 + "@o123.ingest.us.sentry.io/456"
        with tempfile.TemporaryDirectory() as app:
            target = Path(app, "console/reporter/config.py")
            target.parent.mkdir(parents=True)
            for key in ("", dsn, dsn + "?private=data"):
                with self.subTest(enabled=bool(key), valid=key in ("", dsn)):
                    shutil.copyfile(source, target)
                    result = subprocess.run(["bash", "-eu", "-c", step], capture_output=True,
                                            env=dict(os.environ, app=app, COUCHMIX_SENTRY_CONSOLE_DSN=key))
                    self.assertEqual(result.returncode == 0, key in ("", dsn), result.stderr)
                    staged = run_path(str(target))
                    self.assertEqual(staged["CONSOLE_DSN"], dsn if key == dsn else "")
                    self.assertEqual(staged["WEB_DSN"], "")
            self.assertEqual(run_path(str(source))["CONSOLE_DSN"], "")

    def test_only_gits_files_go_in(self):
        """Not the worktree: an untracked or ignored file lying in it (a key,
        a scratch file) would ship under a clean revision's name."""
        text = read("image", "build.sh")
        self.assertIn("git describe --tags --match 'v[0-9]*' --always --dirty --abbrev=12", text)
        self.assertIn("git archive", text)
        self.assertIn("TREE=$(git stash create)", text, "changes not committed too, as -dirty says")
        self.assertNotIn('"$REPO":/repo', text, "the checkout isn't mounted into the build")

    def test_build_cli_rejects_unknown_boards_vendor_images_and_invalid_snapshots(self):
        build_sh = os.path.join(REPO, "image", "build.sh")
        for args, msg in (
            (["--board", "rk3588-unknown"], "unknown board"),
            (["--board", "../pi5"], "unknown board"),
            (["--base-url", "https://example.com/os.img.xz"], "usage"),
            (["--snapshot", "last-week"], "snapshot"),
        ):
            r = subprocess.run(["bash", build_sh, *args], capture_output=True, text=True)
            self.assertEqual(r.returncode, 2, f"{args}: {r.stdout} {r.stderr}")
            self.assertIn(msg, r.stderr)

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_git_archive_leaves_untracked_and_ignored_files_out(self):
        tmp = tempfile.mkdtemp(prefix="image-archive-")
        self.addCleanup(shutil.rmtree, tmp)
        git = ["git", "-C", tmp, "-c", "user.email=t@t", "-c", "user.name=t"]
        subprocess.run(["git", "init", "-q", tmp], check=True)
        os.makedirs(os.path.join(tmp, "console"))
        for name, text in (("console/kept.py", "x"), ("console/.gitignore", "*.sav\n")):
            with open(os.path.join(tmp, name), "w") as f:
                f.write(text)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "x"], check=True)
        for name in ("console/stray.key", "console/game.sav"):
            with open(os.path.join(tmp, name), "w") as f:
                f.write("secret")
        with open(os.path.join(tmp, "console/kept.py"), "w") as f:
            f.write("changed")
        tree = subprocess.run(git + ["stash", "create"], capture_output=True, text=True).stdout.strip() or "HEAD"
        names = subprocess.run(git + ["archive", "--format=tar", tree, "console"], capture_output=True).stdout
        listed = subprocess.run(["tar", "-tf", "-"], input=names, capture_output=True).stdout.decode().split()
        self.assertEqual(sorted(listed), ["console/", "console/.gitignore", "console/kept.py"])
        self.assertEqual(subprocess.run(git + ["stash", "list"], capture_output=True, text=True).stdout, "",
                         "the stash isn't touched")


class Pins(unittest.TestCase):
    def test_locked_bsp_candidate_can_survive_vendor_pruning(self):
        sys.path.insert(0, os.path.join(REPO, "image"))
        from apt_policy import vendor_policy
        policy = """Package files:
 -1 https://apt.armbian.com trixie/main arm64 Packages
Pinned packages:
linux-dtb-vendor-rk35xx:
  Installed: 26.11.0
  Candidate: 26.11.0
  Version table:
     26.11.6 -1
         -1 https://apt.armbian.com trixie/main arm64 Packages
 *** 26.11.0 990
        100 /var/lib/dpkg/status
"""
        versions = {"linux-dtb-vendor-rk35xx": "26.11.0"}
        self.assertTrue(vendor_policy(policy, "apt.armbian.com", versions))
        for bad in (policy.replace(" -1 https", " 500 https"), policy.replace("26.11.0 990", "26.11.0 100"),
                    policy.replace("Candidate: 26.11.0", "Candidate: 26.11.6"),
                    policy.replace("Package files:\n -1 https://apt.armbian.com trixie/main arm64 Packages", "")):
            self.assertFalse(vendor_policy(bad, "apt.armbian.com", versions))

    def test_userspace_candidate_must_match_the_installed_debian_package(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        from check_rootfs import debian_candidate
        policy = """libgbm1:
  Installed: 26.1.6
  Candidate: 26.1.6
  Version table:
 *** 26.1.6 990
        100 http://deb.debian.org/debian trixie-backports/main arm64 Packages
         -1 https://apt.armbian.com trixie/main arm64 Packages
        100 /var/lib/dpkg/status
     25.0.7 500
        500 http://deb.debian.org/debian trixie/main arm64 Packages
"""
        self.assertTrue(debian_candidate(policy, "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy.replace("-1 https", "500 https"), "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy.replace("100 http:", "-1 http:"), "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy.replace("Candidate: 26", "Candidate: 27"), "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy.replace("deb.debian.org", "apt.armbian.com"), "libgbm1", "26.1.6", True))
        self.assertFalse(debian_candidate(policy, "libgbm1", "26.1.6", False))


def tools(*names):
    return all(shutil.which(n) for n in names)


class DeveloperModeByDefault(unittest.TestCase):
    """The image ships developer mode off and clean, and its boot unit
    turns it on at the console's first boot (no state yet): check_rootfs's
    checks of both, over a pretend root filesystem."""

    UNIT = "/etc/systemd/system/couchmix-devmode-boot.service"

    def setUp(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs
        self.cr = check_rootfs
        self.root = tempfile.mkdtemp(prefix="cm-rootfs-")
        self.addCleanup(shutil.rmtree, self.root)
        self.img = check_rootfs.Image(self.root, os.path.join(self.root, "boot"))
        self.put(self.UNIT, read("system", "devmode", "couchmix-devmode-boot.service"))
        wants = self.img.p("/etc/systemd/system/multi-user.target.wants")
        os.makedirs(wants)
        os.symlink(self.UNIT, os.path.join(wants, "couchmix-devmode-boot.service"))

    def put(self, path, text):
        os.makedirs(os.path.dirname(self.img.p(path)), exist_ok=True)
        with open(self.img.p(path), "w") as f:
            f.write(text)

    def results(self, fn):
        import contextlib
        import io
        del self.cr.results[:]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fn(self.img)
        return self.cr.results, out.getvalue()

    def test_the_repos_unit_passes(self):
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(set(got), {"PASS"}, out)
        self.assertIn("no developer mode state", out)

    def test_revocation_allows_the_user_socket_to_restart_within_its_deadline(self):
        from unittest.mock import patch
        import devmode_boot

        elapsed = 0
        def sleep(seconds):
            nonlocal elapsed
            elapsed += seconds

        class RestartingConsole(devmode_boot.Console):
            def ask(self, message):
                if elapsed < 39:
                    raise RuntimeError("the restarting service has no Unix socket yet")
                return {"devmode": {"on": False}}

        console = RestartingConsole.__new__(RestartingConsole)
        with patch.object(devmode_boot.time, "monotonic", lambda: elapsed), patch.object(devmode_boot.time, "sleep", sleep):
            self.assertEqual(console.wait_dev(lambda state: not state["on"], 60, "off"), {"on": False})

    def test_a_unit_that_only_takes_a_key_fails(self):
        text = read("system", "devmode", "couchmix-devmode-boot.service")
        self.put(self.UNIT, text.replace("ConditionPathExists=|!/var/lib/couchmix-devmode/state.json\n", ""))
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_a_unit_before_the_host_keys_fails(self):
        text = read("system", "devmode", "couchmix-devmode-boot.service")
        self.put(self.UNIT, re.sub(r"^After=.*$", "After=local-fs.target", text, flags=re.M))
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_shipped_clean(self):
        got, out = self.results(self.cr.check_devmode_off)
        self.assertEqual(set(got), {"PASS"}, out)
        for path in ("/var/lib/couchmix-devmode/state.json", "/etc/sudoers.d/couchmix-dev",
                     "/etc/ssh/sshd_config.d/00-couchmix-dev.conf"):
            with self.subTest(path=path):
                self.put(path, "{}\n")
                got, out = self.results(self.cr.check_devmode_off)
                self.assertIn("FAIL", got, out)
                os.remove(self.img.p(path))

    def test_a_unit_after_networkmanager_fails(self):
        text = read("system", "devmode", "couchmix-devmode-boot.service")
        self.put(self.UNIT, re.sub(r"^Before=.*$", "", text, flags=re.M))
        got, out = self.results(self.cr.check_devmode_boot)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_the_boot_partitions_marker(self):
        text = "couchmix-boot 1\nboard=pi5\n"
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(got.count("FAIL"), 1, out)
        self.put("/boot/couchmix-boot.txt", text)
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(set(got), {"PASS"}, out)
        self.put("/boot/couchmix-dev.secret", "0" * 64)
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(got.count("FAIL"), 1, out)
        os.remove(self.img.p("/boot/couchmix-dev.secret"))
        self.put("/boot/couchmix-boot.txt", "couchmix-boot 10\n")
        got, out = self.results(self.cr.check_boot_marker)
        self.assertEqual(got.count("FAIL"), 1, out)

    def test_private_shared_card_and_data_mount(self):
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(got.count("FAIL"), 3, out)
        fstab = ("PARTLABEL=COUCHMIX /boot/couchmix-card vfat defaults,umask=0077 0 2\n"
                 "PARTLABEL=DATA /data ext4 defaults 0 0\n")
        self.put("/etc/fstab", fstab)
        os.makedirs(self.img.p("/boot/couchmix-card"))
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(set(got), {"PASS"}, out)
        self.put("/etc/fstab", fstab.replace(",umask=0077", ""))
        got, out = self.results(self.cr.check_card_mount)
        self.assertEqual(got.count("FAIL"), 1, out)
        card = self.cr.Image(self.root, self.img.p("/boot"), self.img.p("/boot/couchmix-card"))
        self.put("/boot/couchmix-boot.txt", "couchmix-boot 1\n")
        del self.cr.results[:]
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            self.cr.check_boot_marker(card)
        self.assertEqual(self.cr.results.count("FAIL"), 1, "the marker in /boot is no use to a computer")

    def test_nothing_in_the_build_turns_it_on(self):
        assembly = read("image", "assemble.sh")
        self.assertNotIn("state.json", assembly)
        self.assertIn("systemctl disable ssh.service ssh.socket", assembly)


class HardeningAndAudioTest(unittest.TestCase):
    def test_bluetooth_playback_only_and_avrcp_input_ignored(self):
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs

        pkgs = read("console/setup/steps/packages.sh")
        self.assertIn("libspa-0.2-bluetooth", check_rootfs.shell_array(pkgs, "PKGS_CONSOLE"))
        self.assertIn("step_bluetooth_audio", read("image/assemble.sh").splitlines())
        self.assertIn("66-couchmix-bt-avrcp.rules", check_rootfs.UDEV_RULES)
        for board, enabled in (("odin2portal", True), ("pi5", False)):
            with self.subTest(board=board), tempfile.TemporaryDirectory() as tmp:
                # Stage the actual files under a temporary root without chown.
                subprocess.run(["bash", "-euo", "pipefail", "-c", """
                    CM_REPO=$PWD CONSOLE=$PWD/console BOARD=$1 dest=$2
                    say() { :; }
                    install() {
                        [[ $* == "-D -o root -g root -m 644 "* ]]
                        command install -D -m 644 "${@: -2:1}" "$dest${!#}"
                    }
                    source console/setup/steps/devices.sh
                    step_bluetooth_audio
                """, "_", board, tmp], cwd=REPO, check=True)
                wp = Path(tmp, "etc/wireplumber/wireplumber.conf.d")
                audio = (wp / "50-couchmix-bt-audio.conf").read_text()
                for setting in ("bluez5.roles = [ a2dp_source ]", 'bluez5.hfphsp-backend = "none"',
                                "bluez5.enable-hw-volume = false", "bluez5.enable-sbc-xq = false",
                                "bluetooth.autoswitch-to-headset-profile = false",
                                "monitor.bluez.seat-monitoring = disabled", "bluez5.codecs = [ sbc aptx ]"):
                    self.assertIn(setting, audio)
                self.assertNotIn("a2dp_sink", audio)
                disabled = wp / "51-couchmix-bt-disabled.conf"
                self.assertEqual(disabled.exists(), not enabled)
                if not enabled:
                    self.assertIn("hardware.bluetooth = disabled", disabled.read_text())
                rule = Path(tmp, "etc/udev/rules.d/66-couchmix-bt-avrcp.rules").read_text()
                self.assertEqual(rule, read("console/setup/udev/66-couchmix-bt-avrcp.rules"))
                for match in ('SUBSYSTEM=="input"', 'KERNEL=="event*"', 'ATTRS{id/bustype}=="0005"',
                              'ATTRS{name}=="* (AVRCP)"', 'ENV{LIBINPUT_IGNORE_DEVICE}="1"'):
                    self.assertIn(match, rule)

    def test_audio_capture_dropins_and_libpipewire_runtime_kept(self):
        wp = read("console", "setup", "wireplumber", "50-couchmix-no-capture.conf")
        for needle in ("monitor.alsa.rules", "~alsa_input.*",
                       "monitor.bluez.rules", "~bluez_input.*",
                       "Audio/Source", "node.disabled = true"):
            self.assertIn(needle, wp)

        pw_pulse = read("console", "setup", "pipewire", "50-couchmix-no-record.conf")
        for needle in ("pulse.rules", "quirks = [ block-record-stream block-sink-volume block-source-volume ]",
                       '{ pulse.server.type = "~.*" }', '{ pulse.server.type = null }',
                       '{ address = "unix:native" client.access = "restricted" }',
                       "pulse.properties", "pulse.allow-module-loading = false"):
            self.assertIn(needle, pw_pulse)
        for line in pw_pulse.splitlines():
            stripped = line.split("#", 1)[0]
            self.assertNotIn("{ }", stripped)

        devices = read("console", "setup", "steps", "devices.sh")
        self.assertIn("step_no_audio_capture() {", devices)
        self.assertIn("/etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf", devices)
        self.assertIn("/etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf", devices)

        # libpipewire-0.3-0t64 must stay in PKGS_RUNTIME (ld.so load-time dep of libsdl3-0/libopenal1).
        sys.path.insert(0, os.path.join(REPO, "image", "check"))
        import check_rootfs
        pkgs_text = read("console", "setup", "steps", "packages.sh")
        self.assertIn("libpipewire-0.3-0t64", check_rootfs.shell_array(pkgs_text, "PKGS_RUNTIME"))
        # A ")" in a comment doesn't end the array: the GLFW libraries after it count too.
        runtime = check_rootfs.shell_array(pkgs_text, "PKGS_RUNTIME")
        self.assertIn("libgles1", runtime)
        self.assertIn("libgles1", check_rootfs.shell_array(pkgs_text, "PKGS_CONSOLE"))
        self.assertEqual(check_rootfs.shell_array(pkgs_text, "PKGS_BUILD"), ["make", "gcc", "libc6-dev", "libpipewire-0.3-dev"])
        self.assertEqual(check_rootfs.shell_array("A=(\n  x # (y)\n  z\n)\nB=(w)\n", "A"), ["x", "z"])
        check_src = read("image", "check", "check_rootfs.py")
        self.assertIn("50-couchmix-no-capture.conf", check_src)
        self.assertIn("50-couchmix-no-record.conf", check_src)

    def test_udev_and_systemd_quoting_hardening(self):
        devices = read("console", "setup", "steps", "devices.sh")
        self.assertIn("/bin/chgrp -- input '/sys%p/brightness'", devices)
        self.assertIn("/bin/chmod -- g+w '/sys%p/brightness'", devices)
        switch = read("console", "setup", "udev", "63-couchmix-switch-hidraw.rules")
        self.assertIn('SUBSYSTEMS=="hid", KERNELS=="0005:057E:*|0003:057E:*"', switch)
        self.assertIn('OWNER:="root", GROUP:="input", MODE:="0660"', switch)
        hidraw = read("console", "setup", "udev", "72-couchmix-hidraw.rules")
        self.assertIn('TAG-="uaccess"', hidraw)
        self.assertIn('ENV{COUCHMIX_SWITCH_HIDRAW}!="1", OWNER:="root", GROUP:="root", MODE:="0600"', hidraw)

        pads_rule = read("console", "setup", "udev", "71-couchmix-pads.rules")
        self.assertIn("'$attr{phys}'", pads_rule)
        self.assertNotRegex(pads_rule, r'(?<!\')\$attr\{phys\}')

        pad_node = read("console", "setup", "udev", "couchmix-pad-node")
        self.assertIn("case $major in\n  ''|*[!0-9]*)", pad_node)
        self.assertIn("case $minor in\n  ''|*[!0-9]*)", pad_node)

        reboot = read("console", "setup", "systemd", "couchmix-reboot@.service")
        self.assertIn('_ "%i" "%h"', reboot)
        self.assertNotIn("'%i'", reboot)
        # Verify the sh -c snippet treats $1 as data even if it contains quotes/command substitutions.
        m = re.search(r"ExecStart=/bin/sh -c '(.*)' _ \"%i\" \"%h\"$", reboot.replace("\\\n", "\n"), re.S)
        self.assertIsNotNone(m, reboot)
        tmp = tempfile.mkdtemp(prefix="reboot-")
        self.addCleanup(shutil.rmtree, tmp)
        os.makedirs(os.path.join(tmp, ".config", "couchmix"))
        open(os.path.join(tmp, ".config", "couchmix", "reboot-dry-run"), "w").close()
        pwned = os.path.join(tmp, "pwned")
        evil_instance = f"unit'; touch {pwned}; $(touch {pwned})"
        r = subprocess.run(
            ["/bin/sh", "-c", m.group(1), "_", evil_instance, tmp],
            capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(pwned), "metacharacters in %i must not execute")
        with open(os.path.join(tmp, "couchmix", "results", "reboot.log")) as f:
            self.assertIn(evil_instance, f.read())

    @unittest.skipUnless(shutil.which("sh"), "needs sh")
    def test_unclean_boot_reveal_wiring_and_initramfs_root_wait(self):
        getty = read("console", "setup", "boot", "getty-tty1.conf")
        self.assertIn("OnFailure=couchmix-boot-reveal.service", getty)

        reveal_unit = read("system", "updater", "couchmix-boot-reveal.service")
        self.assertIn("ExecStart=/usr/local/libexec/couchmix-updater-root reveal", reveal_unit)
        self.assertNotIn("[Install]", reveal_unit)

        logind_conf = read("system", "updater", "couchmix-boot-logind.conf")
        self.assertIn("NAutoVTs=0", logind_conf)
        self.assertIn("ReserveVT=0", logind_conf)
        self.assertIn("HandlePowerKey=ignore", logind_conf)
        self.assertIn("50-couchmix-no-autovt.conf", read("system", "updater", "install.sh"))

        rules = read("system", "updater", "50-couchmix-updates.rules")
        self.assertIn('unit == "couchmix-boot-reveal.service"', rules)

        reboot = read("console", "setup", "systemd", "couchmix-reboot@.service")
        self.assertIn("systemctl --no-ask-password --no-block start couchmix-boot-reveal.service", reboot)

        local_src = read("image", "initramfs", "local-block", "couchmix-root-wait")
        bottom_src = read("image", "initramfs", "init-bottom", "couchmix-root-wait")
        for rel in ("image/initramfs/local-block/couchmix-root-wait", "image/initramfs/init-bottom/couchmix-root-wait"):
            path = os.path.join(REPO, rel)
            self.assertTrue(os.stat(path).st_mode & 0o111, rel)
            subprocess.run(["sh", "-n", path], check=True)
            out = subprocess.check_output(["sh", path, "prereqs"], text=True)
            self.assertEqual(out.strip(), "")

        tmp = tempfile.mkdtemp(prefix="root-wait-")
        self.addCleanup(shutil.rmtree, tmp)
        run_dir = os.path.join(tmp, "run")
        os.mkdir(run_dir)
        cmdline = os.path.join(tmp, "cmdline")
        tryboot = os.path.join(tmp, "tryboot")
        tty = os.path.join(tmp, "tty1")
        tty_path = Path(tty)
        tty_path.write_text("")

        def patch_script(src, name):
            # Replace kernel device paths with temp paths and relax -c for a regular test file.
            patched = (src.replace("/run/", run_dir + "/")
                          .replace("/proc/cmdline", cmdline)
                          .replace("/proc/device-tree/chosen/bootloader/tryboot", tryboot)
                          .replace("[ -c /dev/tty1 ]", f"[ -e {tty} ]")
                          .replace("/dev/tty1", tty))
            dest = os.path.join(tmp, name)
            Path(dest).write_text(patched)
            os.chmod(dest, 0o755)
            return dest

        local_sh = patch_script(local_src, "local-block")
        bottom_sh = patch_script(bottom_src, "init-bottom")

        # Trial boots (cmdline or Pi tryboot) stay silent even after 10+ iterations.
        Path(cmdline).write_text("root=PARTLABEL=ROOT_B couchmix.trial=1\n")
        for _ in range(12):
            subprocess.run(["sh", local_sh, "PARTLABEL=ROOT_B"], check=True)
        self.assertEqual(tty_path.read_text(), "")

        Path(cmdline).write_text("root=PARTLABEL=ROOT_A quiet\n")
        Path(tryboot).write_bytes(b"\x00\x00\x00\x01")
        for _ in range(12):
            subprocess.run(["sh", local_sh, "PARTLABEL=ROOT_A"], check=True)
        self.assertEqual(tty_path.read_text(), "")

        # Non-trial boot (including Pi tryboot=0): silent for 9s, prints once at 10s, stays single line.
        Path(tryboot).write_bytes(b"\x00\x00\x00\x00")
        for _ in range(9):
            subprocess.run(["sh", local_sh, "PARTLABEL=ROOT_A"], check=True)
        self.assertEqual(tty_path.read_text(), "")
        subprocess.run(["sh", local_sh, "PARTLABEL=ROOT_A"], check=True)
        first = tty_path.read_text()
        self.assertIn("Couchmix: waiting for root device (PARTLABEL=ROOT_A)...", first)
        for _ in range(3):
            subprocess.run(["sh", local_sh, "PARTLABEL=ROOT_A"], check=True)
        self.assertEqual(tty_path.read_text(), first)

        # If root eventually appears, init-bottom clears tty1 and cleans up /run state.
        subprocess.run(["sh", bottom_sh], check=True)
        self.assertEqual(tty_path.read_text(), "\x1b[2J\x1b[H")
        self.assertFalse(os.path.exists(os.path.join(run_dir, "couchmix-root-wait.count")))
        self.assertFalse(os.path.exists(os.path.join(run_dir, "couchmix-root-wait.shown")))

        # If local-block never printed, init-bottom leaves tty1 untouched.
        tty_path.write_text("")
        subprocess.run(["sh", local_sh, "PARTLABEL=ROOT_A"], check=True)
        subprocess.run(["sh", bottom_sh], check=True)
        self.assertEqual(tty_path.read_text(), "")
        self.assertFalse(os.path.exists(os.path.join(run_dir, "couchmix-root-wait.count")))

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_deploy_and_claim_validate_host_arguments(self):
        for script in ("deploy-component.sh", "claim.sh"):
            source = read("console", "setup", script)
            calls = [line for line in source.splitlines() if not line.lstrip().startswith("#")
                     and re.search(r"(?:^|[|(\s])(ssh|rsync) ", line)]
            self.assertTrue(calls, script)
            for line in calls:
                self.assertRegex(line, r"(?:ssh|rsync)(?: [^ ]+)* -- ", f"{script}: {line}")
        for rel in (("console", "setup", "deploy.sh"), ("console", "setup", "claim.sh")):
            r = subprocess.run(
                ["bash", os.path.join(REPO, *rel), "-oProxyCommand=evil"],
                capture_output=True, text=True,
            )
            self.assertEqual(r.returncode, 2, f"{rel}: {r.stdout} {r.stderr}")


class RootfsChecksTest(unittest.TestCase):
    def setUp(self):
        check_dir = os.path.join(REPO, "image", "check")
        if check_dir not in sys.path:
            sys.path.insert(0, check_dir)
        import check_rootfs
        self.cr = check_rootfs
        self.cr.results.clear()
        self.addCleanup(self.cr.results.clear)
        self.tmp = tempfile.mkdtemp(prefix="cm-rootfs-checks-")
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_platform_contract_installed_for_the_selected_board(self):
        from types import SimpleNamespace
        from unittest.mock import patch

        img = self.cr.Image(self.tmp, self.tmp)
        files = self.cr.platform_files("pi5")
        for dest, src, mode in files:
            path = Path(img.p(dest))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(Path(REPO, src).read_bytes())
            path.chmod(mode)
        profile = Path(img.p("/etc/couchmix/device.json"))
        real_lstat = Path.lstat

        def root_stat(path):
            st = real_lstat(path)
            return SimpleNamespace(st_mode=st.st_mode, st_uid=0, st_gid=0, st_size=st.st_size)

        with patch.object(Path, "lstat", root_stat), patch.object(self.cr, "check") as check:
            self.cr.check_root_files(img, REPO, files)
            self.assertEqual(check.call_count, len(files))
            self.assertTrue(all(call.args[1] for call in check.call_args_list))

            def assert_rejected():
                check.reset_mock()
                self.cr.check_root_files(img, REPO, files)
                failed = [call.args[0] for call in check.call_args_list if not call.args[1]]
                self.assertEqual(len(failed), 1)
                self.assertIn("/etc/couchmix/device.json", failed[0])

            profile.write_bytes(Path(REPO, "image/boards/rock5c/device.json").read_bytes())
            assert_rejected()
            profile.unlink()
            profile.symlink_to(Path(REPO, "image/boards/pi5/device.json"))
            assert_rejected()
            profile.unlink()
            assert_rejected()

    def _run_check_packages(self, extra_pkgs=()):
        import contextlib
        import io

        case_dir = tempfile.mkdtemp(dir=self.tmp)
        root = os.path.join(case_dir, "root")
        boot = os.path.join(root, "boot")
        os.makedirs(os.path.join(root, "var", "lib", "dpkg"), exist_ok=True)
        os.makedirs(boot, exist_ok=True)

        steps = read("console", "setup", "steps", "packages.sh")
        pkgs = list(self.cr.shell_array(steps, "PKGS_CONSOLE"))
        pkgs += [l.strip() for l in read("launcher", "packages.txt").splitlines()
                 if l.strip() and not l.startswith("#")]
        pkgs += ["openssh-server", "sudo", "iw", "avahi-daemon", "polkitd", "tzdata", "wireless-regdb"]
        pkgs += list(extra_pkgs)

        status_path = os.path.join(root, "var", "lib", "dpkg", "status")
        with open(status_path, "w") as f:
            for p in dict.fromkeys(pkgs):
                f.write(f"Package: {p}\nStatus: install ok installed\nVersion: 1.0\n\n")

        img = self.cr.Image(root, boot)
        self.cr.results.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.cr.check_packages(img, REPO, "rpi")
        return list(self.cr.results), out.getvalue()

    def test_factory_excludes_build_toolchain_and_vendor_onboarding(self):
        got, out = self._run_check_packages()
        self.assertNotIn("FAIL", got, out)
        got, out = self._run_check_packages(("linux-headers-rpi-2712", "libc6-dev", "raspberrypi-sys-mods"))
        self.assertEqual(got.count("FAIL"), 3, out)

    def test_game_network_checks_builtins_and_shipped_modules_per_kernel(self):
        from contextlib import redirect_stdout
        from io import StringIO
        root = Path(self.tmp)
        conf = root / "etc/modules-load.d/couchmix-network.conf"
        conf.parent.mkdir(parents=True)
        required = "tun nf_tables nf_conntrack nft_ct nf_conncount nft_connlimit".split()
        conf.write_text("\n".join(required))
        (root / "boot").mkdir()
        for version in ("board-a", "board-b"):
            tree = root / "usr/lib/modules" / version / "kernel"
            tree.mkdir(parents=True)
            (root / "boot" / f"config-{version}").write_text("CONFIG_NF_TABLES_INET=y\nCONFIG_NF_CONNTRACK_MARK=y\n")
            (tree.parent / "modules.builtin").write_text("kernel/drivers/net/tun.ko\n")
            for name in required[1:]:
                (tree / f"{name}.ko.xz").touch()
        img = self.cr.Image(self.tmp, self.tmp)
        with redirect_stdout(StringIO()):
            self.cr.check_game_network(img)
        self.assertNotIn("FAIL", self.cr.results)
        # One bootable kernel missing the cap must fail even if its sibling ships it.
        (tree / "nft_connlimit.ko.xz").unlink()
        with redirect_stdout(StringIO()):
            self.cr.check_game_network(img)
        self.assertEqual(self.cr.results.count("FAIL"), 1)


    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_check_rootfs_revision_extraction(self):
        script = read("image", "check-rootfs.sh")
        m = re.search(r"^rev=\n.*?^fi$", script, re.M | re.S)
        self.assertIsNotNone(m, "revision extraction block in image/check-rootfs.sh")
        block = m.group(0)

        cases = [
            ("couchmix-launcher-pi5-20261204-2e4fff53fd09", "2e4fff53fd09", True),
            ("couchmix-launcher-pi5-20261204-v0.1.0-13-g2e4fff53fd09", "v0.1.0-13-g2e4fff53fd09", True),
            ("couchmix-launcher-rock5c-20261204-v0.2.0", "v0.2.0", True),
            ("couchmix-launcher-rock5c-20261204-v0.2.0-rc.1", "v0.2.0-rc.1", True),
            ("couchmix-launcher-unknown-20261204-v0.2.0", "", False),
            ("couchmix-launcher-pi5-20261204-v0.2.0-dirty", "v0.2.0-dirty", False),
        ]
        for name, expected_rev, expect_git_files in cases:
            with self.subTest(name=name):
                out_dir = tempfile.mkdtemp(dir=self.tmp)
                bash_src = (
                    f'REPO="{REPO}"\n'
                    f'DIR="{out_dir}"\n'
                    f'NAME="{name}"\n'
                    'git() {\n'
                    '  case "$1" in\n'
                    '    cat-file) return 0 ;;\n'
                    '    ls-tree) printf "%s\\n" "$4" ;;\n'
                    '  esac\n'
                    '}\n'
                    + block
                    + '\nprintf "REV=%s\\n" "$rev"\n'
                )
                r = subprocess.run(["bash", "-c", bash_src], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn(f"REV={expected_rev}\n", r.stdout)
                git_files = os.path.join(out_dir, f"{name}.git-files.txt")
                if expect_git_files:
                    self.assertTrue(os.path.isfile(git_files), r.stdout)
                    with open(git_files) as f:
                        self.assertEqual(f.read().strip(), expected_rev)
                    self.assertNotIn("isn't a commit here", r.stdout)
                else:
                    self.assertFalse(os.path.exists(git_files), r.stdout)
                    self.assertIn("isn't a commit here", r.stdout)


if __name__ == "__main__":
    unittest.main()
