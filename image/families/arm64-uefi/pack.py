#!/usr/bin/env python3
"""Pack ARM64 UEFI factory A/B GPT images or a standalone ESP."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from arm_disk import MIB, ROOT_SIZE, SECTOR, create_gpt, make_fat, run, write_data, write_region

ESP_TYPE = "C12A7328-F81F-11D2-BA4B-00A0C93EC93B"
ESP_SIZE = 128 * MIB
LAYOUT = (("COUCHMIX", ESP_SIZE), ("ROOT_A", ROOT_SIZE), ("ROOT_B", ROOT_SIZE), ("DATA", 128 * MIB))
UFS_SECTOR = 4096
FAT32_4K_MIN = 260 * MIB


def make_ufs_fat(image, label, size, files):
    """Build a 4096-byte-sector FAT ESP mountable on both 4K UFS and 512B disks."""
    with image.open("wb") as out:
        out.truncate(size)
    if size >= FAT32_4K_MIN:
        run("mkfs.fat", "-F", "32", "-S", str(UFS_SECTOR), "-n", label, image)
    else:
        run("mkfs.fat", "-F", "16", "-S", str(UFS_SECTOR), "-s", "1", "-n", label, image)
    run("mcopy", "-s", "-i", image, *sorted(files), "::/")
    run("fsck.fat", "-n", image)


def _esp_sector_size(board, root):
    for candidate in (root / "etc/couchmix/device.json",
                      Path(__file__).resolve().parents[2] / "boards" / board / "device.json"):
        if candidate.is_file():
            return int((json.loads(candidate.read_text()).get("boot") or {}).get("esp_sector_size", 512))
    raise ValueError(f"missing device profile for {board}")


def build_esp(board, root, out_fat, *, root_a_uuid, root_b_uuid, root_a_part=2, root_b_part=3, size=ESP_SIZE):
    with tempfile.TemporaryDirectory(dir=out_fat.parent) as tmp:
        card = Path(tmp) / "esp"
        card.mkdir()
        run("python3", Path(__file__).with_name("slot.py"), "init-card", card,
            root_a_uuid, root_b_uuid, "--root", root,
            "--root-a-part", str(root_a_part), "--root-b-part", str(root_b_part))
        (card / "couchmix-boot.txt").write_text(f"couchmix-boot 1\nboard={board}\n")
        if _esp_sector_size(board, root) == UFS_SECTOR:
            make_ufs_fat(out_fat, "COUCHMIX", size, card.iterdir())
        else:
            make_fat(out_fat, "COUCHMIX", size, 32, card.iterdir())


def pack_factory(board, root, rootfs, image):
    if rootfs.stat().st_size != ROOT_SIZE:
        raise ValueError("factory ROOT_A must have the fixed 4 GiB slot capacity")
    parts = create_gpt(image, LAYOUT, 2048, card_type=ESP_TYPE)
    with tempfile.TemporaryDirectory(dir=image.parent) as tmp:
        work = Path(tmp)
        fat = work / "esp.fat"
        build_esp(board, root, fat,
                  root_a_uuid=parts["ROOT_A"]["uuid"], root_b_uuid=parts["ROOT_B"]["uuid"],
                  root_a_part=2, root_b_part=3, size=parts["COUCHMIX"]["size"] * SECTOR)
        write_region(image, fat, parts["COUCHMIX"]["start"])
        write_region(image, rootfs, parts["ROOT_A"]["start"])
        # ROOT_B stays empty until the first verified OTA.
        write_data(image, parts["DATA"], work)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    fac = sub.add_parser("factory")
    fac.add_argument("board")
    fac.add_argument("root", type=Path)
    fac.add_argument("rootfs", type=Path)
    fac.add_argument("image", type=Path)
    esp = sub.add_parser("esp")
    esp.add_argument("board")
    esp.add_argument("root", type=Path)
    esp.add_argument("out_fat", type=Path)
    esp.add_argument("--root-a-uuid", required=True)
    esp.add_argument("--root-b-uuid", required=True)
    esp.add_argument("--root-a-part", type=int, required=True)
    esp.add_argument("--root-b-part", type=int, required=True)
    esp.add_argument("--size-mib", type=int, default=128)
    args = parser.parse_args()
    if args.cmd == "factory":
        pack_factory(args.board, args.root, args.rootfs, args.image)
    else:
        build_esp(args.board, args.root, args.out_fat,
                  root_a_uuid=args.root_a_uuid, root_b_uuid=args.root_b_uuid,
                  root_a_part=args.root_a_part, root_b_part=args.root_b_part,
                  size=args.size_mib * MIB)


if __name__ == "__main__":
    main()
