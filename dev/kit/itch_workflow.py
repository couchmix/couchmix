"""Create-only private Actions builds and the isolated publisher entry point."""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import zipfile

from cli_common import Fail
from kit import itch_butler, itch_release, itch_target, publish, scaffold
from library import itch

# A released kit pins itself, including its SHA-256. Source checkouts and
# SDK builds instead pin the exact public launcher revision to build the kit.
PIN = re.compile(r"(?:source [0-9a-f]{40}|release v[0-9]+\.[0-9]+\.[0-9]+(?:-[a-zA-Z0-9.-]+)? [0-9a-f]{64})")
HEADER = "# Couchmix itch.io CLI: "
CHECKOUT = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
SOURCE = """\
      - name: Build the pinned public Couchmix CLI outside the game checkout
        run: |
          cd "$(mktemp -d /tmp/couchmix-cli.XXXXXXXX)"
          git init -q
          GIT_TERMINAL_PROMPT=0 git -c credential.helper= fetch --depth=1 --no-tags https://github.com/couchmix/couchmix-launcher.git '@SHA@'
          test "$(git rev-parse FETCH_HEAD)" = '@SHA@'
          git checkout -q --detach FETCH_HEAD
          python3 -I -c 'import runpy, sys; sys.path.insert(0, "dev"); runpy.run_path("dev/build-zipapp.py", run_name="__main__")' -o /tmp/couchmix.pyz"""
RELEASE = """\
      - name: Verify the pinned Couchmix CLI
        run: |
          curl -fsSL --proto '=https' --proto-redir '=https' https://github.com/couchmix/couchmix-launcher/releases/download/@VERSION@/couchmix.pyz -o /tmp/couchmix.pyz
          echo '@SHA@  /tmp/couchmix.pyz' | sha256sum --check --strict"""
DOWNLOAD = """\
      - uses: actions/download-artifact@9000827ccba6bdab643e8b6fd33ac0654aef8333
        with:
          path: /tmp/stage"""
WORKFLOW = """\
# Run in a private repository. Restrict @SLUG@/v* tags to trusted maintainers.
name: Release @SLUG@ to itch.io
on:
  push:
    tags: ['@SLUG@/v*']
permissions:
  contents: read
concurrency:
  group: itch-game-@ID@
  cancel-in-progress: false
jobs:
  blocked:
    if: ${{ !github.event.repository.private || github.event.repository.fork || !github.ref_protected }}
    runs-on: ubuntu-24.04
    steps:
      - run: |
          echo '::error::Publishing requires a protected @SLUG@/v* tag in a private non-fork repository. Configure a tag ruleset or release locally with --upload.'
          exit 1
  build:
    if: github.event.repository.private && !github.event.repository.fork && github.ref_protected
    strategy:
      fail-fast: false
      matrix:
        include:
@MATRIX@
    runs-on: ${{ matrix.runner }}
@CONTAINER@    steps:
      - uses: @CHECKOUT@
        with:
          persist-credentials: false
@CLI@
      - name: Build and pack only the clean exports
        run: python3 -I /tmp/couchmix.pyz itch-ci package @TARGET@ --arch ${{ matrix.arch }}
      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9
        with:
          name: ${{ matrix.arch }}
          path: /tmp/stage/${{ matrix.arch }}/
          retention-days: 1
          compression-level: 0
          if-no-files-found: error
  validate:
    needs: build
    runs-on: ubuntu-24.04
    outputs:
      digest: ${{ steps.verify.outputs.digest }}
    steps:
@CLI@
@DOWNLOAD@
      - name: Validate all descriptors, archives and editions
        id: verify
        run: python3 -I /tmp/couchmix.pyz itch-ci verify @TARGET@
  publish:
    needs: validate
    runs-on: ubuntu-24.04
    steps:
@CLI@
@DOWNLOAD@
      - name: Verify Butler 15.32.0
        run: |
          curl -fsSL --proto '=https' --proto-redir '=https' https://broth.itch.zone/butler/linux-amd64/15.32.0/archive/default -o /tmp/butler.zip
          echo '2335971394ef6596f95ded0833e85ee28755e13761716ef4c91d6b11f69162f5  /tmp/butler.zip' | sha256sum --check --strict
          mkdir /tmp/verified
          unzip -q /tmp/butler.zip butler -d /tmp/verified
          chmod 755 /tmp/verified/butler
          echo /tmp/verified >> "$GITHUB_PATH"
      - name: Publish verified matrix with Butler
        env:
          BUTLER_API_KEY: ${{ secrets.BUTLER_API_KEY }}
          COUCHMIX_MATRIX_DIGEST: ${{ needs.validate.outputs.digest }}
        run: python3 -I /tmp/couchmix.pyz itch-ci publish @TARGET@
"""


