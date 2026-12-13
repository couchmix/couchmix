#!/usr/bin/env python3
"""Pack the vendor loaders, shared selector, factory root and empty DATA on a GPT disk."""
import argparse
from pathlib import Path
import sys
import tempfile


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from arm_disk import MIB, ROOT_SIZE, SECTOR, create_gpt, make_fat, run, write_data, write_region
from board_matrix import profiles

BOARDS = {
    board: meta["UBOOT_TARGET"]
    for board, meta in profiles(Path(__file__).resolve().parents[3]).items()
    if meta.get("PACKER") == "rk3588"
}
STAGES = (("idbloader.img", 64, 16384), ("u-boot.itb", 16384, 32768))
LAYOUT = (("COUCHMIX", 64 * MIB), ("ROOT_A", ROOT_SIZE), ("ROOT_B", ROOT_SIZE), ("DATA", 128 * MIB))


def pack(board, root, rootfs, image):
    if rootfs.stat().st_size != ROOT_SIZE:
        raise ValueError("factory ROOT_A must have the fixed 4 GiB slot capacity")
    directory = root / f"usr/lib/linux-u-boot-vendor-{BOARDS[board]}"
    for name, start, end in STAGES:
        if not 0 < (directory / name).stat().st_size <= (end - start) * SECTOR:
            raise ValueError(f"{name} does not fit in reserved sectors {start}..{end - 1}")

    parts = create_gpt(image, LAYOUT, STAGES[-1][2], legacy_boot=True)
    for name, start, _ in STAGES:
        source = directory / name
        write_region(image, source, start)
        run("cmp", f"--bytes={source.stat().st_size}", f"--ignore-initial=0:{start * SECTOR}", source, image)
    with tempfile.TemporaryDirectory(dir=image.parent) as tmp:
        work = Path(tmp)
        card = work / "selector"
        card.mkdir()
        run("python3", Path(__file__).with_name("slot.py"), "init-card", card,
            parts["ROOT_A"]["uuid"], parts["ROOT_B"]["uuid"])
        (card / "couchmix-boot.txt").write_text(f"couchmix-boot 1\nboard={board}\n")
        fat = work / "card.fat"
        make_fat(fat, "COUCHMIX", parts["COUCHMIX"]["size"] * SECTOR, 16, card.iterdir())
        write_region(image, fat, parts["COUCHMIX"]["start"])
        write_region(image, rootfs, parts["ROOT_A"]["start"])
        # ROOT_B stays empty until the first verified OTA.
        write_data(image, parts["DATA"], work)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("board", choices=BOARDS)
    parser.add_argument("root", type=Path)
    parser.add_argument("rootfs", type=Path)
    parser.add_argument("image", type=Path)
    args = parser.parse_args()
    pack(args.board, args.root, args.rootfs, args.image)
