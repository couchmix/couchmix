"""Per-game creator settings. No publish destination is inferred from a remote."""
from dataclasses import dataclass
import difflib
import json
import os
from pathlib import Path
import re
import shutil
import sys

from cli_common import Fail, say
from kit import scaffold
from library import itch
from runner import manifest


@dataclass(frozen=True)
class Target:
    project: str
    game_id: int
    mode: str
    targets: tuple
    exports: dict

    def __post_init__(self):
        itch.game_id(self.game_id)
        if (itch.project(self.project) != self.project or self.mode not in ("actions", "local")
                or not self.targets or any(arch not in itch.ARCHS for arch in self.targets)
                or len(set(self.targets)) != len(self.targets)
                or ("web" in self.targets and len(self.targets) > 1)
                or not isinstance(self.exports, dict) or "full" not in self.exports
                or self.exports.keys() - {"full", "demo"}):
            raise Fail("Invalid itch.io publish target. Check mode, targets and exports in couchmix-dev.json.")
        for path in self.exports.values():
            if (not isinstance(path, str) or len(path) > 1024 or
                    any(not re.fullmatch(r"[\w+ -][\w.+ -]*", part) or part.endswith((" ", "."))
                        for part in path.replace("{arch}", "cpu").split("/"))):
                raise Fail("Use clean relative export folders under the game. Only {arch} is substituted.")

    @property
    def matrix(self):
        return [(arch, edition) for arch in self.targets for edition in ("full", "demo") if edition in self.exports]

    def record(self):
        return {"target": "itch:" + self.project, "game_id": self.game_id, "mode": self.mode,
                "targets": list(self.targets), "exports": self.exports}


def checked_folder(project, path):
    # Reject links in all components, including the export root and broken
    # links. Resolving only the final path would accept an alias of a sibling.
    if path.resolve() != path or not path.is_relative_to(project.root) or path == project.root:
        raise Fail("Select a real clean export folder beneath the game, without links.")
    if any(path.is_relative_to(other) or other.is_relative_to(path) for other in project.nested):
        raise Fail("An itch.io export overlaps a sibling game.")
    return path


def folders(project, target, *, override=None):
    paths = {}
    for cell in target.matrix:
        arch, edition = cell
        path = project.root / target.exports[edition].replace("{arch}", arch)
        if override and override[0] == cell:
            # Normalize .. and resolve aliases *above* the project (e.g. /tmp
            # on macOS), while still rejecting linked directories inside it.
            path = Path(os.path.abspath(override[1]))
            for parent in path.parents:
                if parent.resolve() == project.root:
                    path = project.root / path.relative_to(parent)
                    break
            if path.resolve() != Path(override[1]).resolve():
                raise Fail("Use an export path without links.")
        checked_folder(project, path)
        for other in paths.values():
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise Fail("Give each CPU and edition a separate, non-overlapping export folder.")
        paths[cell] = path
    return paths


def _settings(project):
    if project.path.is_symlink():
        raise Fail("Use a regular couchmix-dev.json when publishing.")
    table = project.cfg.get("publish", {})
    if not isinstance(table, dict) or any(not manifest.SLUG.fullmatch(name) or name != name.lower()
                                          or not isinstance(row, dict) for name, row in table.items()):
        raise Fail("Expected publish to map lowercase game slugs to destinations in couchmix-dev.json.")
    return table


def selected(project):
    table = _settings(project)
    if project.name not in table:
        return None
    row = table[project.name]
    if (not isinstance(row, dict) or row.keys() != {"target", "game_id", "mode", "targets", "exports"}
            or not isinstance(row["target"], str) or not row["target"].startswith("itch:")
            or not isinstance(row["targets"], list)):
        raise Fail(f"Invalid publish settings for {project.name}. Run couchmix publish-target again.")
    target = Target(row["target"][5:], row["game_id"], row["mode"], tuple(row["targets"]), row["exports"])
    _check(project, target)
    return target


def _check(project, target):
    if ("entry" in project.entry()) != ("web" in target.targets):
        raise Fail("Use --arch web for an HTML entry or native targets for an executable.")
    folders(project, target)


def _bind(address, number):
    if number is not None:
        itch.game_id(number)
    try:
        info = itch.Source().resolve(address)
    except itch.Missing:
        if number is None:
            raise Fail("Project unavailable. For a draft, pass --game-id from the Edit game dashboard.") from None
        from kit import itch_butler
        itch_butler.verify_draft(address, number, optional=True)
        return number
    if number is not None and info["game_id"] != number:
        raise Fail("The public page belongs to a different itch.io game ID.")
    return info["game_id"]