def _pin(existing):
    # Preserve a prior compatible pin across harmless setup retries and CLI upgrades.
    if existing and existing.startswith(HEADER):
        old = existing.splitlines()[0][len(HEADER):]
        if PIN.fullmatch(old):
            return old
    archive = getattr(globals().get("__loader__"), "archive", None)
    if archive:
        with zipfile.ZipFile(archive) as kit:
            version = kit.read("kit/version.txt").decode("ascii").strip()
        if version.startswith("sdk-"):
            pin = "source " + version[4:]
        else:
            if version == "development":
                raise Fail("Generate Actions workflows with a released Couchmix CLI or use --mode local.")
            # build-release.py stores the version without the GitHub tag's leading v.
            pin = f"release v{version.removeprefix('v')} " + hashlib.sha256(Path(archive).read_bytes()).hexdigest()
    else:
        result = subprocess.run(["git", "-C", str(Path(__file__).parent), "rev-parse", "HEAD"],
                                capture_output=True, text=True)
        pin = "source " + result.stdout.strip()
    if not PIN.fullmatch(pin):
        raise Fail("Install a released CLI to pin the Actions workflow or choose --mode local.")
    return pin


def path_for(project):
    path = project.repo / publish.WORKFLOW_DIR / f"release-{project.name}.yml"
    if path.resolve() != path or path.is_symlink():
        raise Fail("The release workflow cannot be a link.")
    return path


def generate(slug, target, *, existing=None):
    publish.check_tag(slug + "/v1", slug)
    pin = _pin(existing)
    if pin.startswith("source "):
        cli = SOURCE.replace("@SHA@", pin.split()[1])
    else:
        _, version, sha = pin.split()
        cli = RELEASE.replace("@SHA@", sha).replace("@VERSION@", version)
    matrix = []
    for arch in target.targets:
        runner = "ubuntu-24.04-arm" if arch == "arm64" else "ubuntu-24.04"
        matrix.append(f"          - {{arch: {arch}, runner: {runner}}}")
    params = (f"--game {slug} --target {target.project} --game-id {target.game_id} "
              f"--targets {','.join(target.targets)} --stage /tmp/stage")
    if "demo" in target.exports:
        params += " --demo"
    container = "" if target.targets == ("web",) else f"    container: {scaffold.SDK}\n"
    return (HEADER + pin + "\n" + WORKFLOW.replace("@CLI@", cli).replace("@SLUG@", slug)
            .replace("@TARGET@", params).replace("@ID@", str(target.game_id)).replace("@DOWNLOAD@", DOWNLOAD)
            .replace("@CONTAINER@", container)
            .replace("@MATRIX@", "\n".join(matrix)).replace("@CHECKOUT@", CHECKOUT))


def _separate(text, slug):
    """Recognize the starter's only push trigger. Unknown YAML requires manual tagging."""
    pattern = r"\non:\n  push:\n    tags: \['((?:[a-z0-9][a-z0-9._-]*/)?)v\*'\]\npermissions:"
    match = re.search(pattern, text)
    if not match or match[1] == slug + "/":
        return False
    # Require the generated first lines. Arbitrary YAML could define
    # another trigger, use anchors or hide literal 'on:' in a scalar.
    if text.startswith(HEADER):
        return text.split("\npermissions:")[0].splitlines()[1:] == [
            f"# Run in a private repository. Restrict {match[1]}v* tags to trusted maintainers.",
            f"name: Release {match[1][:-1]} to itch.io", "on:", "  push:", f"    tags: ['{match[1]}v*']"]
    return text.startswith(scaffold.HEADER.format(prefix=match[1]))


