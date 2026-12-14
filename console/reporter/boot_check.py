"""Fault evidence saved by the existing user reboot unit and A/B updater.

The end of a log, an absent shutdown marker, and the watchdog status are
never evidence of a fault. The boot identifier is local to log selection.
"""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path


def atomic_write(path, data):
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def reboot(log):
    try:
        with log.open("rb") as stream:
            end = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, end - 4096))
            lines = stream.read(4096).splitlines(keepends=True)
    except OSError:
        return None
    if not lines:
        return None
    line = lines[-1]
    match = re.fullmatch(
        rb"\S+ rebooting: (couchmix-(?:launcher|supervisor)\.service) failed repeatedly"
        rb"(?: boot=([0-9a-f]{32}))?\n", line)
    if not match:
        return None
    unit, boot_id = match.groups()
    return {"id": f"{end}-{hashlib.sha256(line).hexdigest()}", "unit": unit.decode(),
            "previous_boot_id": boot_id.decode() if boot_id else None}


class Faults:
    def __init__(self, results):
        self.path = results / "reporter/seen-state.json"
        try:
            seen = json.loads(self.path.read_bytes())
        except (OSError, ValueError, RecursionError):
            seen = None
        self.seen = seen if isinstance(seen, dict) else {}
        self.boot = reboot(results / "reboot.log")
        if self.boot and self.boot["id"] == self.seen.get("boot"):
            self.boot = None
        self.rollback = None

    def update(self, update):
        # The updater's attempt UUID distinguishes repeated trials of the
        # same version even on boards with no reliable clock until online.
        record = update.get("rollback")
        if isinstance(record, dict) and record.get("failed_version") and not record.get("seen"):
            self.rollback = [record["failed_version"], record.get("attempt")]
        else:
            self.rollback = None

    def status(self):
        sent = self.rollback and self.rollback == self.seen.get("rollback")
        return {"boot_fault": {k: self.boot[k] for k in ("id", "unit")} if self.boot else None,
                "rollback_sent": self.rollback[0] if sent else None}

    def acknowledge(self, key, identity):
        self.seen[key] = identity
        if key == "boot" and self.boot and self.boot["id"] == identity:
            self.boot = None
        atomic_write(self.path, json.dumps(self.seen).encode())
