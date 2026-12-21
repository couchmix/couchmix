"""Package a native or web game folder into a verified release archive.

The archive is what the console installs from a GitHub Release: the same
checks the console runs on an installed tree (runner/manifest.py) and the
same entry limit as its unpacker (console/library/archives.py) apply here,
so a broken build never reaches a release.
"""
import gzip
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import tarfile
import tempfile

from cli_common import Fail
from kit import catalog
from runner import architecture, manifest

# The zipapp omits console/library/archives.py. Mirror its unpack limit
# here and keep the two equal in tests. The console sizes an install against its free
# space, so the archive's own limit is GitHub's: assets under 2 GiB.
MAX_FILES = 32_768
MAX_ASSET = (2 << 30) - 1
COVERS = manifest.COVERS
SKIP = ("__pycache__", ".DS_Store")
# A fixed timestamp keeps archives identical from run to run; tar tools warn
# about entries dated 1970, so it's 2020-01-01 unless SOURCE_DATE_EPOCH says.
DEFAULT_EPOCH = 1_577_836_800


def asset_name(slug, arch):
    suffix = "web" if arch == "web" else f"linux-{arch}"
    return f"{slug}-{suffix}.tar.gz"


def _epoch():
    try:
        value = int(os.environ.get("SOURCE_DATE_EPOCH", DEFAULT_EPOCH))
    except ValueError:
        value = DEFAULT_EPOCH
    return max(0, value)


def _check_rel(rel):
    """Archive member names the console's unpacker accepts."""
    path = PurePosixPath(rel)
    if (not rel or path.is_absolute() or any(p in ("", ".", "..") for p in rel.split("/"))
            or "\\" in rel or "\0" in rel or len(rel) > 4096 or len(path.parts) > 64
            or any(len(p) > 255 for p in path.parts)):
        raise Fail(f"{rel!r} can't go in a release archive (its path is too long or not portable)")


def _walk_dir(directory):
    """Every regular file under directory, by relative POSIX path. Links
    inside it become the files they name; links out of it are refused."""
    directory = Path(directory).resolve(strict=True)
    files = {}

    def walk(folder, rel_base, ancestors):
        with os.scandir(folder) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if entry.name in SKIP or (not rel_base and entry.name == "couchmix.json"):
                    continue
                rel = f"{rel_base}/{entry.name}" if rel_base else entry.name
                path = Path(entry.path)
                if entry.is_symlink():
                    try:
                        target = path.resolve(strict=True)
                    except (OSError, RuntimeError):
                        target = None
                    if target is None or not target.is_relative_to(directory) or target in ancestors:
                        raise Fail(f"{rel} is a link that's broken, leaves {directory.name}/ or forms a cycle")
                    if target.is_dir():
                        walk(path, rel, ancestors | {target})
                    elif target.is_file():
                        files[rel] = path
                    else:
                        raise Fail(f"{rel} must be a regular file or directory")
                elif entry.is_dir(follow_symlinks=False):
                    walk(path, rel, ancestors | {path.resolve()})
                elif entry.is_file(follow_symlinks=False):
                    files[rel] = path
                else:
                    raise Fail(f"{rel} must be a regular file or directory")

    walk(directory, "", {directory})
    return files


def _mode(path):
    """0o755 for programs (ELF, #! scripts, files already executable), else
    0o644: a Windows checkout or a ZIP can lose the execute bits."""
    with open(path, "rb") as stream:
        head = stream.read(4)
    if head == b"\x7fELF" or head.startswith(b"#!"):
        return 0o755
    if os.name != "nt" and os.stat(path).st_mode & 0o111:
        return 0o755
    return 0o644


def select(project, directory=None):
    """Select one game's files and inject its entry from the repository."""
    root = project.root
    entry = project.entry()
    folder = Path(directory).resolve() if directory else root
    if not folder.is_dir():
        raise Fail(f"{folder} isn't a folder here (build the game first?)")
    if folder in root.parents:
        raise Fail("--dir points to a parent of the game folder. Select a build folder.")
    if folder == root:
        prep = entry.get("prepare_shaders")
        prep_target = prep if isinstance(prep, str) else (prep[0] if isinstance(prep, list) and prep else "")
        include_build = ((entry.get("entry") or entry["exec"][0]).startswith("build/")
                         or (isinstance(prep_target, str) and prep_target.startswith("build/")))
        files = {rel: path for rel, path in project.source_files().items()
                 if not rel.startswith(".") and (include_build or not rel.startswith("build/"))}
    else:
        files = _walk_dir(folder)
        if not any(name in files for name in COVERS):
            cover = next((name for name in COVERS if (root / name).is_file()), None)
            if cover is not None:
                files[cover] = _in_project(root, cover)
    files["couchmix.json"] = catalog.standalone(project.name, entry, root=folder)
    return files


