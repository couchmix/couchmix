"""Build file-backed ARM GPT, boot volumes and growable DATA for the factory images."""
import json
import subprocess

SECTOR = 512
MIB = 1024 * 1024
ROOT_SIZE = 4096 * MIB
BASIC_DATA = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7"


def run(*args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def write_region(image, source, sector):
    run("dd", f"if={source}", f"of={image}", "bs=1M", "oflag=seek_bytes", f"seek={sector * SECTOR}",
        "conv=notrunc,sparse", "status=none")


def create_gpt(image, layout, start, *, legacy_boot=False, card_type=BASIC_DATA):
    lines = ["label: gpt", "unit: sectors"]
    for label, size in layout:
        kind = BASIC_DATA if label.startswith("BOOT_") else "L"
        if label == "COUCHMIX":
            kind = card_type
            if legacy_boot:
                kind += ', attrs="LegacyBIOSBootable"'
        lines.append(f'start={start}, size={size // SECTOR}, name="{label}", type={kind}')
        start += size // SECTOR
    with image.open("wb") as disk:
        disk.truncate((start + 2048) * SECTOR)
    run("sfdisk", "--quiet", image, input="\n".join(lines) + "\n", text=True)
    table = json.loads(subprocess.check_output(["sfdisk", "--json", image]))["partitiontable"]
    return {p["name"]: p for p in table["partitions"]}


def make_fat(image, label, size, bits, files):
    with image.open("wb") as out:
        out.truncate(size)
    run("mkfs.fat", "-F", str(bits), "-n", label, image)
    run("mcopy", "-s", "-i", image, *sorted(files), "::/")
    run("fsck.fat", "-n", image)


def write_data(image, part, work):
    data = work / "data.ext4"
    with data.open("wb") as f:
        f.truncate(part["size"] * SECTOR)
    run("mkfs.ext4", "-q", "-F", "-b", "4096", "-T", "default", "-m", "1", "-L", "DATA", data)
    write_region(image, data, part["start"])
