#!/usr/bin/env python3
"""Build the standalone Couchmix CLI with the running Python's standard library."""
import argparse
import io
import os
from pathlib import Path
import zipapp
import zipfile

from kit_source import DEFAULT_REPOSITORY, repository_name

DEV = Path(__file__).resolve().parent


def build(output, version="development", repository=DEFAULT_REPOSITORY):
    repository = repository_name(repository)
    files = {"__main__.py": DEV / "couchmix-dev"}
    for name in ("__init__.py", "manifest.py", "architecture.py", "oars.py"):
        files[f"runner/{name}"] = DEV.parent / "console/runner" / name
    for name in ("__init__.py", "catalog.py", "itch.py", "itch_catalog.py", "registry.py", "release_assets.py"):
        files[f"library/{name}"] = DEV.parent / "console/library" / name
    files["guest_agent.py"] = DEV.parent / "console/supervisor/guest_agent.py"
    for name in ("cli_common.py", "terminal_ui.py", "watcher.py", "project_files.py"):
        files[name] = DEV / name
    for source in (DEV / "kit").glob("*.py"):
        files["kit/" + source.name] = source
    for name in ("__init__.py", "artifacts.py", "slots.py"):
        files["updater/" + name] = DEV.parent / "console/updater" / name
    files["kit/update-signers"] = DEV.parent / "image/update-keys/update-signers"
    starter = DEV / "kit/starter"
    for source in starter.rglob("*"):
        name = source.relative_to(starter)
        if (source.is_file() and not source.is_symlink() and name.parts[0] not in ("build", "dist")
                and "__pycache__" not in name.parts and source.name not in (".game.new", ".DS_Store")):
            files[f"kit/starter/{name.as_posix()}"] = source

    contents = {name: path.read_bytes() for name, path in files.items()}
    contents["kit/version.txt"] = version.encode("ascii")
    contents["kit/repository.txt"] = repository.encode("ascii")

    # Fixed ZIP metadata and stored entries make retries independent of the
    # checkout's mtimes, permissions, filesystem order and zlib version.
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, data in sorted(contents.items()):
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data)
    stream.seek(0)
    zipapp.create_archive(stream, str(output), interpreter="/usr/bin/env python3")
    # create_archive makes it executable by its owner only; anyone may run it.
    os.chmod(output, 0o755)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-o", "--output", type=Path, default=Path("couchmix.pyz"))
    parser.add_argument("--version", default="development", help="version string embedded in the CLI")
    parser.add_argument("--repository", default=DEFAULT_REPOSITORY, help="GitHub OWNER/REPO for upgrades")
    args = parser.parse_args()
    build(args.output, args.version, args.repository)
