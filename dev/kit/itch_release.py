"""Package explicit clean exports and publish stable itch.io releases."""

import filecmp
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile

from cli_common import Fail, say
from kit import catalog, itch_butler, itch_target, pack, publish
from library import itch
from library.catalog import load_json

# Deliberately conservative for ignored files. Runtime scripts and HTML/JS
# are expected in many exports, but build inputs and private state are not.
EXCLUDE = {
    "__pycache__", "cmakefiles", "node_modules", "couchmix-dev.json", "couchmix.json",
    "couchmix-release.json", "build.py", "makefile", "cmakelists.txt", "cmakecache.txt",
    "cargo.toml", "go.mod", "package-lock.json", "id_rsa", "id_ed25519", "butler_creds",
}
SUFFIXES = (".c", ".h", ".cc", ".hh", ".cpp", ".hpp", ".rs", ".go", ".zig", ".o",
            ".pyc", ".pem", ".p12", ".pfx", ".key", ".keystore", ".env", ".js.map", ".css.map")


def _regular(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise Fail(f"Use regular, unlinked export files ({path.name!r}).")


def _files(project, export):
    entry = project.entry()
    itch_target.checked_folder(project, export)
    files = {"couchmix.json": catalog.standalone(project.name, entry)}
    todo = [export]
    while todo:
        for path in todo.pop().iterdir():
            name = path.name.lower()
            rel = path.relative_to(export).as_posix()
            pack._check_rel(rel)
            if (name.startswith(".") or name in EXCLUDE or name.endswith(SUFFIXES)
                    or not name.isprintable() or path.is_symlink() or path.resolve() != path):
                raise Fail(f"Unexpected source, configuration or linked file {rel!r}. Export runtime files only.")
            if path.is_dir():
                todo.append(path)
            else:
                _regular(path)
                if name.endswith(".obj"):
                    with path.open("rb") as model:
                        if b"\0" in model.read(512):
                            raise Fail(f"Remove binary object file {rel!r} from the export.")
                files[rel] = path
    if not files.keys() & set(pack.COVERS):
        for name in pack.COVERS:
            cover = project.root / name
            if cover.is_file():
                _regular(cover)
                files[name] = cover
                break
    return files


def _package(project, target, version, cell, folder, export):
    arch, edition = cell
    if not export.is_dir():
        raise Fail(f"Missing {arch} {edition} export at {export}. Check your exporter and publish-target.")
    files = _files(project, export)
    pack.validate(files, project.title, arch)
    folder.mkdir(parents=True, exist_ok=False)
    name = itch.archive_name(project.name, arch)
    size, digest, _ = pack.write_archive(files, folder / name)
    descriptor = itch.validate_descriptor({
        "format": 1, "game_id": target.game_id, "slug": project.name, "edition": edition, "arch": arch,
        "version": version, "archive": name, "size": size, "sha256": digest,
    })
    (folder / itch.DESCRIPTOR).write_bytes((json.dumps(descriptor, sort_keys=True) + "\n").encode())
    return {"channel": itch.channel(*cell), "files": sorted(files), "sha256": digest, "size": size}


def package(project, target, version, cells, stage, stream, *, no_build=False, override=None):
    folders = itch_target.folders(project, target, override=override)
    inventories = []
    for cell in cells:
        arch, edition = cell
        project.arch = arch
        if not no_build:
            project.build(profile="release", edition=edition)
        # Finish and hash the archive before invoking another build.
        result = _package(project, target, version, cell, stage.joinpath(*cell), folders[cell])
        inventories.append(result)
        say(f"{result['channel']} files: " + ", ".join(result["files"]), stream)
        if edition == "demo":
            say("Inspect demo contents carefully. A demo is publicly downloadable.", stream)
            if (arch, "full") not in cells and folders[arch, "full"].is_dir():
                # Compare content without requiring the unselected full build
                # to be current, complete, or even executable for this CPU.
                full = _files(project, folders[arch, "full"])
                demo = _files(project, folders[cell])
                if full.keys() == demo.keys() and all(
                        filecmp.cmp(full[name], demo[name], shallow=False)
                        for name in full if name != "couchmix.json"):
                    raise Fail("The demo and full export are identical.")
    verify(project.name, target.game_id, version, cells, stage)
    return inventories


def verify(slug, number, version, cells, stage):
    """Bind every uploaded byte to the requested matrix, independent of the project checkout."""
    digest = hashlib.sha256()
    hashes = {}
    expected = {stage, *(stage / arch for arch, _ in cells)}
    for arch, edition in sorted(cells):
        folder = stage / arch / edition
        archive = itch.archive_name(slug, arch)
        descriptor = folder / itch.DESCRIPTOR
        path = folder / archive
        expected.update((folder, path, descriptor))
        _regular(descriptor)
        _regular(path)
        if descriptor.stat().st_size > 4096 or path.stat().st_size > itch.MAX_ASSET:
            raise Fail("Oversized itch.io artifact.")
        raw = descriptor.read_bytes()
        data = itch.validate_descriptor(load_json(raw))
        if (data["slug"], data["game_id"], data["arch"], data["edition"], data["version"],
                data["size"]) != (slug, number, arch, edition, version, path.stat().st_size):
            raise Fail("The staged descriptor does not match this release.")
        sha = hashlib.sha256()
        with path.open("rb") as source:
            for chunk in iter(lambda: source.read(1 << 20), b""):
                sha.update(chunk)
        if sha.hexdigest() != data["sha256"]:
            raise Fail("Staged archive digest mismatch.")
        if hashes.get(arch) == data["sha256"]:
            raise Fail("The demo and full export are identical.")
        hashes[arch] = data["sha256"]
        digest.update(hashlib.sha256(raw).digest())
    if (stage.is_symlink() or {stage, *stage.rglob("*")} != expected or any(p.is_symlink() for p in expected)):
        raise Fail("Unexpected staged files, directories or links.")
    return digest.hexdigest()


def _validate_flags(args):
    for flag, supplied in (("--repo", args.repo is not None), ("--notes", args.notes is not None),
                           ("--notes-file", args.notes_file is not None), ("--no-generate-notes", not args.generate_notes),
                           ("--[no-]prerelease", args.prerelease is not None), ("--add-topic", args.add_topic),
                           ("--allow-dirty", args.allow_dirty), ("--output", args.output is not None)):
        if supplied:
            raise Fail(f"{flag} is unavailable when publishing to itch.io.")


def release(args, project, target):
    _validate_flags(args)
    version = itch.version(publish.check_tag(args.tag, project.name).split("/")[-1])
    local = args.upload or target.mode == "local"
    if not local and (args.arch != "auto" or args.edition or args.pack_dir is not None or args.no_build):
        raise Fail("Use --upload to select a local target, edition or prebuilt export.")
    cells = [(arch, edition) for arch, edition in target.matrix
             if args.arch in ("auto", arch) and args.edition in (None, edition)]
    if not cells:
        raise Fail("That architecture or edition is not configured. Inspect couchmix publish-target.")
    if args.pack_dir is not None and len(cells) != 1:
        raise Fail("--dir needs exactly one architecture and edition. Specify --arch and --edition.")
    override = (cells[0], args.pack_dir) if args.pack_dir is not None else None
    folders = itch_target.folders(project, target, override=override)
    stream = sys.stderr if args.json else sys.stdout
    tag = args.tag if local else publish.check_tag(f"{project.name}/{version}", project.name)
    report = {"ok": True, "provider": "itch", "project": target.project, "url": itch.project_url(target.project),
              "game_id": target.game_id, "version": version, "tag": tag, "dry_run": args.dry_run,
              "mode": "local" if local else "actions", "channels": [itch.channel(*cell) for cell in cells],
              "prerequisites": []}
    say(f"{report['url']} (ID {target.game_id}) · {version} · {report['mode']}", stream)
    for cell in cells:
        say(f"  {folders[cell].relative_to(project.root)} → {itch.channel(*cell)}", stream)
    if not local:
        from kit import itch_workflow
        itch_workflow.tag(args, project, target, tag, report)
    elif args.dry_run:
        if not shutil.which("butler"):
            report["prerequisites"].append("Install Butler 15.32.0 or newer.")
        if not itch_butler.credentials():
            report["prerequisites"].append("Run butler login or set BUTLER_API_KEY.")
        if args.no_build or not project.build_cmd:
            for cell in cells:
                if not folders[cell].is_dir():
                    report["prerequisites"].append(f"Missing {itch.channel(*cell)} export.")
    else:
        with itch_butler.writer(target.game_id), tempfile.TemporaryDirectory(prefix="couchmix-itch-") as tmp:
            binary = itch_butler.login(not args.json and not args.yes and sys.stdin.isatty())
            stage = Path(tmp)
            report["inventory"] = package(project, target, version, cells, stage, stream,
                                          no_build=args.no_build, override=override)
            report.update(itch_butler.upload(binary, target, version, stage, cells, stream))
    if args.dry_run:
        for warning in report["prerequisites"]:
            say(warning, stream)
        say("Dry run. Nothing built, tagged or uploaded.", stream)
    return report
