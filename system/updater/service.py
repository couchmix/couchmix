"""Root-owned A/B transaction journal and fixed systemd unit actions."""
import fcntl
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import tempfile
import uuid

import apply
import board_slot
import earlyboot
from artifacts import semver_key
from device import load_profile

STATE = apply.CONTROL / "state.json"
RELEASE = Path("/etc/couchmix-release")
REPAIRED = Path("/boot/couchmix-card/couchmix-repaired")
HEALTH = "/usr/local/lib/couchmix-updater/healthcheck.py"
IN_FLIGHT = ("installing", "pending_boot", "verifying")


def save(state, /, **changes):
    state.update(changes)
    data = (json.dumps(state, sort_keys=True) + "\n").encode()
    fd, tmp = tempfile.mkstemp(dir=STATE.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, STATE)
        directory = os.open(STATE.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)


def load():
    try:
        return json.loads(STATE.read_bytes())
    except FileNotFoundError:
        return {"state": "idle", "rollback_target": None}


def release():
    result = apply.release_fields(RELEASE)
    if (result.get("BOARD") != load_profile()["board"] or result.get("LAYOUT") != "ab" or
            semver_key(result.get("VERSION")) is None or result.get("SLOT") not in ("A", "B")):
        raise ValueError("console does not have the supported A/B layout")
    return result


