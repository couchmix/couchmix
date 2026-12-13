import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import flash_host, repair
from updater import artifacts, slots


class SlotDeltaTests(unittest.TestCase):
    def test_round_trip_and_invalid_extents(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            old = bytes(slots.CHUNK + 8192)
            new = b"A" * 4096 + old[4096:-4096] + b"B" * 4096
            base, candidate = work / "a", work / "b"
            base.write_bytes(old)
            candidate.write_bytes(new)
            delta = work / "delta"
            slots.encode_delta(base, candidate, delta)
            self.assertLess(delta.stat().st_size, 10000)
            slots.apply_delta(base, delta, work / "result")
            self.assertEqual((work / "result").read_bytes(), new)
            valid = delta.read_bytes()
            for invalid in (valid[:-1], valid + b"x", bytes(16),
                            slots.HEADER.pack(slots.MAGIC, len(old)) + slots.RECORD.pack(len(old), 512) + bytes(512)):
                with self.assertRaises(ValueError):
                    slots.patch_stream(io.BytesIO(old), io.BytesIO(invalid), len(old))


@unittest.skipUnless(shutil.which("ssh-keygen") and shutil.which("zstd"), "needs OpenSSH and zstd")
class SignedRepairTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        key = self.root / "release"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)
        (self.root / "update-signers").write_text(f"{artifacts.SIGNER} {key.with_suffix('.pub').read_text()}")
        patch = mock.patch.object(repair.importlib.resources, "files", return_value=self.root)
        cache = mock.patch.object(repair, "cache_root", return_value=self.root / "cache")
        cache.start()
        self.addCleanup(cache.stop)
        patch.start()
        self.addCleanup(patch.stop)

    def release(self, board, tag):
        prefix = f"couchmix-ota-{board}-{tag}"
        tar = self.root / "slots.tar"
        with tarfile.open(tar, "w") as archive:
            for group in ["rootfs"] + (["boot"] if board == "pi5" else []):
                new, base, delta = (self.root / (group + ext) for ext in ("-b.img", ".img", "-b.delta"))
                base.write_bytes(f"{group} points at ROOT_A".encode().ljust(4096, b"0"))
                new.write_bytes(f"{group} points at ROOT_B".encode().ljust(4096, b"0"))
                slots.encode_delta(base, new, delta)
                archive.add(base, base.name)
                archive.add(delta, delta.name)
        bundle = subprocess.check_output(["zstd", "-qc", tar])
        manifest = {"schema": 1, "board": board, "tag": tag, "version": tag[1:], "channel": "stable",
                    "asset": prefix + ".tar.zst", "revision": "a" * 40,
                    "size": len(bundle), "sha256": hashlib.sha256(bundle).hexdigest()}
        raw = self.root / (prefix + "-manifest.json")
        raw.write_text(json.dumps(manifest))
        subprocess.run(["ssh-keygen", "-Y", "sign", "-q", "-f", self.root / "release", "-n", artifacts.NAMESPACE, raw], check=True)
        return {raw.name: raw.read_bytes(), raw.name + ".sig": (self.root / (raw.name + ".sig")).read_bytes(),
                manifest["asset"]: bundle}

    def resolve(self, files, board, tag, *, latest=False):
        def fetch(url):
            if "/releases?" in url:
                assets = [{"name": n} for n in files]
                return io.BytesIO(json.dumps([{"tag_name": "images-snapshot", "prerelease": True, "assets": assets},
                                              {"tag_name": tag, "prerelease": False, "assets": assets}]).encode())
            return io.BytesIO(files[url.rsplit("/", 1)[-1]])
        sizes = {label: 4096 for label in repair.labels(board)}
        with mock.patch.object(repair, "_release_stream", fetch), \
                repair.repair_assets(board, None if latest else tag, sizes) as (resolved, images):
            self.assertEqual(resolved, tag)
            self.assertEqual(set(images), set(repair.labels(board)))
            for label, path in images.items():
                slot = label[-1]
                self.assertIn(f"points at ROOT_{slot}".encode(), path.read_bytes())
                self.assertEqual(set(path.parent.iterdir()), set(images.values()))

    def test_named_and_latest_stable(self):
        tag = "v1.2.3"
        files = self.release("pi5", tag)
        for latest in (True, False):
            self.resolve(files, "pi5", tag, latest=latest)

    def test_local_candidate_uses_explicit_signers_without_network(self):
        self.check_local_candidate("rock5c")

    def test_local_opi6_candidate_uses_explicit_signers_without_network(self):
        self.check_local_candidate("opi6")

    def check_local_candidate(self, board):
        tag = "v1.2.3"
        files = self.release(board, tag)
        assets = self.root / "candidate"
        assets.mkdir()
        for name, contents in files.items():
            (assets / name).write_bytes(contents)
        bundle = assets / f"couchmix-ota-{board}-{tag}.tar.zst"
        trusted = self.root / "update-signers"
        sizes = {"ROOT_A": 4096, "ROOT_B": 4096}
        with mock.patch.object(repair, "_release_stream", side_effect=AssertionError("unexpected network access")):
            with repair.repair_assets(board, None, sizes, local=bundle, signers=trusted) as (resolved, images):
                self.assertEqual(resolved, tag)
                self.assertIn(b"points at ROOT_B", images["ROOT_B"].read_bytes())
            with self.assertRaisesRegex(Fail, "requested board and release"), \
                    repair.repair_assets(board, "v2.0.0", sizes, local=bundle, signers=trusted):
                self.fail("invalid release accepted")
            with self.assertRaisesRegex(Fail, "requires a local"), repair.repair_assets(board, tag, sizes, signers=trusted):
                self.fail("remote trust override accepted")

    def test_rejects_wrong_board_signature_and_bundle_tampering(self):
        tag = "v1.2.3"
        files = self.release("rock5c", tag)
        with self.assertRaisesRegex(Fail, "board and release"):
            self.resolve({k.replace("rock5c", "pi5"): v for k, v in files.items()}, "pi5", tag)
        manifest = artifacts.manifest_name("rock5c", tag)
        sig = manifest + ".sig"
        with self.assertRaisesRegex(ValueError, "signature"):
            self.resolve({**files, sig: b"invalid signature"}, "rock5c", tag)
        bundle = f"couchmix-ota-rock5c-{tag}.tar.zst"
        damaged = bytes([files[bundle][0] ^ 1]) + files[bundle][1:]
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.resolve({**files, bundle: damaged}, "rock5c", tag)

    def test_space_is_checked_before_transferring_the_signed_bundle(self):
        tag = "v1.2.3"
        files = self.release("pi5", tag)
        def metadata_only(url):
            name = url.rsplit("/", 1)[-1]
            self.assertFalse(name.endswith(".zst"), "fetched large asset before staging space was checked")
            return io.BytesIO(files[name])
        with mock.patch.object(repair, "_release_stream", side_effect=metadata_only), \
                mock.patch.object(shutil, "disk_usage", return_value=mock.Mock(free=1)), \
                self.assertRaisesRegex(Fail, "free staging space.*TMPDIR"), \
                repair.repair_assets("pi5", tag, {label: 4096 for label in repair.labels("pi5")}):
            self.fail("insufficient space accepted")

    def test_small_tmpdir_falls_back_to_user_cache(self):
        tiny = self.root / "tiny"
        def disk_usage(path):
            return mock.Mock(free=0 if path == tiny else 8192)
        with mock.patch.dict(os.environ, {"TMPDIR": str(tiny)}), mock.patch.object(shutil, "disk_usage", disk_usage), \
                repair.repair_workspace(4096) as directory:
            self.assertEqual(directory.parent, self.root / "cache/repair")
        self.assertFalse(directory.exists())


