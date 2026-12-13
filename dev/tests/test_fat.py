"""Exercise the flash provisioner with FAT volumes produced and read by external tools."""

import io
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cli_common import Fail
from kit import card, fat


def tool(name):
    # Debian keeps dosfstools and sfdisk outside a normal user's PATH.
    path = Path("/usr/sbin", name)
    return shutil.which(name) or (str(path) if path.is_file() else None)


def run(name, *args, data=None):
    return subprocess.run([tool(name), *args], input=data, capture_output=True, check=True).stdout


class PartitionChecks(unittest.TestCase):
    def test_missing_partition_table(self):
        with self.assertRaisesRegex(Fail, "missing partition table"):
            fat.locate(io.BytesIO(bytes(512)))

    def test_overlapping_partitions(self):
        mbr = bytearray(512)
        for idx, kind in enumerate((0x0c, 0x83)):
            pos = 446 + idx * 16
            mbr[pos + 4] = kind
            struct.pack_into("<II", mbr, pos + 8, 2048 + idx, 1000)
        mbr[510:] = b"\x55\xaa"
        with self.assertRaisesRegex(Fail, "overlapping partitions"):
            fat.locate(io.BytesIO(mbr), 4096 * 512)

    def test_bad_gpt_checksum(self):
        raw = bytearray(1024)
        raw[450] = 0xee
        raw[510:512] = b"\x55\xaa"
        raw[512:520] = b"EFI PART"
        struct.pack_into("<I", raw, 524, 92)
        with self.assertRaisesRegex(Fail, "GPT header checksum"):
            fat.locate(io.BytesIO(raw))


@unittest.skipUnless(all(tool(n) for n in ("mkfs.fat", "mcopy", "mtype", "mdir", "sfdisk")),
                     "requires dosfstools, mtools and sfdisk")