def health(*args, timeout=90):
    # The user's sockets, DBus and readiness file are all read as that user.
    # No content from the session is executed or opened with root privileges.
    uid = pwd.getpwnam("couchmix").pw_uid
    rt = f"/run/user/{uid}"
    result = subprocess.run(
        ["runuser", "-u", "couchmix", "--", "env", "-i", "PATH=/usr/bin:/bin",
         f"XDG_RUNTIME_DIR={rt}", f"DBUS_SESSION_BUS_ADDRESS=unix:path={rt}/bus",
         "/usr/bin/python3", "-I", HEALTH, *args], check=False,
        capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise ValueError("console health check: " + result.stderr.strip()[:240])
    return result.stdout


def policy(state, info):
    if state["state"] in IN_FLIGHT or info["trial"]:
        raise ValueError("an update is already in progress")
    if (Path("/etc/couchmix/devmode-setup-sh").exists() or Path("/run/couchmix-dev-override").exists()
            or os.path.ismount("/opt/couchmix")):
        raise ValueError("dev_override")
    if not Path("/data").is_mount():
        raise ValueError("persistent DATA partition is not mounted")


def start_trial(state, current, other, version, revision, baseline, *, rollback):
    # Older slots check every saved key. Store the display audio observation
    # under its original name so those slots can still confirm a rollback.
    if "display_audio_sink" in baseline:
        baseline["hdmi_audio_sink"] = baseline.pop("display_audio_sink")
    save(state, state="pending_boot", target_version=version, target_revision=revision, target_slot=other,
         previous_version=current["VERSION"], previous_revision=current["REVISION"], previous_slot=current["SLOT"],
         rollback_target=None, pre_boot_hw=baseline, manual_rollback=rollback, commit_intent=False,
         reason=None, progress=1.0)
    # Both board backends check active/committed slot agreement before arming
    # the other slot and requesting reboot (Pi passes the firmware tryboot arg).
    try:
        board_slot.run("trial")
    except subprocess.CalledProcessError as error:
        # Shutdown may already be in progress. The next boot reconciles this
        # durable intent against the firmware and the actual mounted root.
        if error.returncode != -signal.SIGTERM:
            raise


def install(state, current, other):
    with apply.verified_bundle(current) as (manifest, bundle):
        baseline = json.loads(health("baseline", timeout=20))
        profile = load_profile()
        devices = apply.inactive_devices(profile, other)
        if profile["boot"]["backend"] in ("uefi-grub", "rk-uboot"):
            board_slot.prepare_update()
        save(state, state="installing", attempt=str(uuid.uuid4()), target_version=manifest["version"],
             target_slot=other, rollback_target=None, failed_version=None, reason=None, progress=0.0)
        def progress(frac):
            if frac - state["progress"] >= 0.05:
                save(state, progress=round(frac, 3))

        apply.write_devices(bundle, devices, other, progress)
        apply.check_written(devices, profile, other, manifest)
    # A signed, slot-specific root and boot were flushed and unmounted. If
    # power fails before this point the bootloader still selects the old root.
    for name in ("bundle.tar.zst", "manifest.json", "manifest.json.sig"):
        (apply.STAGE / name).unlink(missing_ok=True)
    start_trial(state, current, other, manifest["version"], manifest["revision"], baseline, rollback=False)


def manual_rollback(state, current, other):
    target = state.get("rollback_target")
    if not target or target != state.get("previous_version") or state.get("previous_slot") != other:
        raise ValueError("no valid previous release")
    manifest = {"version": target, "revision": state["previous_revision"]}
    profile = load_profile()
    apply.check_written(apply.inactive_devices(profile, other), profile, other, manifest)
    baseline = json.loads(health("baseline", timeout=20))
    # Keep the committed journal in memory until the firmware accepts the
    # request. On refusal, dispatch can persist the failure and the complete
    # prior rollback identity. A process lost in shutdown leaves pending_boot
    # on disk and the next boot resolves which slot was actually selected.
    attempt = dict(state, attempt=str(uuid.uuid4()))
    start_trial(attempt, current, other, target, manifest["revision"], baseline, rollback=True)


def finish(state):
    previous = state["previous_version"]
    rollback_target = previous if semver_key(previous) < semver_key(state["target_version"]) else None
    save(state, state="idle", rollback_target=rollback_target, failed_version=None, reason=None,
         progress=None, commit_intent=False)
    earlyboot.CONFIRMED.touch()
    earlyboot.TRIAL_FLAG.unlink(missing_ok=True)
    subprocess.run(["systemctl", "--no-block", "stop", "couchmix-update-deadline.service"], check=False)


def reconcile(state, current, info):
    if not info["trial"] and REPAIRED.exists():
        with REPAIRED.open("rb") as f:
            repaired = f.read(128)
        if repaired == (current["VERSION"] + "\n").encode("ascii"):
            state.clear()
            save(state, state="idle", rollback_target=None, installed_version=current["VERSION"])
            REPAIRED.unlink()
            directory = os.open(REPAIRED.parent, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
            return
    if state["state"] == "installing":
        save(state, state="error", reason="Install was interrupted", progress=None, rollback_target=None)
    elif state["state"] in ("pending_boot", "verifying"):
        if current["SLOT"] != state["target_slot"]:
            why = state.get("reason") or "Trial slot did not confirm before reboot"
            save(state, state="rolled_back", failed_version=state["target_version"], reason=why,
                 rollback_reason=why, rolled_back_to=current["VERSION"], seen=False,
                 rollback_target=None, progress=None)
        elif (current["VERSION"], current["REVISION"]) != (state["target_version"], state["target_revision"]):
            raise ValueError("running release differs from pending release")
        elif not info["trial"] and state.get("commit_intent"):
            # The board selector reached stable storage before our journal did.
            finish(state)
        elif not info["trial"]:
            raise ValueError("expected a bootloader trial")
        else:
            print(f"Checking trial slot {current['SLOT']} version {current['VERSION']}", flush=True)
            save(state, state="verifying")
            health("soak", current["VERSION"], current["REVISION"], json.dumps(state["pre_boot_hw"]), timeout=140)
            save(state, commit_intent=True)
            print(f"Committing slot {current['SLOT']} to boot selector", flush=True)
            board_slot.run("confirm")
            finish(state)
    elif info["trial"]:
        raise ValueError("trial without a matching install request")
    elif not STATE.exists():
        save(state, installed_version=current["VERSION"])


def dispatch(action):
    current = release()
    if not Path("/data").is_mount():
        raise ValueError("persistent DATA partition is not mounted")
    apply.CONTROL.mkdir(mode=0o755, exist_ok=True)
    with (apply.CONTROL / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "boot" and load_profile()["install"]["method"] == "fastboot":
            if board_slot.finish_repair(current):
                # The old selector booted B or consumed a stale trial. Let
                # the clean A boot reconcile the journal without a deadline.
                subprocess.run(["systemctl", "reboot"], check=True)
                return
        state = load()
        info = board_slot.boot_status()
        if current["SLOT"] != info["running"]:
            raise ValueError("mounted root does not match bootloader selection")
        other = "B" if current["SLOT"] == "A" else "A"
        if action in ("mark-bad", "fallback"):
            if not info["trial"]:
                raise ValueError("no unconfirmed trial to mark bad")
            save(state, reason="Trial marked bad")
            earlyboot.keep_journal()
            subprocess.run(["systemctl", "reboot"], check=True)
            return
        if action == "confirm" and not info["trial"]:
            raise ValueError("no unconfirmed trial to confirm")
        if action in ("boot", "confirm"):
            try:
                if action == "boot" and not info["trial"] and load_profile()["boot"]["backend"] in ("uefi-grub", "rk-uboot"):
                    # A previous confirm can lose power between the primary and
                    # backup writes, even though the firmware already committed.
                    board_slot.heal_committed(info["default"])
                reconcile(state, current, info)
            except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
                if not info["trial"]:
                    raise
                # A crash after the FAT commit is recovered by reconcile.
                reason = str(error)[:400]
                print(f"Trial failed: {reason}", flush=True)
                save(state, reason=reason)
                earlyboot.keep_journal()
                subprocess.run(["systemctl", "reboot"], check=True)
            return
        policy(state, info)
        try:
            if action == "install":
                install(state, current, other)
            elif action == "rollback":
                manual_rollback(state, current, other)
        except Exception as error:
            save(state, state="error", reason=str(error)[:400], progress=None)
            raise


def main(action):
    if action == "status":
        print(json.dumps({**load(), **board_slot.boot_status()}))
    elif action in ("install", "rollback", "boot", "confirm", "mark-bad", "fallback"):
        dispatch(action)
    else:
        raise ValueError("unknown update operation")