def _preflight(release, target, tag):
    project = release.project
    release.check_clean()
    release.check_committed_manifest()
    workflow = path_for(project).relative_to(project.repo).as_posix()
    config = project.path.relative_to(project.repo).as_posix()
    for path in ("couchmix.json", config, workflow):
        committed = release.git("show", "HEAD:" + path, check=False)
        if committed.returncode or committed.stdout != (project.repo / path).read_text(encoding="utf-8"):
            raise Fail(f"Commit {path} before pushing {tag}.")
    expected = generate(project.name, target, existing=committed.stdout)
    if expected != committed.stdout:
        raise Fail(f"Custom workflow {workflow}. Review all triggers and tag {tag} manually.")
    files = release.git("ls-tree", "-r", "--name-only", "-z", "HEAD", "--", ".github/workflows").stdout
    for path in files.split("\0"):
        if path != workflow and path.lower().endswith((".yml", ".yaml")):
            if not _separate(release.git("show", "HEAD:" + path).stdout, project.name):
                raise Fail(f"{path} may also run on {tag}. Review the triggers and tag manually or use --upload.")
    urls = release.git("remote", "get-url", "--push", "--all", "origin").stdout.splitlines()
    repo = publish.repo_from_remote(urls[0]) if len(urls) == 1 else None
    if not repo:
        raise Fail("Set exactly one GitHub push destination on origin or use --upload.")
    return repo


def tag(args, project, target, tag, report):
    release = publish.Release(args, project)
    release.say(f"Protected Git tag {tag} · private repository · BUTLER_API_KEY in Actions")
    release.warn(f"Confirm your GitHub plan supports private tag rulesets and protects {project.name}/v*. "
                 "An unprotected tag will fail before publication. Use --upload to publish locally instead.")
    report["warnings"] = release.warnings
    if args.dry_run:
        try:
            _preflight(release, target, tag)
        except (OSError, Fail, ValueError) as error:
            report["prerequisites"].append(str(error))
        if not release.gh_cmd:
            report["prerequisites"].append("Install gh to verify repository privacy before pushing a tag.")
        return
    repo = _preflight(release, target, tag)
    data = json.loads(release.gh("api", "--hostname", "github.com", f"repos/{repo}").stdout)
    if (not isinstance(data, dict) or data.get("private") is not True or data.get("fork") is not False
            or str(data.get("full_name")).lower() != repo.lower()):
        raise Fail("Automatic Actions publication requires a private, non-fork GitHub repository. Use --upload.")
    if release.tag_exists(tag):
        raise Fail(f"{tag} already exists. Choose a new version or rerun the existing workflow.")
    release.git("tag", "-a", tag, "-m", tag)
    pushed = release.git("push", "origin", f"refs/tags/{tag}", check=False)
    if pushed.returncode:
        release.git("tag", "-d", tag, check=False)
        raise Fail(f"Git push failed for {tag}. Check the remote before retrying.")
    report["actions"] = f"https://github.com/{repo}/actions"
    release.say(f"Pushed {tag}. Check that the protected tag starts the workflow at {report['actions']}.")


def run(args, project_factory):
    """Internal CLI. Only the package job imports the game's project or runs a build."""
    tag = publish.check_tag(os.environ.get("GITHUB_REF_NAME", ""), args.game)
    if (os.environ.get("GITHUB_REF_PROTECTED") != "true" or os.environ.get("GITHUB_EVENT_NAME") != "push"
            or os.environ.get("GITHUB_REF_TYPE") != "tag" or "/" not in tag):
        raise Fail("itch-ci requires a protected, game-scoped tag push.")
    version = itch.version(tag.split("/")[1])
    exports = {"full": "full"}
    if args.demo:
        exports["demo"] = "demo"
    target = itch_target.Target(args.target, args.game_id, "actions", tuple(args.targets.split(",")), exports)
    cells = target.matrix
    if args.step == "package":
        project = project_factory(".", args.game)
        configured = itch_target.selected(project)
        if (not configured or configured.game_id != args.game_id or configured.project != args.target
                or configured.mode != "actions" or configured.matrix != cells or args.arch not in target.targets):
            raise Fail("The tagged workflow and publishing settings disagree. Review publish-target.")
        selected = [cell for cell in cells if cell[0] == args.arch]
        itch_release.package(project, configured, version, selected, args.stage, sys.stdout)
        return 0
    digest = itch_release.verify(args.game, args.game_id, version, cells, args.stage)
    if args.step == "verify":
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print(f"digest={digest}", file=out)
        return 0
    if os.environ.get("COUCHMIX_MATRIX_DIGEST") != digest or not os.environ.get("BUTLER_API_KEY", "").strip():
        raise Fail("Recheck the validated artifact digest and BUTLER_API_KEY before publishing.")
    with itch_butler.writer(args.game_id):
        result = itch_butler.upload(itch_butler.login(False), target, version, args.stage, cells, sys.stdout)
    return 0 if result["ok"] else 1