class RealVolumes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.disk = self.base / "disk.img"
        self.vol = self.base / "volume.img"
        self.files = {
            card.PUB: b"ssh-ed25519 test-key\n",
            card.SECRET: b"1234567890abcdef" * 4 + b"\n",
            card.WIFI: b'{"ssid":"My Wifi","psk":"testpassword","hidden":false}\n',
            card.SYSTEM: b"",
        }

    def make_disk(self, bits, marker=b"couchmix-boot 1\n", fill_root=False, ab_board=None, live_usb=False):
        board = "pi5" if bits == 32 else "rock5c"
        size = (40 if bits == 32 else 32) * 1024 * 1024
        with self.vol.open("wb") as f:
            f.truncate(size)
        label = "CMX_USB" if live_usb else ("bootfs" if bits == 32 else "COUCHMIX")
        run("mkfs.fat", "-F", str(bits), "-n", label, self.vol)
        source = self.base / "data"
        source.write_bytes(b"preserved\n")
        run("mcopy", "-i", self.vol, source, "::config.txt")
        # Occupy the short alias the writer would pick for the public key.
        run("mcopy", "-i", self.vol, source, "::COUCHM~1.PUB")
        if marker is not None:
            source.write_bytes(marker)
            run("mcopy", "-i", self.vol, source, "::" + card.MARKER)
        if fill_root:
            # At 40 MiB mkfs uses 512-byte clusters; the root has 16 slots.
            # Leave just enough space for one file, forcing directory growth.
            for idx in range(9):
                run("mcopy", "-i", self.vol, source, f"::fill{idx}.txt")
        start = 32768 if bits == 16 else 2048
        table = (f"label: gpt\n1: start={start + size // 512}, size=1024, type=L\n"
                 f"2: start={start}, size={size // 512}, type=EBD0A0A2-B9E5-4433-87C0-68B6B72699C7, name=COUCHMIX\n"
                 if bits == 16 else f"label: dos\nstart={start},size={size // 512},type=c\n"
                                    f"start={start + size // 512},size=1024,type=83\n")
        if live_usb:
            table = (f"label: gpt\nstart={start},size={size // 512},type=U,name=COUCHMIX_USB\n"
                     f"start={start + size // 512},size=1024,type=L,name=COUCHMIX_LIVE\n")
            board = "x86_64"
        if ab_board:
            start = 2048 if ab_board == "pi5" else 32768
            labels = (["BOOT_A", "BOOT_B"] if ab_board == "pi5" else []) + ["ROOT_A", "ROOT_B", "DATA"]
            basic = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"
            table = f"label: gpt\nstart={start}, size={size // 512}, type={basic}, name=COUCHMIX\n"
            for i, label in enumerate(labels):
                kind = basic if label.startswith("BOOT_") else "L"
                table += f"start={start + size // 512 + 64*i}, size=64, type={kind}, name={label}\n"
        with self.disk.open("wb") as f:
            f.truncate(start * 512 + size + 1024 * 1024)
        run("sfdisk", "--quiet", self.disk, data=table.encode("ascii"))
        with self.disk.open("r+b") as disk, self.vol.open("rb") as volume:
            disk.seek(start * 512)
            shutil.copyfileobj(volume, disk)
        return fat.Partition(ab_board or board, start, size // 512, bool(ab_board))

    def check_contents(self):
        if tool("fsck.fat"):
            run("fsck.fat", "-n", self.vol)
        names = {line.split("/")[-1] for line in run("mdir", "-b", "-i", self.vol).decode().splitlines()}
        self.assertTrue(self.files.keys() <= names)
        for name, contents in self.files.items():
            self.assertEqual(run("mtype", "-i", self.vol, "::" + name), contents)
        self.assertEqual(run("mtype", "-i", self.vol, "::config.txt"), b"preserved\n")
        self.assertEqual(run("mtype", "-i", self.vol, "::COUCHM~1.PUB"), b"preserved\n")
        self.assertEqual(run("mtype", "-i", self.vol, "::" + card.MARKER), b"couchmix-boot 1\n")

    def test_rock_gpt_fat16_patch_extracted_partition(self):
        expected = self.make_disk(16)
        with self.disk.open("rb") as disk:
            part = fat.locate(disk)
        self.assertEqual(part, expected)
        with self.vol.open("r+b") as vol:
            fat.patch(vol, part, self.files, slice_only=True)
        self.check_contents()

    def test_live_pc_usb_provisions_the_esp_only(self):
        expected = self.make_disk(32, live_usb=True)
        with self.disk.open("r+b") as disk:
            part = fat.locate(disk)
            self.assertEqual(part, expected)
            disk.seek(part.offset + part.size)
            live_fs = disk.read()
            fat.patch(disk, part, self.files)
            disk.seek(part.offset)
            self.vol.write_bytes(disk.read(part.size))
            self.assertEqual(disk.read(), live_fs)
        self.check_contents()
        run("sfdisk", "--part-label", self.disk, "2", "ROOT_A")
        with self.disk.open("rb") as disk, self.assertRaisesRegex(Fail, "live USB partition layout"):
            fat.locate(disk)

    def test_ab_provisions_only_shared_fat(self):
        for board in ("pi5", "rock5c"):
            with self.subTest(board=board):
                part = self.make_disk(16, ab_board=board)
                with self.disk.open("r+b") as disk:
                    self.assertEqual(fat.locate(disk), part)
                    disk.seek(part.offset + part.size)
                    other_slots = disk.read()
                    fat.patch(disk, part, self.files)
                    disk.seek(part.offset)
                    self.vol.write_bytes(disk.read(part.size))
                    self.assertEqual(disk.read(), other_slots)
                self.check_contents()
                # Damaging a slot name must not reclassify this as a legacy image.
                run("sfdisk", "--part-label", self.disk, "2", "unknown")
                with self.disk.open("rb") as disk, self.assertRaisesRegex(Fail, "A/B partition layout"):
                    fat.locate(disk)
                self.disk.unlink()

    def test_pi_mbr_fat32_patch_image_and_replace(self):
        expected = self.make_disk(32, fill_root=True)
        with self.disk.open("r+b") as disk:
            part = fat.locate(disk)
            self.assertEqual(part, expected)
            fat.patch(disk, part, self.files)
            # Repeated preparation replaces files, trims chains, and drops a
            # previous image's optional Wi-Fi and sudo flags when omitted.
            self.files = {card.PUB: self.files[card.PUB] * 2048, card.SECRET: b"b" * 64 + b"\n"}
            fat.patch(disk, part, self.files)
            with self.vol.open("wb") as vol:
                disk.seek(part.offset)
                vol.write(disk.read(part.size))
        self.check_contents()
        for name in (card.WIFI, card.SYSTEM):
            with self.assertRaises(subprocess.CalledProcessError):
                run("mtype", "-i", self.vol, "::" + name)

    def test_repair_preserves_data_bootstrap_gpt_and_card_files(self):
        from kit import repair
        for board in ("pi5", "rock5c", "opi5b"):
            with self.subTest(board=board):
                marker = b"couchmix-boot 1\n" + (b"board=opi5b\n" if board == "opi5b" else b"")
                card_part = self.make_disk(16, marker=marker, ab_board=board)
                size = self.disk.stat().st_size
                with self.disk.open("r+b") as disk:
                    self.assertEqual(fat.locate(disk, size).board, board)
                    if board == "opi5b":
                        with self.assertRaisesRegex(Fail, "repair board mismatch"):
                            fat.repair_layout(disk, size, "rock5c")
                    parts = fat.repair_layout(disk, size, board)
                    disk.seek(parts["DATA"].offset)
                    disk.write(b"saves" * 2048)
                    disk.seek(0)
                    before = disk.read()
                    targets = repair.labels(board)
                    images = {name: name.encode().ljust(parts[name].size, b"!") for name in targets}
                    contents = b"".join(images.values())
                    sizes = {name: len(value) for name, value in images.items()}
                    with self.assertRaisesRegex(Fail, "sizes"):
                        repair.repair_stream(disk, size, board, {**sizes, "ROOT_A": 512}, "2.3.4", io.BytesIO(contents))
                    disk.seek(0)
                    self.assertEqual(disk.read(), before)
                    repair.repair_stream(disk, size, board, sizes, "2.3.4", io.BytesIO(contents))
                    disk.seek(0)
                    after = disk.read()
                    self.assertEqual(before[:card_part.offset], after[:card_part.offset])
                    self.assertEqual(before[parts["DATA"].offset:], after[parts["DATA"].offset:])
                    for name, expected in images.items():
                        disk.seek(parts[name].offset)
                        self.assertEqual(disk.read(len(expected)), expected)
                    disk.seek(card_part.offset)
                    self.vol.write_bytes(disk.read(card_part.size))
                for name, data in (("couchmix-repaired", b"2.3.4\n"), ("config.txt", b"preserved\n"),
                                   (card.MARKER, marker)):
                    self.assertEqual(run("mtype", "-i", self.vol, "::" + name), data)
                if board != "pi5":
                    self.assertEqual(run("mtype", "-i", self.vol, "::try.env"), b"CMX-")
                    self.assertEqual(run("mtype", "-i", self.vol, "::default.env"), b"CMXA")
                else:
                    self.assertIn(b"[all]\ntryboot_a_b=1\nboot_partition=2", run("mtype", "-i", self.vol, "::autoboot.txt"))
                self.disk.unlink()

    def test_repair_refuses_legacy_wrong_board_and_damaged_backup_before_writing(self):
        self.make_disk(16)
        size = self.disk.stat().st_size
        with self.disk.open("rb") as disk, self.assertRaisesRegex(Fail, "full flash"):
            fat.repair_layout(disk, size, "rock5c")
        self.disk.unlink()
        self.make_disk(16, ab_board="rock5c")
        with self.disk.open("r+b") as disk:
            with self.assertRaisesRegex(Fail, "board mismatch"):
                fat.repair_layout(disk, self.disk.stat().st_size, "pi5")
            disk.seek(-512, 2)
            disk.write(b"BROKEN!!")
            with self.assertRaisesRegex(Fail, "backup GPT"):
                fat.repair_layout(disk, self.disk.stat().st_size, "rock5c")

    def test_repair_reconciles_torn_selector_allocation_without_changing_other_files(self):
        for board, selector in (("pi5", "autoboot.txt"), ("rock5c", "default.env")):
            with self.subTest(board=board):
                part = self.make_disk(16, ab_board=board)
                source = self.base / "script"
                source.write_bytes(bytes(range(256)) * 40)
                run("mcopy", "-i", self.vol, source, "::boot.scr")
                run("mmd", "-i", self.vol, "::extra")
                run("mcopy", "-i", self.vol, source, "::extra/user-file")
                with self.vol.open("r+b") as vol:
                    fat.patch(vol, part, self.files, slice_only=True)
                    fat.reset_boot_selector(vol, part)
                    volume = fat._Volume(vol, 0, part)
                    entries = {e.name.lower(): e for e in volume.directory()}
                    cluster = entries[selector].cluster
                    # A selector rename reached the directory and FAT 1, but
                    # FAT 2 still has the old allocation and lacks the new one.
                    orphan = next(c for c in range(2, volume.last_cluster) if volume.link(c) == 0)
                    mirror = volume.fat_offset + len(volume.fat)
                    volume.write(mirror + cluster * volume.width, bytes(2))
                    volume.write(mirror + orphan * volume.width, b"\xff\xff")
                    with self.assertRaisesRegex(Fail, "FAT copies disagree"):
                        fat.patch(vol, part, self.files, slice_only=True)
                    fat.mark_repaired(vol, part, "2.3.4")
                    fat.reset_boot_selector(vol, part)
                    recovered = fat._Volume(vol, 0, part)
                    self.assertIn(cluster, recovered.referenced_clusters())
                    # The only new file the repair can give this freed cluster
                    # to is its durable version marker.
                    if recovered.link(orphan):
                        marker = next(e for e in recovered.directory() if e.name == "couchmix-repaired")
                        self.assertEqual(orphan, marker.cluster)
                self.check_contents()
                self.assertEqual(run("mtype", "-i", self.vol, "::boot.scr"), source.read_bytes())
                self.assertEqual(run("mtype", "-i", self.vol, "::extra/user-file"), source.read_bytes())
                with self.vol.open("r+b") as vol:
                    script = entries["boot.scr"]
                    first = recovered.link(script.cluster)
                    # Two plausible but conflicting links to a multi-cluster
                    # boot script cannot be reconstructed from its directory.
                    vol.seek(mirror + script.cluster * 2)
                    vol.write((first + 1).to_bytes(2, "little"))
                    vol.flush()
                    before = self.vol.read_bytes()
                    with self.assertRaisesRegex(Fail, "cannot safely repair"):
                        fat.mark_repaired(vol, part, "2.3.4")
                    self.assertEqual(before, self.vol.read_bytes())
                self.disk.unlink()

    def test_rock_usb_repair_uses_scoped_loader_reads_and_writes(self):
        from kit import flash, repair
        self.make_disk(16, ab_board="rock5c")
        size = self.disk.stat().st_size
        with self.disk.open("r+b") as disk:
            parts = fat.repair_layout(disk, size, "rock5c")
            images = {}
            for name in repair.labels("rock5c"):
                images[name] = self.base / name
                images[name].write_bytes(name.encode().ljust(parts[name].size, b"!"))
            ops = []
            reads = []
            def native(_tool, args, _device, _work, **_opts):
                ops.append(args[0])
                if args[0] == "rl":
                    reads.append((int(args[1]) * 512, int(args[2]) * 512))
                    disk.seek(int(args[1]) * 512)
                    Path(args[3]).write_bytes(disk.read(int(args[2]) * 512))
                elif args[0] == "wl":
                    start = int(args[1]) * 512
                    disk.seek(start)
                    blob = Path(args[2]).read_bytes()
                    self.assertTrue(any(parts[label].offset <= start and
                                        start + len(blob) <= parts[label].offset + parts[label].size
                                        for label in ("COUCHMIX", "ROOT_A", "ROOT_B")))
                    disk.write(blob)
                else:
                    self.assertEqual(args, ["cs", "1"])
            with mock.patch.object(flash, "rock_device"), mock.patch.object(flash, "native", native):
                repair.repair_rock(SimpleNamespace(executable="rkdeveloptool"), object(), self.base,
                                   size, "rock5c", "1.2.3", images)
            for op in ("rl", "wl"):
                self.assertIn(op, ops)
            self.assertEqual(ops.count("cs"), 1 + ops.count("wl"))
            # The two boards share their GPT geometry. Preflight reads the FAT
            # marker in addition to the two GPT copies and final selector copy.
            self.assertTrue(all(offset < parts["ROOT_A"].offset or offset >= size - 1024 * 1024
                                for offset, _ in reads))
            self.assertEqual(reads[-1], (parts["COUCHMIX"].offset, parts["COUCHMIX"].size))
            for name, path in images.items():
                disk.seek(parts[name].offset)
                self.assertEqual(disk.read(parts[name].size), path.read_bytes())

    def test_marker_and_truncation_refusals(self):
        for marker in (None, b"couchmix-boot 10\n"):
            with self.subTest(marker=marker):
                part = self.make_disk(16, marker=marker)
                with self.disk.open("rb") as disk, self.assertRaisesRegex(Fail, card.MARKER):
                    fat.locate(disk)
                with self.vol.open("r+b") as volume, self.assertRaisesRegex(Fail, card.MARKER):
                    fat.patch(volume, part, self.files, slice_only=True)
                with self.assertRaises(subprocess.CalledProcessError):
                    run("mtype", "-i", self.vol, "::" + card.SECRET)
                with self.disk.open("rb") as disk, self.assertRaisesRegex(Fail, "GPT dimensions"):
                    fat.locate(disk, 2048 * 512)
                self.disk.unlink()
                self.vol.unlink()

    def make_grub_disk(self, board):
        size = (32 if board == "odin2portal" else 40) * 1024 * 1024
        with self.vol.open("wb") as f:
            f.truncate(size)
        if board == "odin2portal":
            run("mkfs.fat", "-F", "16", "-S", "4096", "-s", "1", "-n", "COUCHMIX", self.vol)
        else:
            run("mkfs.fat", "-F", "32", "-S", "512", "-n", "COUCHMIX", self.vol)
        source = self.base / "data"
        source.write_bytes(f"couchmix-boot 1\nboard={board}\n".encode())
        run("mcopy", "-i", self.vol, source, "::" + card.MARKER)
        run("mmd", "-i", self.vol, "::/EFI", "::/EFI/couchmix")
        orig_slots = fat.grub_env_block(
            root_a_uuid="11111111-1111-1111-1111-111111111111",
            root_b_uuid="22222222-2222-2222-2222-222222222222",
            root_a_part="2",
            root_b_part="3",
        )
        slots_file = self.base / "slots.cfg"
        slots_file.write_bytes(orig_slots)
        run("mcopy", "-i", self.vol, slots_file, "::/EFI/couchmix/slots.cfg")
        grubenv_file = self.base / "grubenv"
        grubenv_file.write_bytes(fat.grub_env_block(committed_slot="B", trial_slot="A"))
        run("mcopy", "-i", self.vol, grubenv_file, "::/EFI/couchmix/grubenv")
        backup_file = self.base / "backup.env"
        backup_file.write_bytes(fat.grub_env_block(backup_record="CMXB"))
        run("mcopy", "-i", self.vol, backup_file, "::/EFI/couchmix/backup.env")

        start = 2048
        esp_sectors = size // 512
        table = (
            f"label: gpt\n"
            f"start={start}, size={esp_sectors}, type=U, name=COUCHMIX\n"
            f"start={start + esp_sectors}, size=128, type=L, name=ROOT_A\n"
            f"start={start + esp_sectors + 128}, size=128, type=L, name=ROOT_B\n"
            f"start={start + esp_sectors + 256}, size=128, type=L, name=DATA\n"
        )
        with self.disk.open("wb") as f:
            f.truncate((start + esp_sectors + 512) * 512)
        run("sfdisk", "--quiet", self.disk, data=table.encode("ascii"))
        with self.disk.open("r+b") as disk, self.vol.open("rb") as vol:
            disk.seek(start * 512)
            shutil.copyfileobj(vol, disk)

        with self.disk.open("rb") as disk:
            part, parts = fat.locate_all(disk)
        self.assertEqual(part, fat.Partition(board, start, esp_sectors, True))
        self.assertEqual(set(parts), {"COUCHMIX", "ROOT_A", "ROOT_B", "DATA"})
        self.assertEqual(parts["ROOT_A"].size, 128 * 512)
        return part, parts, orig_slots

    def test_grub_esp_rejects_rockchip_marker(self):
        with self.assertRaisesRegex(Fail, "invalid ARM64 GRUB board marker"):
            self.make_grub_disk("opi5b")

    def test_opi6_provision_and_repair_preserve_slots_cfg_and_data(self):
        from kit import repair
        part, parts, slots = self.make_grub_disk("opi6")
        size = self.disk.stat().st_size
        with self.disk.open("r+b") as disk:
            fat.patch(disk, part, self.files)
            with self.assertRaisesRegex(Fail, "repair board mismatch"):
                fat.repair_layout(disk, size, "odin2portal")
            disk.seek(parts["DATA"].offset)
            disk.write(b"saves")
            sizes = {name: parts[name].size for name in repair.labels("opi6")}
            images = {name: name.encode().ljust(length, b"!") for name, length in sizes.items()}
            repair.repair_stream(disk, size, "opi6", sizes, "2.3.4", io.BytesIO(b"".join(images.values())))
            for name, expected in images.items():
                disk.seek(parts[name].offset)
                self.assertEqual(disk.read(len(expected)), expected)
            disk.seek(parts["DATA"].offset)
            self.assertEqual(disk.read(5), b"saves")
            disk.seek(part.offset)
            self.vol.write_bytes(disk.read(part.size))
        self.assertEqual(run("mtype", "-i", self.vol, "::couchmix-repaired"), b"2.3.4\n")
        self.assertEqual(run("mtype", "-i", self.vol, "::" + card.MARKER), b"couchmix-boot 1\nboard=opi6\n")
        self.check_grub_esp(slots)

    def test_sm8550_4k_esp_locate_patch_and_slots_cfg(self):
        part, _, _ = self.make_grub_disk("odin2portal")
        updated_slots = fat.grub_env_block(
            root_a_uuid="d8acc1ad-6b7f-4575-8e48-8980927b3c6b",
            root_b_uuid="be583280-e4d9-44a0-9c1e-b4e2103330ab",
            root_a_part="19",
            root_b_part="20",
        )
        with self.vol.open("r+b") as vol:
            fat.patch(vol, part, self.files, slice_only=True)
            fat.patch_subfile(vol, part, ("EFI", "couchmix", "slots.cfg"), updated_slots, slice_only=True)
            fat.reset_boot_selector(vol, part)
        self.check_grub_esp(updated_slots)

    def check_grub_esp(self, slots):
        if tool("fsck.fat"):
            run("fsck.fat", "-n", self.vol)
        self.assertEqual(run("mtype", "-i", self.vol, "::/EFI/couchmix/slots.cfg"), slots)
        self.assertEqual(run("mtype", "-i", self.vol, "::/EFI/couchmix/grubenv"),
                         fat.grub_env_block(committed_slot="A", trial_slot=""))
        self.assertEqual(run("mtype", "-i", self.vol, "::/EFI/couchmix/backup.env"),
                         fat.grub_env_block(backup_record="CMXA"))
        for name, contents in self.files.items():
            self.assertEqual(run("mtype", "-i", self.vol, "::" + name), contents)