class HostRepairProtocol(unittest.TestCase):
    def test_native_read_only_inventories_preflight_before_elevation(self):
        from kit import flash_host_windows
        sizes = [32 * 1024**2, 4096, 4096, 4096, 4096, 1024]
        names = ["COUCHMIX", "BOOT_A", "BOOT_B", "ROOT_A", "ROOT_B", "DATA"]
        disk = flash_host.Disk(r"\\.\PhysicalDrive2", 64 * 1024**2, "reader", "id")
        with mock.patch.object(flash_host, "_same_disk"), mock.patch("builtins.open", side_effect=PermissionError):
            linux = {"pttype": "gpt", "children": [{"partlabel": n, "size": s} for n, s in zip(names, sizes)]}
            with mock.patch.object(sys, "platform", "linux"), \
                    mock.patch.object(flash_host, "command", return_value=json.dumps({"blockdevices": [linux]})):
                self.assertEqual(repair.preflight_disk(disk, "pi5"), {n: 4096 for n in names[1:-1]})
                with self.assertRaisesRegex(Fail, "A/B partitions"):
                    repair.preflight_disk(disk, "rock5c")
            mac = {"AllDisksAndPartitions": [{"Content": "GUID_partition_scheme",
                                              "Partitions": [{"Size": s} for s in sizes]}]}
            with mock.patch.object(sys, "platform", "darwin"), mock.patch.object(flash_host, "_mac_plist", return_value=mac):
                self.assertEqual(repair.preflight_disk(disk, "pi5")["ROOT_B"], 4096)
            with mock.patch.object(sys, "platform", "win32"), \
                    mock.patch.object(flash_host_windows, "_powershell", return_value=[{"scheme": "GPT", "sizes": sizes}]) as query:
                self.assertEqual(repair.preflight_disk(disk, "pi5")["ROOT_A"], 4096)
                query.return_value = [{"scheme": "MBR", "sizes": sizes}]
                with self.assertRaisesRegex(Fail, "full flash"):
                    repair.preflight_disk(disk, "pi5")

    def test_checked_elevated_worker_streams_only_verified_images_in_label_order(self):
        disk = flash_host.Disk("/drive", 65536, "test", "identity", sector=512)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(flash_host, "_same_disk"), \
                mock.patch.object(flash_host, "_stream_worker") as worker:
            paths = {}
            for label in ("ROOT_A", "ROOT_B"):
                paths[label] = Path(tmp) / label
                paths[label].write_bytes(label.encode().ljust(512, b" "))
            flash_host.repair_disk(disk, "rock5c", "1.2.3", paths)
            argv, chunks, total = worker.call_args.args
            self.assertEqual(argv[-1], "repair:rock5c:1.2.3:512:512")
            self.assertEqual(total, 1024)
            self.assertEqual(b"".join(chunks), paths["ROOT_B"].read_bytes() + paths["ROOT_A"].read_bytes())
        with mock.patch.object(flash_host, "get_disk", return_value=disk), self.assertRaisesRegex(Fail, "changed"):
            flash_host._repair_worker("/drive", "old identity", argv[-1], io.BytesIO())


if __name__ == "__main__":
    unittest.main()
