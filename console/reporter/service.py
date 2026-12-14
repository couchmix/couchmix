"""Private launcher socket, read-only service subscriptions and report assembly.

The launcher sends status on connect. Only an explicit report command can
create an upload. The queued reply precedes a separate delivery notification.
"""
import asyncio
from collections import deque
import json
import os
import time
import uuid

from . import bundle, config, sentry
from .boot_check import Faults
from .recorder import Recorder

GAME_FIELDS = ("game", "launch_id", "game_channel", "game_version", "game_runtime")
FAILURE_FIELDS = GAME_FIELDS + ("t", "reason", "rc", "ran_s", "memory_peak", "tasks_peak",
                                 "tasks_refused", "consecutive_failures", "detail",
                                 "crash_offsets", "fault_lib", "fault_offset")
ACTIONABLE = {"crashed", "oom", "tasks_max", "quit_timeout", "jail_failed", "web_runtime_failed",
              "disk_error", "repeated_failures", "missing_library", "bad_elf", "bad_exec",
              "bad_tree", "malformed"}


def select(msg, keys):
    return {key: msg[key] for key in keys if key in msg}


async def messages(reader):
    while line := await reader.readline():
        if line.endswith(b"\n"):
            msg = json.loads(line)
            if isinstance(msg, dict):
                yield msg