def _target(args, project, current, interactive):
    if not args.target.startswith("itch:"):
        raise Fail("Use itch:creator/game as the publishing target.")
    address = itch.project(args.target[5:])
    number = _bind(address, args.game_id)
    if isinstance(current, dict) and current.get("game_id") != number and args.game_id != number:
        raise Fail("Destination ID changed. Verify the project, then reconfigure explicitly with --game-id.")
    starter = (project.build_cmd in ("python build.py", "python3 build.py")
               and "def export_itch(" in scaffold._read(project.root / "build.py"))
    web = "entry" in project.entry()

    def ask(value, prompt, flag):
        if not value and interactive:
            value = _prompt(prompt + " ")
        if not value:
            raise Fail(f"Provide {flag} for this game.")
        return value

    mode = ask(args.mode or ("actions" if starter else None), "Build where (actions/local)?", "--mode")
    arches = args.arch or (["web"] if web else ["arm64", "amd64"] if starter else None)
    if not arches:
        arches = ask(None, "Target CPUs (arm64 and/or amd64, separated by spaces)?", "--arch").split()
    full = ask(args.full_dir or ("dist/{arch}/full" if starter else None),
               "Clean full export folder (e.g. dist/{arch}/full)?", "--full-dir")
    exports = {"full": full}
    if args.demo_dir is not None:
        exports["demo"] = args.demo_dir
    target = Target(address, number, mode, tuple(arches), exports)
    _check(project, target)
    return target


def _prompt(message):
    try:
        return input(message).strip()
    except EOFError:
        raise Fail("No input. Use explicit flags and --yes for unattended setup.") from None


def _diff(name, old, new):
    return "\n".join(difflib.unified_diff((old or "").splitlines(), new.splitlines(),
                                          fromfile=name if old is not None else "/dev/null",
                                          tofile=name, lineterm=""))


def configure(args, project):
    from kit import itch_workflow
    stream = sys.stderr if args.json else sys.stdout
    interactive = not args.json and not args.yes and not args.dry_run and sys.stdin.isatty()
    table = _settings(project).copy()
    if args.remove and args.target:
        raise Fail("Omit the destination when using --remove.")
    if not args.target and any(value is not None for value in
                               (args.arch, args.mode, args.game_id, args.full_dir, args.demo_dir)):
        raise Fail("Supply itch:creator/game to configure a target.")
    inspecting = not args.target and not args.remove
    target = (selected(project) if inspecting else
              _target(args, project, table.get(project.name), interactive) if args.target else None)
    report = {"ok": True, "game": project.name, "dry_run": args.dry_run, "diff": {},
              "publish": target.record() if target else None}
    workflow = None
    if target:
        table[project.name] = target.record()
        report["url"] = itch.project_url(target.project)
        report["channels"] = [itch.channel(*cell) for cell in target.matrix]
        say(f"{report['url']} (game ID {target.game_id}) · {target.mode}", stream)
        say("Channels: " + ", ".join(report["channels"]), stream)
        if target.mode == "actions":
            say(f"Protected tag {project.name}/v* in a private repository. Set BUTLER_API_KEY in Actions.", stream)
            if not inspecting:
                path = itch_workflow.path_for(project)
                old = path.read_text(encoding="utf-8") if path.exists() else None
                text = itch_workflow.generate(project.name, target, existing=old)
                if old != text:
                    name = path.relative_to(project.repo).as_posix()
                    report["diff"][name] = _diff(name, old, text)
                    if old is not None:
                        say(report["diff"][name], stream)
                        error = f"{name} already exists. Review and move it aside manually, or use --mode local."
                        if args.json:
                            return dict(report, ok=False, error=error)
                        raise Fail(error)
                    workflow = (path, text)
        else:
            say("Local publication needs Butler. Run butler login before releasing.", stream)
    else:
        table.pop(project.name, None)
        say("No target. Releases use GitHub. Review any remaining workflow files before tagging.", stream)
    if inspecting:
        say(json.dumps(report["publish"], indent=2), stream)
        return report

    cfg = project.cfg.copy()
    if table:
        cfg["publish"] = table
    else:
        cfg.pop("publish", None)
    config = json.dumps(cfg, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    if cfg != project.cfg:
        old = project.path.read_text(encoding="utf-8-sig") if project.path.exists() else None
        name = project.path.relative_to(project.repo).as_posix()
        report["diff"][name] = _diff(name, old, config)
    for change in report["diff"].values():
        say(change, stream)
    if args.dry_run or not report["diff"]:
        return report
    if not args.yes and (not interactive or _prompt("Apply these changes? [y/N] ").lower() not in ("y", "yes")):
        raise Fail("No changes made. Use --dry-run to preview or --yes to apply.")
    if workflow and not scaffold.write(*workflow, force=False):
        raise Fail("Workflow appeared during setup. Review the file and retry.")
    if cfg != project.cfg:
        scaffold.write(project.path, config, force=True)
    say("Configuration saved. Commit the settings and workflow before pushing tags.", stream)
    if interactive and target and target.mode == "local" and (binary := shutil.which("butler")):
        from kit import itch_butler
        if not itch_butler.credentials():
            itch_butler.offer_login(binary)
    return report
