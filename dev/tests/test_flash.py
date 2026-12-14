"""The flash CLI with fake USB devices and media, including failure/interrupt paths.

Image decompression, preflight, confirmations, credential lifecycle, temporary
files and the native command lines run as in the packaged CLI. test_fat covers
the on-disk FAT format independently with mkfs.fat, mtools and fsck.fat.
"""
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from dataclasses import replace
import hashlib
import io
import json
import lzma
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from test_find import cd, ed_key
from cli_common import Fail
from kit import card, fat, flash, flash_host, flash_image

PSK = "mock-private-PSK-572823"
PUBLIC = ed_key("flash-test", "developer")


class FlashCommand(unittest.TestCase):
    def setUp(self):
        stack = self.stack = ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(mock.patch.dict(os.environ, {
            "XDG_CONFIG_HOME": str(self.home / "config"),
            "XDG_CACHE_HOME": str(self.home / "cache"),
            "LOCALAPPDATA": str(self.home / "cache"),
        }))
        if hasattr(os, "geteuid"):
            stack.enter_context(mock.patch.object(os, "geteuid", return_value=1001))
        self.out = stack.enter_context(redirect_stdout(io.StringIO()))
        self.err = stack.enter_context(redirect_stderr(io.StringIO()))
        self.stdin = self.replace(flash.sys, "stdin", io.StringIO(PSK + "\n"))
        self.key = self.stub(cd, "card_key", return_value=(PUBLIC, str(self.home / "private-key")))
        self.identify = self.stub(fat, "locate", side_effect=self.locate)
        self.patch_fat = self.stub(fat, "patch", side_effect=self.patch_slice)
        self.events, self.native_argv, self.payloads, self.written = [], [], [], []
        self.temp_paths = set()
        self.disk = flash_host.Disk("/dev/test-reader", 8192, "Test reader", "attach-3", "port-3", True)
        self.attached = self.stub(flash_host, "recovery_devices", return_value=[])
        self.disks = self.stub(flash_host, "list_disks", return_value=[self.disk])
        self.wait_disk = self.stub(flash_host, "wait_pi_disk", side_effect=self.wait_pi)
        self.disk_writer = self.stub(flash_host, "write_disk", side_effect=self.write_disk)
        self.tools = SimpleNamespace(executable=self.home / "native-flasher", payload=self.home / "firmware")
        self.resolve_tools = self.stub(flash.flash_tools, "resolve", return_value=self.tools)
        self.driver = self.stub(flash.flash_tools, "ensure_windows_driver")
        self.stub(flash, "private_windows_stage")
        self.native = self.stub(flash.subprocess, "run", side_effect=self.run_tool)
        self.loader = False
        self.rock_label = "Maskrom"
        self.reboot_error = False
        self.flash_sectors = 16
        self.rock_media = bytearray()
        self.corrupt_readback = False

    def replace(self, target, name, value):
        return self.stack.enter_context(mock.patch.object(target, name, value))

    def stub(self, target, name, **kw):
        return self.stack.enter_context(mock.patch.object(target, name, **kw))

    def make_image(self, board="pi5", compressed=True):
        # The slice has two sectors between sentinels. Losing either sentinel
        # would catch an offset/length mistake in the streaming writer.
        self.part = fat.Partition(board, 1, 2)
        self.stock = board.encode().ljust(512, b"\0") + b"stock".ljust(1024, b"\0") + b"tail".ljust(512, b"\0")
        path = self.home / (f"couchmix-launcher-{board}-test.img" + (".xz" if compressed else ""))
        path.write_bytes(lzma.compress(self.stock) if compressed else self.stock)
        self.image = path
        return path

    def locate(self, source, size):
        self.assertEqual(size, len(self.stock))
        source.seek(0)
        self.assertEqual(source.read(512).rstrip(b"\0"), self.part.board.encode())
        self.events.append("preflight")
        return self.part

    def patch_slice(self, stream, part, files, *, slice_only):
        self.assertTrue(slice_only)
        self.assertEqual(part, self.part)
        self.assertEqual(card.pending()[0]["secret"].encode() + b"\n", files[card.SECRET])
        self.assertEqual(files[card.PUB], (PUBLIC + "\n").encode())
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(os.fstat(stream.fileno()).st_mode), 0o600)
        stream.seek(0)
        self.assertEqual(stream.read(), self.stock[part.offset:part.offset + part.size])
        stream.seek(0)
        stream.write(b"".join(files.values()).ljust(part.size, b"\0"))
        self.temp_paths.add(Path(stream.name))
        self.payloads.append(dict(files))
        self.events.append("patch")

    def run_cli(self, *flags):
        return cd.main(["flash", *map(str, flags)])

    def test_repair_rejects_wrong_local_bundle_before_recovery(self):
        self.fail_cli("--repair", "--board", "opi5b", "--image",
                      "couchmix-ota-rock5c-v1.2.3.tar.zst", "--yes", text="board mismatch")
        self.attached.assert_not_called()
        self.native.assert_not_called()

    def test_repair_cli_selects_local_candidate_and_scoped_writer(self):
        from kit import repair
        candidate = self.home / "couchmix-ota-pi5-v1.2.3.tar.zst"
        signers = self.home / "update-signers"
        images = {"ROOT_A": self.home / "root.img"}
        sizes = {name: 4096 for name in repair.labels("pi5")}
        with mock.patch.object(repair.shutil, "which", return_value="ssh-keygen"), \
                mock.patch.object(repair, "preflight_disk", return_value=sizes), \
                mock.patch.object(repair, "repair_assets", return_value=nullcontext(("v1.2.3", images))) as verified, \
                mock.patch.object(flash_host, "repair_disk") as writer:
            self.assertEqual(self.run_cli("--repair", "--device", self.disk.path, "--image", candidate,
                                          "--version", "v1.2.3", "--repair-signers", signers, "--yes"), 0)
            self.assertEqual(verified.call_args.args, ("pi5", "v1.2.3", sizes))
            self.assertEqual(verified.call_args.kwargs, {"local": str(candidate), "signers": str(signers)})
            writer.assert_called_once_with(self.disk, "pi5", "1.2.3", images)
            self.disk_writer.assert_not_called()
            self.key.assert_not_called()
            self.fail_cli("--repair-signers", signers, text="requires --repair and a local --image")
            self.fail_cli("--repair", "--repair-signers", signers, text="requires a local repair bundle")

    def fail_cli(self, *flags, text, code=1):
        with self.assertRaises(SystemExit) as caught:
            self.run_cli(*flags)
        self.assertEqual(caught.exception.code, code)
        if text:
            self.assertIn(text, self.err.getvalue())

    def board(self, name):
        self.plugged = flash_host.Recovery(name, "port-3", True)
        self.attached.return_value = [self.plugged]

    def wait_pi(self, before, *, location):
        self.assertEqual(before, self.disks.return_value)
        self.assertEqual(location, self.plugged.location)
        self.events.append("enumerated")
        return self.disk

    def write_disk(self, disk, chunks, total):
        self.assertEqual(self.disk, disk)
        written = b"".join(chunks)
        self.assertEqual(len(written), total)
        self.written.append(written)
        self.events.append("disk write")

    def run_tool(self, argv, **kwargs):
        self.native_argv.append(argv)
        args = argv[1:]
        self.assertEqual(argv[0], str(self.tools.executable))
        output = ""
        op = args[0]
        self.events.append(op)
        if op == "ld":
            output = f"DevNo=1 Vid=0x2207,Pid=0x350b,LocationID=12a {self.rock_label}\n"
        elif op == "td":
            if not self.loader:
                return subprocess.CompletedProcess(argv, 1, b"Test Device failed!")
        elif op in ("db", "-d"):
            self.assertEqual(args[1:], [str(self.tools.payload)])
            self.loader = True
        elif op == "cs":
            self.assertEqual(args, ["cs", "1"])
        elif op == "rfi":
            output = f"Flash Info:\n Flash Size: {self.flash_sectors} Sectors\n"
        elif op == "wl":
            path = Path(args[2])
            self.temp_paths.add(path)
            lba = int(args[1])
            data = path.read_bytes()
            if lba == 0:
                self.assertEqual(data, self.stock)
                self.rock_media[:] = data
            else:
                self.assertEqual((lba, len(data)), (self.part.start_lba, self.part.size))
                self.rock_media[lba * 512:lba * 512 + len(data)] = data
        elif op == "rl":
            lba, count = map(int, args[1:3])
            self.assertEqual((lba, count), (self.part.start_lba, self.part.size_lba))
            dest = Path(args[3])
            self.temp_paths.add(dest)
            dest.write_bytes(bytes(count * 512) if self.corrupt_readback else self.rock_media[lba * 512:(lba + count) * 512])
        else:
            self.assertEqual(op, "rd")
            if self.reboot_error:
                return subprocess.CompletedProcess(argv, 1, b"", b"USB reset lost its reply")
        return subprocess.CompletedProcess(argv, 0, output.encode())

    def check_no_secrets_disclosed(self):
        text = self.out.getvalue() + self.err.getvalue() + repr(self.native_argv)
        self.assertNotIn(PSK, text)
        for payload in self.payloads:
            self.assertNotIn(payload[card.SECRET].strip().decode(), text)
        self.assertFalse(any(path.exists() for path in self.temp_paths))

    def test_pi_bootstrap_prepare_and_stream(self):
        self.board("pi5")
        self.disks.return_value = [replace(self.disk, path="/dev/already-attached")]
        image = self.make_image()
        self.assertEqual(self.run_cli("--image", image, "--wifi", "lab", "--wifi-psk-stdin",
                                      "--wifi-hidden", "--system", "--yes"), 0)
        self.assertEqual(self.events, ["preflight", "-d", "enumerated", "patch", "disk write"])
        files, = self.payloads
        self.assertEqual(set(files), {card.PUB, card.SECRET, card.WIFI, card.SYSTEM})
        self.assertEqual(json.loads(files[card.WIFI]), {"ssid": "lab", "psk": PSK, "hidden": True})
        self.assertEqual(files[card.SYSTEM], b"")
        self.assertEqual(self.written[0], self.stock[:512] + b"".join(files.values()).ljust(1024, b"\0") + self.stock[-512:])
        self.assertEqual(lzma.decompress(image.read_bytes()), self.stock)
        self.assertIn(self.disk.path, self.out.getvalue())
        self.assertNotIn("without warranty", self.out.getvalue())
        self.check_no_secrets_disclosed()

    def test_explicit_orange_pi_uses_shared_loader(self):
        self.board("rk3588")
        self.assertEqual(self.run_cli("--image", self.make_image("opi5b"), "--board", "opi5b", "--yes"), 0)
        self.assertIn("wl", self.events)

    def test_rock_emmc_loader_reads_back_before_reboot(self):
        self.board("rk3588")
        self.assertEqual(self.run_cli("--image", self.make_image("rock5c"), "--board", "rock5c", "--yes"), 0)
        self.assertEqual([e for e in self.events if e != "ld"],
                         ["preflight", "td", "db", "td", "cs", "rfi", "patch", "td", "cs", "wl",
                          "td", "cs", "wl", "td", "rl", "td", "rd"])
        files, = self.payloads
        self.assertEqual(set(files), {card.PUB, card.SECRET})
        self.assertEqual(self.rock_media, self.stock[:512] + b"".join(files.values()).ljust(1024, b"\0") + self.stock[-512:])
        self.assertEqual(len(card.pending()), 1)
        self.assertIn("without warranty", self.out.getvalue())
        self.assertIn("at your own risk", self.out.getvalue())
        self.disk_writer.assert_not_called()
        self.check_no_secrets_disclosed()

    def test_rock_reuses_running_loader_and_keeps_pairing_when_reset_loses_reply(self):
        self.board("rk3588")
        self.loader = True
        self.rock_label = "Loader"
        self.reboot_error = True
        self.assertEqual(self.run_cli("--image", self.make_image("rock5c"), "--board", "rock5c", "--yes"), 0)
        self.assertNotIn("db", self.events)
        self.assertEqual(self.events[-1], "rd")
        self.assertEqual(card.pending()[0]["secret"].encode() + b"\n", self.payloads[0][card.SECRET])
        self.assertIn("power-cycle", self.err.getvalue())
        self.assertIn("USB reset lost its reply", self.err.getvalue())
        self.check_no_secrets_disclosed()

    def test_rock_waits_for_reenumeration_and_refuses_a_different_port(self):
        self.board("rk3588")
        scans = iter([flash_host.DiscoveryPending("no port yet"), [], [replace(self.plugged, location="port-4")]])

        def recovery_devices():
            if not self.loader:
                return [self.plugged]
            scan = next(scans)
            if isinstance(scan, Exception):
                raise scan
            return scan

        self.attached.side_effect = recovery_devices
        with mock.patch.object(flash.time, "sleep"):
            self.fail_cli("--image", self.make_image("rock5c"), "--board", "rock5c", "--yes",
                          text="USB target changed")
        self.assertNotIn("cs", self.events)
        self.assertNotIn("wl", self.events)
        self.key.assert_not_called()

    def test_rock_empty_emmc_and_readback_mismatch(self):
        self.board("rk3588")
        image = self.make_image("rock5c", compressed=False)
        flags = ["--image", image, "--board", "rock5c", "--yes"]
        self.flash_sectors = 0
        self.fail_cli(*flags, text="eMMC")
        self.assertNotIn("wl", self.events)
        self.key.assert_not_called()
        self.flash_sectors = 16
        self.corrupt_readback = True
        self.loader = False
        self.fail_cli(*flags, text="read-back differs")
        self.assertNotIn("rd", self.events)
        self.assertEqual(card.pending(), [])
        self.check_no_secrets_disclosed()

    def test_external_drive_stock_image_without_provisioning(self):
        image = self.make_image(compressed=False)
        self.assertEqual(self.run_cli("--image", image, "--device", self.disk.path, "--no-prepare", "--yes"), 0)
        self.assertEqual(self.written, [self.stock])
        self.key.assert_not_called()
        self.resolve_tools.assert_not_called()
        self.patch_fat.assert_not_called()
        self.assertEqual(card.pending(), [])

    def test_invalid_flag_combinations_rejected_before_discovery(self):
        for options in (["--no-prepare", "--system"], ["--no-prepare", "--wifi", "home"],
                        ["--no-prepare", "--wifi-psk-stdin"], ["--wifi-hidden"]):
            with self.subTest(options=options):
                self.fail_cli(*options, text="--")
        self.attached.assert_not_called()
        self.key.assert_not_called()

    def test_script_confirmation_and_internal_drive_refusal(self):
        image = self.make_image()
        self.fail_cli("--device", self.disk.path, "--image", image, text="--yes")
        self.identify.assert_not_called()
        self.disks.assert_not_called()
        self.key.assert_not_called()
        self.fail_cli("--device", "/dev/system-disk", "--image", image, "--yes", text="external whole disk")
        self.patch_fat.assert_not_called()
        self.disk_writer.assert_not_called()

    def test_multiple_recovery_boards_and_rock_identity(self):
        self.board("rk3588")
        self.attached.return_value += [replace(self.plugged, location="port-4")]
        self.fail_cli("--board", "rock5c", "--yes", text="one recovery board")
        self.attached.return_value.pop()
        self.fail_cli("--yes", text="--board rock5c")
        self.native.assert_not_called()

    def test_local_filename_disagrees_with_board_marker_on_external_disk(self):
        image = self.make_image("rock5c").rename(self.home / "couchmix-launcher-opi5b-test.img.xz")
        self.fail_cli("--device", self.disk.path, "--image", image, "--yes", text="board mismatch")
        self.disk_writer.assert_not_called()

    def test_board_mismatch_sector_size_and_storage_too_small(self):
        image = self.make_image()
        self.board("rk3588")
        self.fail_cli("--image", image, "--board", "rock5c", "--yes", text="board mismatch")
        self.disks.return_value = [replace(self.disk, size=512)]
        self.fail_cli("--device", self.disk.path, "--image", image, "--yes", text="exceeds target capacity")
        self.board("pi5")
        self.disk = replace(self.disk, sector=4096)
        self.fail_cli("--image", image, "--yes", text="512-byte")
        self.key.assert_not_called()
        self.disk_writer.assert_not_called()
        self.patch_fat.assert_not_called()

    def test_interactive_board_prompt_handles_eof_and_uppercase(self):
        image = self.make_image("pi5")
        cached = self.home / hashlib.sha256(image.read_bytes()).hexdigest() / image.name
        cached.parent.mkdir()
        cached.write_bytes(image.read_bytes())
        tty = mock.Mock(isatty=mock.Mock(return_value=True))
        with (mock.patch.object(flash.sys, "stdin", tty),
              mock.patch.object(flash.flash_image, "resolve", return_value=cached),
              mock.patch("builtins.input", side_effect=EOFError)):
            self.fail_cli("--device", self.disk.path, text="specify --board")
        with (mock.patch.object(flash.sys, "stdin", tty),
              mock.patch.object(flash.flash_image, "resolve", return_value=cached),
              mock.patch("builtins.input", side_effect=["PI5", "y"])):
            self.assertEqual(self.run_cli("--device", self.disk.path, "--no-prepare"), 0)

    def test_bad_image_rejected_before_usb_bootstrap_or_write(self):
        self.board("pi5")
        image = self.make_image()
        image.with_suffix(".xz.sha256").write_text("0" * 64 + "  " + image.name + "\n")
        self.fail_cli("--image", image, "--yes", text="SHA-256 mismatch")
        image.with_suffix(".xz.sha256").unlink()
        image.write_bytes(image.read_bytes()[:-6])
        self.fail_cli("--image", image, "--yes", text="decompress")
        self.native.assert_not_called()
        self.key.assert_not_called()
        self.disk_writer.assert_not_called()

    def test_interrupt_rolls_back_card_and_zeroes_private_slice(self):
        image = self.make_image()
        self.disk_writer.side_effect = KeyboardInterrupt
        scrubbed = {}
        unlink = Path.unlink

        def inspect(path, *args, **kwargs):
            if path.name == "card.img":
                scrubbed[path] = path.read_bytes()
            return unlink(path, *args, **kwargs)

        with mock.patch.object(Path, "unlink", inspect):
            self.fail_cli("--image", image, "--device", self.disk.path, "--yes", "--wifi", "lab",
                          "--wifi-psk-stdin", text=None, code=130)
        self.assertEqual(list(scrubbed.values()), [bytes(self.part.size)])
        self.assertEqual(card.pending(), [])
        self.check_no_secrets_disclosed()

    def test_same_size_image_edit_after_confirmation_prevents_write(self):
        image = self.make_image(compressed=False)
        image.with_suffix(".img.sha256").write_text(hashlib.sha256(self.stock).hexdigest() + "\n")
        trigger = flash.confirm

        def edit_after_confirm(*args):
            trigger(*args)
            with image.open("r+b") as changed:
                changed.seek(-4, os.SEEK_END)
                changed.write(b"EDIT")
            # Coarse timestamp filesystems may round away adjacent writes.
            old = image.stat()
            os.utime(image, ns=(old.st_atime_ns, old.st_mtime_ns + 2000000000))

        with mock.patch.object(flash, "confirm", side_effect=edit_after_confirm), self.assertRaises(SystemExit) as result:
            self.run_cli("--device", self.disk.path, "--image", image, "--no-prepare", "--yes")
        self.assertEqual(result.exception.code, 1)
        self.assertIn("changed", self.err.getvalue())
        self.disk_writer.assert_not_called()

    def test_prerelease_flag_conflicts_with_image_and_forwards_to_resolve(self):
        image = self.make_image("pi5")
        with self.assertRaises(SystemExit) as result:
            self.run_cli("--device", self.disk.path, "--image", image, "--prerelease", "--no-prepare", "--yes")
        self.assertEqual(result.exception.code, 1)
        self.assertIn("--prerelease cannot be combined with --image", self.err.getvalue())
        self.disk_writer.assert_not_called()

        cached_dir = image.parent / hashlib.sha256(image.read_bytes()).hexdigest()
        cached_dir.mkdir()
        cached_image = cached_dir / image.name
        cached_image.write_bytes(image.read_bytes())
        with mock.patch.object(flash_image, "resolve", return_value=cached_image) as resolve:
            self.assertEqual(self.run_cli("--device", self.disk.path, "--board", "pi5", "--prerelease", "--no-prepare", "--yes"), 0)
        resolve.assert_called_once_with(None, "pi5", prerelease=True)

    def test_choose_target_skips_usb_recovery_instructions_when_picking_card_reader(self):
        image = self.make_image("rock5c")
        self.replace(flash.sys.stdin, "isatty", lambda: True)
        with mock.patch("builtins.input", side_effect=["1", "y"]):
            self.assertEqual(self.run_cli("--board", "rock5c", "--image", image, "--no-prepare"), 0)
        out = self.out.getvalue()
        self.assertIn("Choose a card reader / enclosure", out)
        self.assertNotIn("Orange Pi 5B", out)
        self.assertNotIn("Pi 5:", out)
        self.assertNotIn("MaskROM", out)

    def test_choose_target_shows_only_selected_board_recovery_hint(self):
        args = SimpleNamespace(device=None, board="rock5c", yes=True)
        with self.assertRaisesRegex(Fail, "no recovery board found"):
            flash.choose_target(args, timeout=0)
        out = self.out.getvalue()
        self.assertIn("ROCK 5C:", out)
        self.assertNotIn("Pi 5:", out)
        self.assertNotIn("Orange Pi 5B:", out)

    def test_opi6_image_uses_disk_even_with_recovery_board_attached(self):
        self.board("rk3588")
        self.replace(flash.sys.stdin, "isatty", lambda: True)
        with mock.patch("builtins.input", side_effect=["1", "y"]):
            self.assertEqual(self.run_cli("--image", self.make_image("opi6"), "--system"), 0)
        self.attached.assert_not_called()
        self.resolve_tools.assert_not_called()
        self.native.assert_not_called()
        self.disk_writer.assert_called_once()
        self.assertIn(card.SYSTEM, self.payloads[0])
        self.assertNotIn("MaskROM", self.out.getvalue())

    def test_opi6_requires_disk_and_rejects_fastboot_flags_and_wrong_images(self):
        self.fail_cli("--board", "opi6", "--yes", text="--device PATH")
        self.fail_cli("--board", "opi6", "--keep-data", "--yes", text="only supported for Fastboot")
        self.fail_cli("--board", "opi6", "--device", self.disk.path, "--image",
                      self.make_image("opi5b"), "--yes", text="board mismatch")
        self.attached.assert_not_called()
        self.disk_writer.assert_not_called()

    def test_choose_target_x86_never_waits_for_arm_usb_recovery(self):
        self.disks.return_value = []
        args = SimpleNamespace(device=None, board="x86_64", yes=True)
        with self.assertRaisesRegex(Fail, "no removable USB drive found"):
            flash.choose_target(args, timeout=10)
        self.assertEqual(self.out.getvalue(), "")

    def test_xz_uncompressed_size_and_workspace_staging_fallback(self):
        single = self.home / "single.img.xz"
        single.write_bytes(lzma.compress(b"A" * 4096))
        self.assertEqual(flash.xz_uncompressed_size(single), 4096)
        multi = self.home / "multi.img.xz"
        multi.write_bytes(lzma.compress(b"A" * 2048) + b"\x00\x00\x00\x00" + lzma.compress(b"B" * 3072))
        self.assertEqual(flash.xz_uncompressed_size(multi), 5120)
        bad = self.home / "bad.img.xz"
        bad.write_bytes(b"not-xz-data")
        self.assertIsNone(flash.xz_uncompressed_size(bad))

        tiny = self.home / "tiny-tmp"
        tiny.mkdir()
        cache_dir = self.home / "cache" / "couchmix" / "flash"

        def fake_usage(path):
            p = Path(path)
            if p == tiny or p == Path(tempfile.gettempdir()):
                return SimpleNamespace(free=1024)
            return SimpleNamespace(free=16 * flash.GIB)

        with mock.patch.dict(os.environ, {"TMPDIR": str(tiny)}), \
             mock.patch.object(flash.shutil, "disk_usage", side_effect=fake_usage):
            with flash.flash_workspace(9 * flash.GIB) as work:
                self.assertEqual(work.parent, cache_dir)
                self.assertTrue(work.is_dir())

        with mock.patch.object(flash.shutil, "disk_usage", return_value=SimpleNamespace(free=1024)):
            with self.assertRaisesRegex(Fail, "free staging space.*TMPDIR"):
                with flash.flash_workspace(9 * flash.GIB):
                    pass


