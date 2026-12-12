"""Creator-only Butler boundary. Machine responses are never echoed to a console or CI log."""

from contextlib import contextmanager
from http.client import HTTPException
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.request import Request, build_opener

from cli_common import Fail, say, state_path
from library import itch
from library.catalog import load_json


def _credential_file():
    # Butler 15.32 accepts an explicit keyfile via XDG_CONFIG_PATH.
    if path := os.environ.get("XDG_CONFIG_PATH"):
        return Path(path)
    base = "Library/Application Support" if sys.platform == "darwin" else ".config"
    path = Path.home() / base / "itch" / "butler_creds"
    if sys.platform.startswith("linux") and (config := os.environ.get("XDG_CONFIG_HOME")):
        candidate = Path(config) / "itch" / "butler_creds"
        if candidate.is_absolute() and (candidate.is_file() or not path.is_file()):
            return candidate
    return path


def _environment():
    env = os.environ.copy()
    key = env.pop("BUTLER_API_KEY", "").strip()
    if key:
        env["BUTLER_API_KEY"] = key
    else:
        env["XDG_CONFIG_PATH"] = str(_credential_file())
    return env


def credentials():
    if key := os.environ.get("BUTLER_API_KEY", "").strip():
        return key
    path = _credential_file()
    if path.is_file():
        return path.read_text(encoding="utf-8").strip() or None
    return None


def verify_draft(address, number, *, optional=False):
    """Confirm the dashboard ID against creator metadata, never a draft share URL."""
    key = credentials()
    if not key and optional:
        return
    if not key:
        raise Fail("Run butler login to verify this draft.")
    req = Request(f"{itch.API}/games/{number}", headers={"Authorization": key, "Accept": "application/vnd.itch.v2"})
    try:
        with build_opener(itch.NoRedirect()).open(req, timeout=15) as response:
            raw = response.read(256 * 1024 + 1)
        if len(raw) > 256 * 1024:
            raise ValueError
        game = load_json(raw)["game"]
        if (itch.numeric_id(game["id"]) and game["id"] == number
                and game["url"] == itch.project_url(address)):
            return
    except (OSError, ValueError, TypeError, KeyError, HTTPException):
        pass
    raise Fail("Cannot verify the draft ID and URL. Check creator access, or publish the page with uploads hidden.")


def offer_login(binary):
    try:
        answer = input("Run butler login? [y/N] ")
    except EOFError:
        return
    if answer.strip().lower() in ("y", "yes"):
        subprocess.run([binary, "login"], env=_environment())


def login(interactive):
    binary = shutil.which("butler")
    if not binary:
        raise Fail("Install Butler 15.32.0 or newer and run butler login.")
    if not credentials():
        if interactive:
            offer_login(binary)
        if not credentials():
            raise Fail("Run butler login or set BUTLER_API_KEY.")
    return binary


@contextmanager
def writer(number):
    """Cross-checkout exclusion on this host. Actions also serializes per ID."""
    path = Path(state_path(f"itch-publish-{number}.lock"))
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a+b") as f:
        f.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Fail("Another release is already publishing to this project.") from None
        yield


def _run(binary, command, *args):
    try:
        result = subprocess.run([binary, "--json", command, *args], stdin=subprocess.DEVNULL, env=_environment(),
                                capture_output=True, timeout=60 if command == "status" else 3600)
        if not result.returncode:
            events = (load_json(line) for line in result.stdout.splitlines() if line.strip())
            values = [item["value"] for item in events if item.get("type") == "result"]
            if len(values) == 1 and isinstance(values[0], dict):
                return values[0]
    except (ValueError, OSError, AttributeError, KeyError, subprocess.TimeoutExpired):
        pass
    raise Fail(f"Butler {command} failed or returned an ambiguous result. Check login, version and remote builds.")


def _status(binary, number):
    # Butler accepts a numeric project as a target. A slug transfer between
    # resolving the page and pushing must never redirect a private build.
    value = _run(binary, "status", str(number))
    # Pinned Butler echoes spec.Target as a string. Never accept a name
    # or a different project in place of the number we supplied.
    if (value.get("target") != str(number) or "channels" not in value
            or value["channels"] is not None and not isinstance(value["channels"], list)):
        raise Fail("Unexpected Butler project or channel list.")
    rows = {}
    for channel in value["channels"] or []:
        name = channel.get("name") if isinstance(channel, dict) else None
        if not isinstance(name, str) or not name or name in rows:
            raise Fail("Ambiguous channel in Butler status.")
        rows[name] = channel
        if name not in itch.CHANNELS:
            continue
        if not itch.numeric_id(channel.get("uploadId")):
            raise Fail(f"Verify {name} on the itch.io dashboard before publishing.")
        for key in ("head", "pending"):
            if channel.get(key) is not None:
                build = channel[key]
                if (not isinstance(build, dict) or not itch.numeric_id(build.get("id"))
                        or build.get("state") not in ("started", "queued", "processing", "completed", "failed")
                        or build.get("userVersion") is not None and not isinstance(build["userVersion"], str)):
                    raise Fail(f"Ambiguous {name} build identity. Check the creator dashboard.")
    return rows