def _in_project(root, name):
    """root/name, refusing a link that leads out of the project."""
    path = root / name
    try:
        target = path.resolve(strict=True)
        inside = target.is_relative_to(Path(root).resolve(strict=True))
    except (OSError, RuntimeError):
        inside = False
    if not inside:
        raise Fail(f"{name} is a link that's broken or leaves the project")
    return path


def check_target(game, arch):
    # Both native hosts run web games, but an explicit release target must
    # never turn a portable game into a mislabelled native archive.
    if game.entry and arch not in ("auto", "web"):
        raise Fail(f"This is a web game. Use --arch web or --arch auto instead of --arch {arch}.")


def validate(files, title, arch="auto"):
    """The checked manifest for these files, or Fail with the console's reason."""
    for rel in files:
        _check_rel(rel)
    paths = [path for name, path in files.items() if name != "couchmix.json"]
    if not paths:
        raise Fail("There's nothing to release: the folder is empty")
    try:
        raw_manifest = files.get("couchmix.json")
        if raw_manifest is not None:
            raw_bytes = raw_manifest if isinstance(raw_manifest, bytes) else Path(raw_manifest).read_bytes()
            for slug, raw_entry in manifest.games(raw_bytes).items():
                manifest.validate_hardware_authoring(raw_entry, slug=slug)
        anchor = Path(os.path.commonpath([str(p.resolve(strict=True)) for p in paths]))
        if anchor.is_file():
            anchor = anchor.parent
        game = manifest.load_tree(anchor, title=title, source_files=files, arch=arch)
        check_target(game, arch)
        return game
    except (OSError, ValueError, manifest.Refused) as error:
        raise Fail(str(error)) from error


def write_archive(files, output):
    """A reproducible .tar.gz of files at output, written atomically:
    (size, sha256, file count)."""
    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    names = sorted(files)
    sizes = {name: len(source) if isinstance(source, bytes) else source.stat().st_size
             for name, source in files.items()}
    directories = {str(p) for name in names for p in PurePosixPath(name).parents if str(p) != "."}
    if len(names) + len(directories) > MAX_FILES:
        raise Fail(f"The game has {len(names) + len(directories)} files and folders; "
                   f"the console installs at most {MAX_FILES}")
    epoch = _epoch()
    fd, temp = tempfile.mkstemp(dir=output.parent, prefix="." + output.name + ".", suffix=".part")
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=6) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                    for name in names:
                        path = files[name]
                        info = tarfile.TarInfo(name)
                        info.size = sizes[name]
                        info.mode = 0o644 if isinstance(path, bytes) else _mode(path)
                        info.mtime = epoch
                        info.uid = info.gid = 0
                        info.uname = info.gname = ""
                        info.type = tarfile.REGTYPE
                        if isinstance(path, bytes):
                            tar.addfile(info, io.BytesIO(path))
                            continue
                        with open(path, "rb") as stream:
                            tar.addfile(info, stream)
                        if path.stat().st_size != sizes[name]:
                            raise Fail(f"{name} changed while it was packed; pack again")
            raw.flush()
            os.fsync(raw.fileno())
        size = os.stat(temp).st_size
        if size > MAX_ASSET:
            raise Fail(f"The archive is {size / 2**30:.2f} GiB; GitHub release assets must be under 2 GiB")
        digest = hashlib.sha256()
        with open(temp, "rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
        os.chmod(temp, 0o644)
        os.replace(temp, output)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return size, digest.hexdigest(), len(names)


def pack(project, *, directory=None, output=None):
    """Validate and archive the game under its canonical release asset name."""
    files = select(project, directory)
    directory_output = output is None or Path(output).is_dir()
    output = Path(output) if output else project.root / "build"
    # When validating a repack, exclude the previous archive from its own input.
    previous = ({(output / asset_name(project.name, arch)).resolve() for arch in (*architecture.PROFILES, "web")}
                if directory_output else {output.resolve()})
    files = {rel: path for rel, path in files.items() if isinstance(path, bytes) or path.resolve() not in previous}
    game = validate(files, project.title, arch=project.arch)
    name = asset_name(project.name, game.arch)
    if directory_output:
        output = output / name
    elif output.name != name:
        raise Fail(f"Use -o with a directory or the exact release filename {name}.")
    size, sha, count = write_archive(files, output)
    return {"ok": True, "path": str(output.resolve()), "asset": name, "arch": game.arch, "size": size, "sha256": sha,
            "files": count, "exec": list(game.exec), "entry": game.entry, "title": game.name}
