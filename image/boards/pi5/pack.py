#!/usr/bin/env python3
"""Pack Pi EEPROM firmware slots and a factory card using portable A/B geometry."""
import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "families"))
from arm_disk import MIB, ROOT_SIZE, SECTOR, create_gpt, make_fat, write_data, write_region

BOOT_SIZE = 256 * MIB
LAYOUT = (("COUCHMIX", 32 * MIB), ("BOOT_A", BOOT_SIZE), ("BOOT_B", BOOT_SIZE),
          ("ROOT_A", ROOT_SIZE), ("ROOT_B", ROOT_SIZE), ("DATA", 128 * MIB))
SLOT_TOOL = Path(__file__).with_name("slot.py")


def firmware_image(firmware, slot, image):
    # The source is the complete boot tree staged
    # by the pinned Pi packages; links and special files cannot live on FAT.
    for path in firmware.rglob("*"):
        if path.is_symlink() or not (path.is_file() or path.is_dir()):
            raise ValueError(f"unexpected non-FAT firmware entry: {path}")
    names = ("config.txt", "cmdline.txt", "kernel_2712.img", "initramfs_2712", "bcm2712-rpi-5-b.dtb", "LICENCE.broadcom")
    for name in names:
        if not (firmware / name).is_file() or not (firmware / name).stat().st_size:
            raise ValueError(f"missing Pi firmware file {name}")
    files = {path.name: path for path in firmware.iterdir() if path.name != "couchmix-boot.txt"}
    with tempfile.TemporaryDirectory(dir=image.parent) as tmp:
        # The versioned kernel, DTBs, firmware and license are byte-identical.
        # Give the role-specific command line and watchdog config their own copy.
        for name in ("cmdline.txt", "config.txt"):
            files[name] = Path(shutil.copy(firmware / name, Path(tmp) / name))
        subprocess.run(["python3", SLOT_TOOL, "configure-boot", tmp, slot], check=True)
        make_fat(image, f"BOOT_{slot}", BOOT_SIZE, 32, files.values())
    notice = subprocess.check_output(["mtype", "-i", image, "::/LICENCE.broadcom"])
    if notice != (firmware / "LICENCE.broadcom").read_bytes():
        raise ValueError(f"BOOT_{slot} lost the pinned Broadcom redistribution notice")


def factory(slots, image):
    root = slots / "rootfs.img"
    boot = slots / "boot.img"
    if root.stat().st_size != ROOT_SIZE or boot.stat().st_size != BOOT_SIZE:
        raise ValueError("Pi factory requires a 4 GiB ROOT_A and 256 MiB BOOT_A")
    parts = create_gpt(image, LAYOUT, 2048)
    with tempfile.TemporaryDirectory(dir=image.parent) as tmp:
        work = Path(tmp)
        card = work / "selector"
        card.mkdir()
        subprocess.run(["python3", SLOT_TOOL, "init-card", card], check=True)
        (card / "couchmix-boot.txt").write_text("couchmix-boot 1\nboard=pi5\n")
        shared = work / "card.fat"
        make_fat(shared, "COUCHMIX", parts["COUCHMIX"]["size"] * SECTOR, 16, card.iterdir())
        write_region(image, shared, parts["COUCHMIX"]["start"])
        write_region(image, boot, parts["BOOT_A"]["start"])
        write_region(image, root, parts["ROOT_A"]["start"])
        # The first verified OTA fills both standby partitions.
        write_data(image, parts["DATA"], work)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    boot = commands.add_parser("boot")
    boot.add_argument("firmware", type=Path)
    boot.add_argument("slot", choices=("A", "B"))
    boot.add_argument("image", type=Path)
    card = commands.add_parser("factory")
    card.add_argument("slots", type=Path)
    card.add_argument("image", type=Path)
    args = parser.parse_args()
    if args.command == "boot":
        firmware_image(args.firmware, args.slot, args.image)
    else:
        factory(args.slots, args.image)
