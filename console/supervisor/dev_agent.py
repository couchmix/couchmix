"""The console-installed, forced SSH command for game development.

Run in isolated mode. The laptop speaks a small framed protocol on stdin.
The key's credential and the private supervisor connection never cross it.
"""
import json
import os
from pathlib import Path
import queue
import socket
import sys
import threading

# -I deliberately excludes the working directory and user site packages.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from supervisor import guest_agent as guest  # noqa: E402

MAX_REQUEST = 8 << 20
MAX_LOG = 128 << 10


class Link:
    """One supervisor socket for the lifetime of this SSH command.

    Read replies even while stdin is idle, mid-upload or stdout is blocked.
    The supervisor closes the socket to invalidate a watch. Never reconnect.
    """
    def __init__(self, credential):
        self.socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.socket.connect(guest.sock_path())
        self.replies = queue.SimpleQueue()
        self.out = queue.Queue(maxsize=64)
        self.awake = guest.Awake()
        threading.Thread(target=self.write, daemon=True).start()
        threading.Thread(target=self.read, daemon=True).start()
        self.arch = self.call("attach", credential=credential)["arch"]

    def write(self):
        while True:
            message = self.out.get()
            if message is None:
                self.out.task_done()
                return
            try:
                guest.emit(message)
            except OSError:
                os._exit(1)
            self.out.task_done()

    def send(self, msg):
        try:
            self.out.put_nowait(msg)
        except queue.Full:
            os._exit(1)

    def read(self):
        try:
            with self.socket.makefile("rb") as stream:
                for line in stream:
                    msg = json.loads(line)
                    self.awake.seen(msg)
                    if msg.get("reply_to") == "development":
                        self.replies.put(msg)
                    elif (msg.get("event") in ("state", "terminated", "rejected")
                          and str(msg.get("game")).startswith("dev:")):
                        self.send({"sup": {k: msg[k] for k in ("event", "game", "state", "reason", "playtest_summary")
                                           if k in msg}})
                        if msg["event"] == "terminated":
                            self.send({"sup": {"event": "state", "state": "idle", "game": None}})
        finally:
            # A forced disconnect must interrupt a stalled upload, too.
            # An abandoned temporary stage is collected at next sync or boot.
            os._exit(1)

    def call(self, op, **args):
        request = {"cmd": "development", "op": op, **args}
        self.socket.sendall((json.dumps(request) + "\n").encode())
        reply = self.replies.get()
        if not reply.get("ok"):
            raise ValueError(reply.get("error", "Operation refused."))
        return reply

    def control(self, msg):
        cmd = msg.get("cmd")
        if cmd not in ("status", "launch", "quit", "home"):
            raise ValueError("Unsupported playtest operation.")
        args = {"id": msg.get("id")} if cmd == "launch" else {}
        if cmd == "launch":
            self.awake.launching(msg.get("id"))
        if cmd == "launch" and "dev_players" in msg:
            args["dev_players"] = msg["dev_players"]
        if cmd == "launch" and "dev_hardware" in msg:
            args["dev_hardware"] = msg["dev_hardware"]
        try:
            result = self.call(cmd, **args)
            fields = ("state", "game", "guest", "preparing", "uptime_s",
                      "multi_profile_sessions", "dev_hardware_overrides") if cmd == "status" else ()
            reply = {"ok": True, **{k: result[k] for k in fields if k in result}}
        except ValueError as exc:
            reply = {"ok": False, "error": str(exc)}
        self.send({"sup": {"reply_to": cmd, **reply}})


