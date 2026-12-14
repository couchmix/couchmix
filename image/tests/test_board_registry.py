"""Cross-layer invariants tying board definitions, profiles, updater, and flash kit together."""
import json
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[2]


class BoardRegistryConsistency(unittest.TestCase):
    def test_quiet_boot_console_routing_for_each_board(self):
        with patch.object(sys, "path", [str(REPO / "image/check"), *sys.path]):
            import check_rootfs
        for board, meta in check_rootfs.load_boards(REPO).items():
            with self.subTest(board=board):
                args = subprocess.check_output(
                    ["bash", "-euc", 'source "$1"; quiet_boot_args "$2"', "_",
                     REPO / "image/families/lib.sh", meta["PACKER"]], text=True)
                self.assertEqual(len(args.splitlines()), 1)
                with patch.object(check_rootfs, "check") as check:
                    check_rootfs.check_quiet_boot(board, args.split(), meta["BOARD_FAMILY"])
                    self.assertTrue(check.call_args.args[1], args)

    def test_board_sets_agree_across_image_system_updater_and_flash_kit(self):
        with patch.object(sys, "path", [
            str(REPO / "image"),
            str(REPO / "console"),
            str(REPO / "dev"),
            str(REPO / "system"),
            *sys.path,
        ]):
            import board_matrix
            import publish
            from updater import artifacts
            from kit import flash_image

        board_dirs = {p.name for p in (REPO / "image/boards").iterdir() if p.is_dir() and p.name != "__pycache__"}
        matrix_boards = set(board_matrix.profiles(REPO))
        profile_files = {p.stem for p in (REPO / "system/couchmix_system/profiles").glob("*.json")}
        updater_boards = set(artifacts.BOARDS)
        flash_boards = set(flash_image.BOARDS)

        self.assertEqual(board_dirs, matrix_boards,
                         "every directory under image/boards/ must be a concrete board with board.conf")
        self.assertEqual(profile_files, matrix_boards,
                         "system/couchmix_system/profiles/*.json must match image/boards/*")
        self.assertEqual(updater_boards, matrix_boards,
                         "console/updater/artifacts.py:BOARDS must match image/boards/*")
        self.assertEqual(flash_boards, matrix_boards,
                         "dev/kit/flash_image.py:BOARDS must match image/boards/*")
        self.assertEqual(set(publish.PUBLIC_BOARDS), set(board_matrix.profiles(REPO, release=True)))

    def test_each_board_metadata_profile_wiring_and_firstboot_layout_agree(self):
        with patch.object(sys, "path", [
            str(REPO / "image"),
            str(REPO / "system"),
            str(REPO / "system/couchmix_system"),
            *sys.path,
        ]):
            import apt_policy
            import board_matrix
            from couchmix_system import device
            firstboot = runpy.run_path(str(REPO / "image/firstboot/couchmix-firstboot"))
            rk_pack = runpy.run_path(str(REPO / "image/families/rk3588/pack.py"))

        pack_sh = (REPO / "image/pack.sh").read_text()
        for board, meta in board_matrix.profiles(REPO).items():
            with self.subTest(board=board):
                board_dir = REPO / "image/boards" / board
                profile_link = board_dir / "device.json"
                profile_target = REPO / "system/couchmix_system/profiles" / f"{board}.json"
                self.assertTrue(profile_link.is_symlink(), f"{profile_link} must symlink to profiles/{board}.json")
                self.assertEqual(profile_link.resolve(), profile_target.resolve())

                profile = device.profile_for(board)
                with patch.object(device, "trusted_text", return_value=json.dumps(profile)):
                    self.assertEqual(device.load_profile(), profile)

                self.assertEqual(meta["BOARD"], profile["board"])
                self.assertEqual(meta["BOARD_FAMILY"], profile["family"])
                self.assertEqual(meta["ARCH"], profile["arch"])

                packer = meta.get("PACKER", "")
                self.assertIn(packer, ("pi5", "rk3588", "arm64-uefi", "x86_64"))
                self.assertIn(f"    {packer})", pack_sh)
                if packer == "rk3588":
                    self.assertTrue(meta.get("UBOOT_TARGET"))
                    self.assertEqual(rk_pack["BOARDS"].get(board), meta["UBOOT_TARGET"])

                if "BSP_LOCK" in meta:
                    self.assertTrue(meta.get("BSP_VENDOR"), f"{board} sets BSP_LOCK without BSP_VENDOR")
                    vendor, host, locked, pins = apt_policy.vendor_pins(REPO, board)
                    self.assertTrue(vendor and locked and pins)
                    self.assertEqual(bool(host), vendor != "couchmix")

                slot_path = board_dir / "slot.py"
                self.assertTrue(slot_path.is_file(), f"missing or broken slot.py for {board}")
                self.assertTrue((board_dir / "bsp.sh").is_file())
                subprocess.run(["bash", "-n", str(board_dir / "bsp.sh")], check=True)

                expected_layout = (
                    ["COUCHMIX", "BOOT_A", "BOOT_B", "ROOT_A", "ROOT_B", "DATA"]
                    if "BOOT" in profile["boot"]["slots"]
                    else ["COUCHMIX", "ROOT_A", "ROOT_B", "DATA"]
                )
                self.assertEqual(firstboot["layout"](["LAYOUT=ab", f"BOARD={board}"]), expected_layout)

                if profile["boot"]["backend"] == "uefi-grub" and profile["arch"] == "arm64":
                    self.assertTrue(profile["boot"].get("kargs"))
                    self.assertIn(profile["boot"].get("esp_sector_size"), (512, 4096))

    def test_shell_scripts_parse_and_rootfs_trees_install_with_expected_modes(self):
        scripts = [
            REPO / "image/base.sh",
            REPO / "image/assemble.sh",
            REPO / "image/mmdebstrap.sh",
            REPO / "image/pack.sh",
            REPO / "image/ab/install.sh",
            REPO / "image/families/lib.sh",
            REPO / "system/root/install.sh",
            *sorted((REPO / "image/families").glob("*/bsp.sh")),
            *sorted((REPO / "image/boards").glob("*/bsp.sh")),
        ]
        for script in scripts:
            with self.subTest(script=script.relative_to(REPO)):
                subprocess.run(["bash", "-n", str(script)], check=True)

        trees = sorted([
            *(REPO / "image/families").glob("*/rootfs"),
            *(REPO / "image/boards").glob("*/rootfs"),
        ])
        self.assertTrue(trees)
        for tree in trees:
            with self.subTest(tree=tree.relative_to(REPO)), tempfile.TemporaryDirectory() as tmp:
                subprocess.run(
                    ["bash", "-euo", "pipefail", "-c",
                     'source "$1"; install_rootfs_tree "$2" "$3"',
                     "_", str(REPO / "image/families/lib.sh"), str(tree), tmp],
                    check=True,
                )
                src_files = [p for p in tree.rglob("*") if p.is_file()]
                self.assertTrue(src_files)
                for src in src_files:
                    rel = src.relative_to(tree)
                    installed = Path(tmp) / rel
                    self.assertTrue(installed.is_file(), f"missing installed {rel}")
                    self.assertEqual(installed.read_bytes(), src.read_bytes())
                    want_mode = 0o755 if src.stat().st_mode & 0o111 else 0o644
                    self.assertEqual(stat.S_IMODE(installed.stat().st_mode), want_mode, str(rel))

    def test_shared_boot_and_firstboot_scripts_have_no_hardcoded_board_names(self):
        import re
        with patch.object(sys, "path", [str(REPO / "image"), *sys.path]):
            import board_matrix
        board_pattern = re.compile(r"\b(" + "|".join(re.escape(b) for b in board_matrix.profiles(REPO)) + r")\b")
        for rel in (
            "image/firstboot/couchmix-firstboot",
            "image/ab/systemd-fstab-generator",
            "image/families/arm64-uefi/slot.py",
            "image/families/arm64-uefi/pack.py",
        ):
            text = (REPO / rel).read_text()
            code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
            self.assertIsNone(board_pattern.search(code), f"{rel} should read device.json instead of board names")

    def test_modules_load_parser_ignores_comments(self):
        with patch.object(sys, "path", [str(REPO / "image/check"), *sys.path]):
            import check_rootfs
        ap6275p = (REPO / "image/boards/opi5b/rootfs/etc/modules-load.d/couchmix-ap6275p.conf").read_text()
        self.assertEqual(check_rootfs.modules_load_entries(ap6275p), {"bcmdhd", "hci_uart"})
        self.assertEqual(check_rootfs.modules_load_entries("# c1\n; c2\n  foo  \n\nbar\n"), {"foo", "bar"})


if __name__ == "__main__":
    unittest.main()