class ReleasedImages(unittest.TestCase):
    def test_board_release_selection_pinned_hash_and_cache(self):
        name = "couchmix-launcher-pi5-test.img.xz"
        data = lzma.compress(b"pi release")
        digest = hashlib.sha256(data).hexdigest()
        release = {"tag_name": "images-1", "assets": [{"name": name, "digest": "sha256:" + digest},
                                                       {"name": name + ".sha256"}]}
        requested = []
        corrupt = False

        def fetch(url):
            requested.append(url)
            if "api.github.com" in url:
                return io.BytesIO(json.dumps([{"tag_name": "devkit", "assets": []}, release]).encode())
            if url.endswith(".sha256"):
                return io.BytesIO((digest + "  " + name + "\n").encode())
            return io.BytesIO(b"damaged download" if corrupt else data)

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(flash_image, "cache_dir", return_value=Path(tmp)), \
                mock.patch.object(flash_image, "_release_stream", side_effect=fetch), redirect_stdout(io.StringIO()):
            corrupt = True
            with self.assertRaisesRegex(Fail, "SHA-256 mismatch"):
                flash_image.resolve(None, "pi5")
            self.assertEqual(list(Path(tmp).rglob(name)), [])
            corrupt = False
            cached = flash_image.resolve(None, "pi5")
            self.assertEqual(cached.read_bytes(), data)
            requests_before = len(requested)
            self.assertEqual(flash_image.resolve(None, "pi5"), cached)
            self.assertFalse(any(url.endswith(".img.xz") for url in requested[requests_before:]))
            with self.assertRaisesRegex(Fail, "--image PATH"):
                flash_image.resolve(None, "rock5c")
            release["assets"][0]["digest"] = "sha256:" + "a" * 64
            with self.assertRaisesRegex(Fail, "SHA-256 disagree"):
                flash_image.resolve(None, "pi5")