class Reporter:
    def __init__(self, results, runtime, dsn, *, send=sentry.post):
        self.results, self.runtime = results, runtime
        self.socket = runtime / "couchmix-reporter.sock"
        self.clients = set()
        self.requests = asyncio.Lock()
        self.system, self.info, self.update, self.active = {}, {}, {}, {}
        self.online, self.restricted = None, True
        self.failures = deque(maxlen=5)
        self.enabled = False
        if dsn:
            try:
                config.parse_dsn(dsn)
            except ValueError:
                return
            self.enabled = True
            self.faults = Faults(results)
            self.recorder = Recorder()
            self.outbox = sentry.Outbox(results / "reporter/queue", dsn, self.delivery, runtime=runtime, send=send)

    def status(self):
        return {"enabled": True, **self.faults.status()} if self.enabled else {"enabled": False}

    def publish(self, **message):
        line = sentry.encode(message) + b"\n"
        for writer in list(self.clients):
            if writer.is_closing() or writer.transport.get_write_buffer_size() > 65536:
                writer.close()
                self.clients.discard(writer)
            else:
                writer.write(line)

    def delivery(self, event_id, state):
        self.publish(event="delivery", event_id=event_id, state=state)

    def on_system(self, msg):
        if msg.get("reply_to") == "info" and msg.get("ok"):
            self.info.update(select(msg, ("versions", "device", "throttled", "temperature_c", "uptime_s")))
        if msg.get("event") == "system":
            self.system = select(msg, ("device", "display", "sound", "network"))
            net = msg.get("network")
            online = isinstance(net, dict) and net.get("connectivity") == "full"
            if online and not self.online:
                self.outbox.reconnect()
            self.online = online

    def on_supervisor(self, msg):
        event = msg.get("event")
        status = msg.get("reply_to") == "status" and msg.get("ok")
        if status or event == "system_update":
            upd = msg.get("update")
            self.update = upd if isinstance(upd, dict) else {}
            before = self.faults.rollback
            self.faults.update(self.update)
            if self.faults.rollback != before:
                self.publish(event="report_status", **self.status())
        if status or event == "hardware_changed":
            self.info.update(select(msg, ("hardware", "slots")))
        if status or event in ("state", "parental"):
            policy = msg.get("parental")
            if isinstance(policy, dict):
                self.restricted = policy.get("enabled") is not False and policy.get("unlocked") is not True
            if status or event == "state":
                self.active = select(msg, GAME_FIELDS)
        if event in ("terminated", "rejected") and msg.get("reason") in ACTIONABLE:
            # Snapshot at the incident. The player can leave the prompt open
            # longer than the sampling window. No flash writes on this path.
            self.failures.append((select(msg, FAILURE_FIELDS), self.snapshot()))

    def snapshot(self):
        return (sentry.elapsed(), self.recorder.snapshot(), self.system, self.info.copy(), self.update)

    async def follow(self, name, cmd, receive):
        while True:
            writer = None
            try:
                reader, writer = await asyncio.open_unix_connection(self.runtime / name, limit=8 << 20)
                writer.write(sentry.encode({"cmd": cmd}) + b"\n")
                async for msg in messages(reader):
                    receive(msg)
            except (OSError, ValueError, TypeError, KeyError, RecursionError):
                pass
            finally:
                if writer:
                    writer.close()
                if cmd == "status":
                    self.restricted, self.active = True, {}
                else:
                    self.online = None
            await asyncio.sleep(1)

    async def sample(self):
        while True:
            start = time.monotonic()
            await asyncio.to_thread(self.recorder.sample)
            await asyncio.sleep(max(0, 1 - (time.monotonic() - start)))

    def prepare(self, msg):
        trigger = msg.get("trigger")
        incident = {"trigger": trigger, "t": time.monotonic()}
        ack = None
        if trigger == "game_failure":
            for failure, snapshot in reversed(self.failures):
                if all(failure.get(k) == msg.get(k) for k in ("game", "reason", "launch_id")):
                    return {**incident, **failure}, snapshot, None
            # The reporter may have reconnected after the launcher received
            # the failure. Use the launcher's identifiers, never its free text.
            if not isinstance(msg.get("reason"), str) or msg["reason"] not in ACTIONABLE:
                raise ValueError("invalid reason")
            incident.update(select(msg, ("game", "reason", "launch_id")))
        elif trigger == "boot_fault" and self.faults.boot and msg.get("fault_id") == self.faults.boot["id"]:
            incident.update(self.faults.boot)
            ack = ("boot", self.faults.boot["id"])
        elif (trigger == "rollback" and self.faults.rollback and not self.faults.status()["rollback_sent"]
              and msg.get("failed_version") == self.faults.rollback[0]):
            incident["failed_version"], incident["trial_attempt"] = self.faults.rollback
            ack = ("rollback", self.faults.rollback)
        elif trigger == "manual" and not self.restricted and msg.get("restricted") is False:
            if self.active.get("game") == msg.get("game") or not msg.get("game"):
                incident.update(self.active)
            else:
                incident["game"] = msg["game"]
        else:
            raise ValueError("invalid request")
        return incident, self.snapshot(), ack

    def assemble(self, event_id, incident, snapshot, offline):
        captured, metrics, system, info, update = snapshot
        timestamp = time.time() - (sentry.elapsed() - captured) if sentry.synchronized() else None
        if incident["trigger"] in ("boot_fault", "rollback"):
            metrics = []
        context, timeline, failure = bundle.build(self.results, metrics, system, info, update, incident)
        return sentry.envelope(event_id, timestamp, metrics, context, timeline, failure, offline,
                               incident_time=incident["t"])

    async def handle(self, msg, writer):
        cmd = msg.get("cmd")
        reply = {"reply_to": cmd, "request_id": msg.get("request_id"), "ok": False}
        ack = None
        try:
            if cmd == "status":
                reply.update(ok=True, **self.status())
            elif self.enabled and cmd == "dismiss_boot" and self.faults.boot:
                if msg.get("fault_id") == self.faults.boot["id"]:
                    ack = ("boot", self.faults.boot["id"])
                    reply.update(ok=True)
            elif self.enabled and cmd == "report":
                incident, snapshot, ack = self.prepare(msg)
                event_id = uuid.uuid4().hex
                payload = await asyncio.to_thread(self.assemble, event_id, incident, snapshot, self.online is False)
                await self.outbox.save(event_id, payload)
                restricted = self.restricted or msg.get("restricted") is not False
                reply.update(ok=True, state="queued", offline=self.online is False,
                             event_id=event_id, ref=sentry.reference(event_id),
                             qr_url=None if restricted else config.REPORT_URL + "#id=" + event_id)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            ack = None
        writer.write(sentry.encode(reply) + b"\n")
        if ack:
            try:
                await asyncio.to_thread(self.faults.acknowledge, *ack)
            except OSError:
                pass  # Full disk. Keep the acknowledgment for this session.
            self.publish(event="report_status", **self.status())

    async def client(self, reader, writer):
        self.clients.add(writer)
        try:
            async for msg in messages(reader):
                async with self.requests:
                    await self.handle(msg, writer)
                await writer.drain()
        except (OSError, ValueError, RecursionError):
            pass
        finally:
            self.clients.discard(writer)
            writer.close()

    async def run(self):
        server = await asyncio.start_unix_server(self.client, self.socket, limit=8192)
        self.socket.chmod(0o600)
        async with server, asyncio.TaskGroup() as group:
            if self.enabled:
                group.create_task(self.sample())
                group.create_task(self.follow("couchmix.sock", "status", self.on_supervisor))
                group.create_task(self.follow("couchmix-system.sock", "info", self.on_system))
                group.create_task(self.outbox.run())
            await server.serve_forever()
