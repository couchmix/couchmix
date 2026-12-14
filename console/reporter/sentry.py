"""Sentry envelopes and the bounded outbox. Only sanitized values enter here."""
import asyncio
import base64
import gzip
from http.client import HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import stat
import time

from .boot_check import atomic_write
from .config import parse_dsn

MAX_ATTACHMENTS = 200_000
MAX_FILES = 10
MAX_BYTES = 3_000_000
TTL = 72 * 3600
BACKOFF = (5, 30, 120, 600)


def synchronized():
    return Path("/run/systemd/timesync/synchronized").exists()


def elapsed():
    # Includes time asleep, but cannot jump with NTP corrections.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def reference(event_id):
    return "CM-" + base64.b32encode(bytes.fromhex(event_id))[:4].decode()


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


def attachments(metrics, timeline, failure):
    # Bound the total *before* compression. Drop whole oldest rows, never
    # truncate a JSON object or a UTF-8 code point.
    evidence = encode(failure)
    if len(evidence) > MAX_ATTACHMENTS - 2:
        raise ValueError("failure metadata exceeded report budget")
    remaining = MAX_ATTACHMENTS - len(evidence)
    rows = [encode(row) for row in metrics]
    while rows and sum(map(len, rows)) + len(rows) + 1 > remaining:
        rows.pop(0)
    samples = b"[" + b",".join(rows) + b"]"
    remaining -= len(samples)
    lines = []
    for entry in reversed(timeline):
        line = encode(entry) + b"\n"
        if len(line) > remaining:
            break
        lines.append(line)
        remaining -= len(line)
    return {"metrics.json": samples, "timeline.jsonl": b"".join(reversed(lines)), "failure.json": evidence}


def envelope(event_id, timestamp, metrics, context, timeline, failure, offline, *, incident_time=None):
    trigger = failure["trigger"]
    hardware, os = context["hardware"], context["os"]
    board = hardware.get("board") or "unknown"
    version = os.get("version") or "unknown"
    reason = failure.get("reason") or trigger
    game = failure.get("game_id") or "unknown"
    fault_key = str(failure.get("rc", "unknown"))
    fault_lib = failure.get("fault_lib")
    # libc delivers SIGABRT for many unrelated game assertions. Keep the
    # original evidence, but group those crashes by the game's call site.
    if failure.get("signal") == "SIGABRT" and (fault_lib or "").startswith("libc.so"):
        fault_lib = None
    if fault_lib:
        fault_key = fault_lib + "+" + failure["fault_offset"]
    elif failure.get("crash_offsets"):
        fault_key = failure["crash_offsets"][0]
    group = {
        "game_failure": ["game-failure", game, reason, fault_key],
        "boot_fault": ["boot-fault", failure.get("unit") or "unknown", board],
        "rollback": ["update-rollback", failure.get("failed_version") or "unknown", board],
        "manual": ["manual-report", event_id],
    }[trigger]
    tags = {"report_ref": reference(event_id), "trigger": trigger, "board": board, "os_version": version,
            "kernel": os.get("kernel"), "slot": os.get("slot"), "reason": reason,
            "game_id": failure.get("game_id"), "game_runtime": failure.get("game_runtime"),
            "fault_lib": fault_lib,
            "throttled": hardware.get("throttled"), "offline_queued": offline}
    channel = os.get("channel")
    # A previous boot has a different monotonic origin. Keep its relative
    # sequence intact, anchoring the last event at the end of this window.
    anchor = incident_time
    if anchor is None or trigger in ("boot_fault", "rollback"):
        anchor = timeline[-1]["t"] if timeline else 0
    crumbs = [{"category": row["service"],
               "message": row["kind"], "data": row} for row in timeline[-100:]]
    event = {"event_id": event_id, "level": "error", "platform": "other",
             "message": "Couchmix " + reason.replace("_", " ") + (" — " + game if game != "unknown" else ""),
             "release": f"couchmix@{version}", "environment": channel if channel in ("stable", "beta") else "dev",
             "tags": {k: str(v) for k, v in tags.items() if v is not None},
             "fingerprint": group, "contexts": {"console": context, "incident": failure},
             "breadcrumbs": {"values": crumbs}}
    # A board without a battery-backed clock can boot months in the past.
    # Until synchronized, use Sentry's receive time and retain relative t.
    if timestamp is not None:
        event["timestamp"] = timestamp
        for crumb in crumbs:
            crumb["timestamp"] = timestamp + (crumb["data"]["t"] - anchor)
    parts = [encode({"event_id": event_id}), encode({"type": "event"}), encode(event)]
    for name, body in attachments(metrics, timeline, failure).items():
        parts.extend([encode({"type": "attachment", "filename": name, "length": len(body),
                              "content_type": "application/x-ndjson" if name.endswith("jsonl") else "application/json"}),
                      body])
    return gzip.compress(b"\n".join(parts) + b"\n", mtime=0)