def _same(binary, destination, folder, build_id):
    # Version labels are mutable. Butler compares the staged directory to
    # the remote signature, and tells us exactly which build it compared.
    result = _run(binary, "push-preview", str(folder), destination)
    counts = result.get("comparison")
    return (result.get("channel") == destination.split(":")[1]
            and result.get("hasParent") is True and result.get("parentBuildId") == build_id
            and isinstance(counts, dict) and counts.get("same") == 2
            and all(counts.get(field) == 0 for field in ("new", "modified", "deleted")))


def _receipt(binary, destination, version, folder, channel, row):
    for key in ("pending", "head"):
        build = channel.get(key)
        if not build or build["state"] == "failed":
            continue
        if key == "pending" or build["state"] != "completed":
            row.update(status="pending", build_id=build["id"])
            raise Fail(f"{destination} is still processing. Check the dashboard before retrying.")
        if build.get("userVersion") == version:
            if not _same(binary, destination, folder, build["id"]):
                raise Fail(f"{destination} already has different bytes at this version. Choose a new version.")
            row.update(status="completed", build_id=build["id"], unchanged=True)
            return True
    return False


def _summary(number, rows, stream):
    lines = ["Couchmix publication"]
    for row in rows:
        identity = f" (build {row['build_id']})" if "build_id" in row else ""
        unchanged = " · unchanged" if row.get("unchanged") else ""
        lines.append(f"- {row['channel']}: {row['status']}{identity}{unchanged}")
    created = [row for row in rows if row.get("hidden")]
    if created:
        lines += ["", "New hidden uploads", f"1. Open Edit game at https://itch.io/game/edit/{number} "
                  "(or Creator dashboard → Edit game)."]
        lines += [f"   - {row['channel']} ({itch.CHANNELS[row['channel']][1]})" for row in created]
        lines += ["2. Keep full files at the project price. Mark only demos as free demos.",
                  "3. Check visibility, unhide the intended uploads and test as a separate non-owner. "
                  "Repeat for new CPUs or demos."]
    lines += ["", "Use couchmix submit for a new listing or changed metadata. Version updates need no catalog PR."]
    text = "\n".join(lines)
    say(text, stream)
    if os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as output:
            print(text, file=output)
    return text


def upload(binary, target, version, stage, cells, stream):
    number = target.game_id
    try:
        info = itch.Source().resolve(target.project)
    except itch.Missing:
        verify_draft(target.project, number)
    else:
        if info["game_id"] != number:
            raise Fail("The destination game ID has changed. Reconfigure the publishing target.")
    rows = [{"channel": itch.channel(*cell), "status": "unattempted"} for cell in cells]
    report = {"ok": True, "uploads": rows}
    channels = _status(binary, number)
    try:
        for cell, row in zip(cells, rows):
            name = row["channel"]
            destination = f"{number}:{name}"
            folder = stage.joinpath(*cell)
            previous = channels.get(name)
            if previous and _receipt(binary, destination, version, folder, previous, row):
                continue
            flags = [] if previous else ["--hidden"]
            try:
                value = _run(binary, "push", str(folder), destination, "--userversion", version, *flags)
                if (value.get("channel") != name or not itch.numeric_id(value.get("buildId"))
                        or value.get("skipped") is not False or value.get("dryRun") is not False):
                    raise Fail("Ambiguous Butler upload receipt.")
            except Fail as error:
                # A timeout can follow a successful push. Never retry it
                # blindly or miss a first upload's visibility instructions.
                try:
                    remote = _status(binary, number).get(name)
                    if remote:
                        row["hidden"] = previous is None
                        if _receipt(binary, destination, version, folder, remote, row):
                            continue
                except Fail as check:
                    raise Fail(f"{error} {check}") from None
                raise
            row.update(status="completed", build_id=value["buildId"], hidden=previous is None)
    except Fail as error:
        if row["status"] == "unattempted":
            row["status"] = "failed"
        report.update(ok=False, error=str(error))
        say(str(error), stream)
    report["summary"] = _summary(number, rows, stream)
    return report