def ticks(pid):
    # PID reuse between sampling and returning the result must not expose
    # another process, including a subsequent GitHub game.
    try:
        return int(Path("/proc", str(pid), "stat").read_text().rsplit(")", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def stats(link):
    game = link.call("stats")
    pid, start = game.get("pid"), game.get("ticks")
    if pid and start and ticks(pid) == start:
        result = {"memory": guest.game_memory(pid), "cpu_seconds": guest.scope_cpu(pid),
                  "gpu_bytes": guest.game_gpu_memory(pid)}
        if ticks(pid) == start and link.call("stats") == game:
            return result
    return {"memory": None, "cpu_seconds": None, "gpu_bytes": None}


class PlaytestLog:
    def __init__(self):
        self.path = None
        self.offset = 0

    def read(self, link, lines):
        if type(lines) is not int or not 0 <= lines <= 500:
            raise ValueError("Request between 0 and 500 lines.")
        # Only the supervisor supplies a log path, recorded at dev launch.
        path = link.call("logs").get("log")
        if not path:
            return []
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return []
        with os.fdopen(fd, "rb") as stream:
            size = os.fstat(fd).st_size
            initial = self.path is None
            if path != self.path or self.offset > size:
                self.path, self.offset = path, 0
            stream.seek(max(self.offset, size - MAX_LOG))
            data = stream.read(MAX_LOG)
            self.offset = stream.tell()
        text = data.decode(errors="replace").splitlines()
        if initial:
            return text[-lines:] if lines else []
        return text[-500:]


def publish(sync, link, msg):
    if not sync.stage or sync.missing or sync.accepted:
        raise ValueError("Incomplete deployment.")
    for _, _, _, fd in os.fwalk(sync.stage, topdown=False):
        os.fsync(fd)
    title, pinned = msg.get("title"), msg.get("pinned")
    if not isinstance(title, str) or not 0 < len(title) <= 256 or type(pinned) is not bool:
        raise ValueError("Invalid game metadata.")
    # During the exchange the stage may hold the previous live tree. If our
    # wait is interrupted, leave cleanup to the supervisor or the next sync.
    sync.keep_stage = True
    try:
        link.call("publish", slug=sync.dest.name, stage=sync.stage.name, title=title, pinned=pinned)
    except ValueError:  # The supervisor has replied and completed rollback.
        sync.keep_stage = False
        raise
    sync.keep_stage = False
    sync.accepted = True


def serve(link, stream):
    sync, log = guest.Sync(), PlaytestLog()
    try:
        while line := stream.readline(MAX_REQUEST + 1):
            if len(line) > MAX_REQUEST or not line.endswith(b"\n"):
                break
            msg = json.loads(line)
            if not isinstance(msg, dict) or type(msg.get("id")) is not int:
                break
            op = msg.get("op")
            try:
                result = {}
                if op in ("hello", "put"):
                    link.call("check")
                if op == "hello":
                    result = {"arch": link.arch, "access": "development"}
                elif op == "begin":
                    # The supervisor keeps the locks until we clean up, or
                    # until it finishes rollback if the SSH process dies.
                    link.call("begin", slug=msg["slug"])
                    result = sync.begin(msg["slug"], msg["files"], supervisor_locked=True)
                elif op == "put":
                    sync.put(msg, stream)
                elif op == "publish":
                    publish(sync, link, msg)
                elif op == "finish":
                    sync.close()
                    link.call("finish")
                elif op == "sup":
                    link.control(msg["msg"])
                elif op == "logs":
                    result = {"lines": log.read(link, msg.get("lines", 20))}
                elif op == "stats":
                    result = stats(link)
                elif op == "prepare":
                    res = link.call("prepare", id=msg["game"], show_stats=bool(msg.get("show_stats", True)))
                    result = {k: res[k] for k in ("status", "duration_s", "reason", "log", "ran") if k in res}
                else:
                    raise ValueError("Unsupported development operation.")
                link.send({"r": msg["id"], "ok": True, **result})
            except (EOFError, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                # Avoid exposing filesystem paths, tracebacks or partial frames.
                if op == "begin":
                    # A failed inventory can leave a partially populated
                    # stage. It must never be eligible for publication.
                    sync.close()
                    link.call("finish")
                error = str(exc) if type(exc) is ValueError else "Invalid or incomplete development request."
                link.send({"r": msg["id"], "ok": False, "error": error})
                if op == "put":
                    break
    finally:
        sync.close()
        link.send(None)
        link.out.join()


if __name__ == "__main__":
    try:
        serve(Link(sys.argv[1]), sys.stdin.buffer)
    except (OSError, ValueError, KeyError, RecursionError, IndexError):
        sys.exit("Game development connection unavailable.")