def post(dsn, event_id, payload):
    """One attempt. Never redirect diagnostics or pass them to a proxy."""
    host, project, key = parse_dsn(dsn)
    client = HTTPSConnection(host, timeout=12)
    try:
        client.request("POST", f"/api/{project}/envelope/", payload, {
            "Content-Type": "application/x-sentry-envelope", "Content-Encoding": "gzip",
            "X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={key}"})
        response = client.getresponse()
        if 200 <= response.status < 300:
            result = json.loads(response.read(1024))
            if isinstance(result, dict) and result.get("id") == event_id:
                return "sent"
        if 400 <= response.status < 500 and response.status not in (408, 425, 429):
            return "failed"
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    finally:
        client.close()
    return "retry"


class Outbox:
    """A single sender owns delivery. Disk operations serialize separately
    from HTTPS, so an unreachable server never holds up the next report.
    """

    def __init__(self, directory, dsn, notify, *, runtime, send=post, clock=time.time, uptime=elapsed,
                 synced=synchronized):
        self.directory, self.dsn, self.notify = directory, dsn, notify
        self.send, self.clock, self.uptime, self.synced = send, clock, uptime, synced
        # /run lasts for this boot, including service restarts. Never put
        # local clock bookkeeping in a Sentry envelope.
        self.times_path = runtime / "couchmix-reporter-times.json"
        try:
            times = json.loads(self.times_path.read_bytes())
        except (OSError, ValueError, RecursionError):
            times = None
        self.times = times if isinstance(times, dict) else {}
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.restored = False
        self.in_flight = None

    def reconnect(self):
        self.restored = True
        self.wake.set()

    def _prune(self, newest=None):
        synced, now, up = self.synced(), self.clock(), self.uptime()
        entries = []
        for path in self.directory.glob("*.env.gz"):
            if re.fullmatch("[0-9a-f]{32}", path.name[:-7]):
                st = path.lstat()
                born = self.times.get(path.name)
                if type(born) in (int, float) and 0 <= born <= up:
                    age = up - born
                    if synced and stat.S_ISREG(st.st_mode) and abs(now - age - st.st_mtime) > 5:
                        # Keep a usable wall timestamp for the *next* boot.
                        os.utime(path, (now - age, now - age), follow_symlinks=False)
                else:
                    # Previous boots are always older than any new entry.
                    # A stale clock cannot tell how long the power was off.
                    age = max(up, now - st.st_mtime) if synced else up
                entries.append((path not in (newest, self.in_flight), age, -st.st_mtime_ns, path, st))
        kept, dropped, size = [], [], 0
        for _, age, _, path, st in sorted(entries):
            if path != self.in_flight and (
                    not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= MAX_BYTES - size
                    or age >= TTL or len(kept) >= MAX_FILES):
                path.unlink(missing_ok=True)
                dropped.append(path.name[:-7])
            else:
                size += st.st_size
                kept.append(path)
        self.times = {p.name: self.times[p.name] for p in kept if p.name in self.times}
        return kept, dropped, synced

    async def _pending(self, newest=None):
        kept, dropped, synced = await asyncio.to_thread(self._prune, newest)
        for event_id in dropped:
            self.notify(event_id, "failed")
        return kept, synced

    async def save(self, event_id, payload):
        async with self.lock:
            path = self.directory / (event_id + ".env.gz")
            self.times[path.name] = self.uptime()
            try:
                await asyncio.to_thread(atomic_write, self.times_path, encode(self.times))
                await asyncio.to_thread(atomic_write, path, payload)
            except OSError:
                self.times.pop(path.name, None)
                raise
            kept, _ = await self._pending(path)
            if path not in kept:
                raise OSError("Report could not be retained")
        self.wake.set()

    async def _attempt(self):
        async with self.lock:
            paths, synced = await self._pending()
            if not paths:
                return "empty"
            # Check the TTL of a previous boot's reports with a trusted
            # clock before sending them. New reports can proceed immediately.
            path = next((p for p in reversed(paths) if p.name in self.times or synced), None)
            if path is None:
                return "retry"
            payload = await asyncio.to_thread(path.read_bytes)
            self.in_flight = path
        event_id = path.name[:-7]
        try:
            result = await asyncio.to_thread(self.send, self.dsn, event_id, payload)
            if result == "retry":
                self.notify(event_id, "retry")
            else:
                async with self.lock:
                    await asyncio.to_thread(path.unlink, missing_ok=True)
                    self.times.pop(path.name, None)
                    self.in_flight = None
                    self.notify(event_id, result)
            return result
        finally:
            if self.in_flight == path:
                self.in_flight = None

    async def run(self):
        retries = 0
        while True:
            self.wake.clear()
            if self.restored:
                retries, self.restored = 0, False
            try:
                result = await self._attempt()
            except OSError:
                result = "retry"
            if result == "retry":
                delay = BACKOFF[min(retries, len(BACKOFF) - 1)]
                retries += 1
                try:
                    await asyncio.wait_for(self.wake.wait(), delay)
                except TimeoutError:
                    pass
            else:
                retries = 0
                if result == "empty":
                    await self.wake.wait()
