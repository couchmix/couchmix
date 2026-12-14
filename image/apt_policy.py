"""Record and verify APT's effective policy inside the assembled image."""
import csv
from pathlib import Path
import re
import subprocess
import sys

from board_matrix import profiles

MESA = ("libegl-mesa0", "libgbm1", "libgl1-mesa-dri", "mesa-vulkan-drivers")
USERSPACE = (*MESA, "labwc", "pipewire", "bluez", "network-manager", "libc6")


def vendor_pins(repo, board):
    meta = profiles(repo)[board]
    with (repo / "image/boards" / board / meta["BSP_LOCK"]).open() as stream:
        locked = list(csv.DictReader(stream, delimiter="\t"))
    vendor = meta.get("BSP_VENDOR", "")
    if vendor == "raspberrypi":
        host = "archive.raspberrypi.com"
        # Only the hardware files from pi-bluetooth are extracted.
        allowed = [row for row in locked if row["package"] != "pi-bluetooth"]
    elif vendor == "armbian":
        host = "apt.armbian.com"
        allowed = [row for row in locked if row["package"].startswith(("linux-image-", "linux-dtb-", "linux-u-boot-"))]
    elif vendor == "cix":
        host = "archive.cixtech.com"
        allowed = [row for row in locked if row["package"].startswith("linux-image-")]
    elif vendor == "couchmix":
        host = ""
        allowed = [row for row in locked if row["filename"].endswith(".deb")]
    else:
        raise ValueError(f"unknown vendor APT configuration for {board}")
    return vendor, host, locked, {row["package"]: row["version"] for row in allowed}


def package_block(policy, package):
    block = re.search(rf"^{re.escape(package)}:\n((?:[ \t].*\n?)+)", policy, re.M)
    return block[1] if block else ""


def debian_candidate(policy, package, version, mesa):
    """The installed candidate must be supplied by the expected Debian suite."""
    block = package_block(policy, package)
    if not version or f"  Candidate: {version}\n" not in block:
        return False
    selected = re.search(rf"^ \*\*\* {re.escape(version)} -?\d+\n((?: {{8}}.*\n?)+)", block, re.M)
    if not selected:
        return False
    sources = [line.split() for line in selected[1].splitlines()
               if "/var/lib/dpkg/status" not in line and not re.match(r"^\s*-\d+\s", line)]
    suite = r"trixie-backports" if mesa else r"trixie(?:-security|-updates)?"
    archive = r"https?://(?:deb\.debian\.org/debian(?:-security)?|snapshot\.debian\.org/archive/debian(?:-security)?/\d{8}T\d{6}Z)/?"
    return bool(sources) and all(len(row) == 5 and re.fullmatch(archive, row[1])
                                 and re.fullmatch(suite + "/main", row[2]) and row[4] == "Packages" for row in sources)


def vendor_policy(policy, host, versions):
    # apt-cache policy (without package arguments) reports the file priority
    # even when the index no longer carries a specific locked version.
    files, heading, _ = policy.partition("Pinned packages:\n")
    indexes = re.findall(rf"^[ \t]*(-?\d+) https://{re.escape(host)}(?:/[^ ]*)? trixie/main arm64 Packages$",
                         files, re.M) if heading else []
    if indexes != ["-1"]:
        return False
    for package, version in versions.items():
        block = package_block(policy, package)
        if (f"  Candidate: {version}\n" not in block
                or f"  Installed: {version}\n" not in block
                or not re.search(rf"^ \*\*\* {re.escape(version)} 990$", block, re.M)):
            return False
    return True


def record(board):
    repo = Path(__file__).resolve().parents[1]
    packages = list(USERSPACE)
    versions = {}
    if "BSP_LOCK" in profiles(repo)[board]:
        vendor, host, locked, versions = vendor_pins(repo, board)
        if host:
            # Debian's lists already match the base and the installed BSP. Refresh
            # only the authenticated vendor index after its source and pins exist.
            subprocess.run(["apt-get", "--error-on=any", "-qq", "-o", "Acquire::Retries=3",
                            "-o", f"Dir::Etc::sourcelist=sources.list.d/{vendor}.list",
                            "-o", "Dir::Etc::sourceparts=-", "-o", "APT::Get::List-Cleanup=false", "update"],
                           check=True, stdout=sys.stderr)
        packages.extend(row["package"] for row in locked if row["arch"] != "source")
    policy = subprocess.check_output(["apt-cache", "policy"], text=True)
    policy += subprocess.check_output(["apt-cache", "policy", *packages], text=True)
    if versions and host and not vendor_policy(policy, host, versions):
        raise ValueError(f"APT did not apply the default deny and locked BSP versions for {host}:\n{policy}")
    if versions and not host:
        for package, version in versions.items():
            block = package_block(policy, package)
            if f"  Installed: {version}\n" not in block:
                raise ValueError(f"Locked local BSP package {package} {version} is not installed:\n{block}")
    for package in USERSPACE:
        installed = re.search(r"^  Installed: (.+)$", package_block(policy, package), re.M)
        if not installed or not debian_candidate(policy, package, installed[1], package in MESA):
            raise ValueError(f"{package} does not resolve to its installed Debian version:\n{package_block(policy, package)}")
    return policy


if __name__ == "__main__":
    print(record(sys.argv[1]), end="")
