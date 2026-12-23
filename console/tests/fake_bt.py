"""A stand-in couchmix-bt for the launchers' tests: the pairing protocol
with nothing behind it, so a test says which pads turn up and when.

  {"cmd": "pair_start", "multi": true, "rssi_min": -85}
      a session that pairs and connects every pad put in pairing mode
      (advertise), one after the other, until pair_cancel; then one
      session_done. Refused while a session runs (with that session).
  {"cmd": "pair_cancel"}, {"cmd": "status"}, {"cmd": "list"},
  {"cmd": "forget", "address": ...}, {"cmd": "answer", "id": ..., "accept": ...}

Events as couchmix-bt sends them: pairing, paired, connected (per pad,
with the session's id) and session_done, forgotten, prompt and
prompt_closed. A test puts a pad in pairing mode with advertise(), raises
a BlueZ yes/no with prompt(), and reads cmds (every command, in order)
and sessions.
"""

from contextlib import suppress
import json
import os
import socket
import threading


class FakeBt:
    def __init__(self, path, step=0.15):
        self.path = path
        self.step = step  # between a pad's pairing, paired and connected
        self.lock = threading.RLock()
        self.clients = []
        self.workers = []
        self.stopped = threading.Event()
        self.cmds = []
        self.paired = {}  # address -> {"name", "connected"}
        self.audio = {}  # saved audio, separate from controllers
        self.nearby = {}
        self.audio_target = None
        self.waiting = []  # [address, name] in pairing mode, not yet paired
        self.session = None  # {"id", "mode", "multi", "found": [...]}
        self.sessions = []  # every session's describe(), as started
        self.seq = 0
        self.prompt_id = 0
        self.after = []  # run once the reply is out
        if os.path.exists(path):
            os.remove(path)
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(8)
        self.srv.settimeout(0.2)
        self.listener = threading.Thread(target=self.accept, daemon=True)
        self.listener.start()

    # ── what a test does ──
    def advertise(self, address, name):
        """A pad put in pairing mode: a session pairs it."""
        with self.lock:
            self.waiting.append([address.upper(), name])
        self.kick()

    def advertise_audio(self, address, name, rssi=-50, failure=None):
        """A test chooses the order, signal and eventual pairing outcome."""
        with self.lock:
            self.nearby[address] = dict(name=name, rssi=rssi, failure=failure)
            self.audio_found(address)

    def audio_found(self, address):
        if self.session and self.session.get("mode") == "audio_scan":
            d = self.nearby[address]
            self.emit(dict(event="found", session=self.session["id"], address=address,
                           name=d["name"], rssi=d["rssi"], kind="audio", paired=address in self.audio,
                           verdict="audio_candidate" if d["rssi"] >= self.session["rssi_min"] else "weak_signal"))

    def connect_audio(self, cmd, address):
        with self.lock:
            if self.audio_target != address:
                return
            d = self.nearby.get(address) or self.audio[address]
            if cmd == "pair_device":
                self.emit(dict(event="pairing", kind="audio", address=address, name=d["name"]))
        if self.stopped.wait(self.step):
            return
        with self.lock:
            if self.audio_target != address:
                return
            self.audio_target = None
            if d.get("failure"):
                self.emit(dict(event="failed", kind="audio", address=address, reason=d["failure"]))
                return
            if cmd == "pair_device":
                self.emit(dict(event="paired", kind="audio", address=address, name=d["name"], bonded=True))
            for other, saved in self.audio.items():
                if other != address and saved.get("connected"):
                    saved["connected"] = False
                    self.emit(dict(event="disconnected", kind="audio", address=other))
            self.audio[address] = dict(name=d["name"], connected=True, battery=d.get("battery"))
            self.emit(dict(event="connected", kind="audio", address=address, name=d["name"]))

    def prompt(self, address, name="Wireless Controller", request="authorization"):
        with self.lock:
            self.prompt_id += 1
            pid = self.prompt_id
        self.emit({"event": "prompt", "id": pid, "request": request, "address": address, "name": name,
                   "timeout": 30})
        return pid

    def sent(self, cmd):
        with self.lock:
            return [c for c in self.cmds if c.get("cmd") == cmd]

    def close(self):
        if self.stopped.is_set():
            return
        self.stopped.set()
        # Closing a socket from another thread does not wake Linux accept().
        with suppress(OSError):
            self.srv.shutdown(socket.SHUT_RDWR)
        self.listener.join()
        self.srv.close()
        with self.lock:
            for client in self.clients:
                with suppress(OSError):
                    client.shutdown(socket.SHUT_RDWR)
            workers = list(self.workers)
        for worker in workers:
            worker.join()
        with suppress(FileNotFoundError):
            os.unlink(self.path)

    def start_worker(self, target, *args):
        worker = threading.Thread(target=target, args=args, daemon=True)
        self.workers.append(worker)
        worker.start()

    # ── the session ──
    def describe(self):
        s = self.session
        return {"id": s["id"], "mode": s.get("mode", "pair"), "state": "discovering", "multi": s["multi"],
                "rssi_min": s["rssi_min"]} if s else None

    def kick(self):
        with self.lock:
            if not self.stopped.is_set():
                self.start_worker(self.pair_waiting)

    def pair_waiting(self):
        """Pair what's in pairing mode, one pad at a time, while a session runs."""
        with self.lock:
            s = self.session
            if not s or s.get("mode") == "audio_scan" or s.get("busy") or not self.waiting:
                return
            s["busy"] = True
            address, name = self.waiting.pop(0)
        sid = s["id"]
        for event in ("pairing", "paired"):
            self.emit({"event": event, "session": sid, "address": address, "name": name,
                       **({"rssi": -60} if event == "pairing" else {"bonded": True})})
            if self.stopped.wait(self.step):
                return
        with self.lock:
            self.paired[address] = {"name": name, "connected": True}
        self.emit({"event": "connected", "address": address, "name": name, "icon": "input-gaming"})
        with self.lock:
            s["busy"] = False
            s["found"].append(address)
        self.kick()

    def end(self, result):
        with self.lock:
            s, self.session = self.session, None
        if s:
            self.emit({"event": "session_done", "session": s["id"], "mode": s.get("mode", "pair"), "result": result,
                       "address": None, "found": []})

    # ── commands ──
    def handle(self, msg, owner=None):
        cmd = msg.get("cmd")
        with self.lock:
            self.cmds.append(msg)
        if cmd == "status":
            return {"ok": True, "backend": "fake", "session": self.describe(), "prompts": []}
        if cmd == "list":
            with self.lock:
                pads = [{"address": a, "name": p["name"], "paired": True, "trusted": True,
                         "connected": p["connected"], "battery": None} for a, p in sorted(self.paired.items())]
                audio = [dict(p, address=a, kind="audio", paired=True, trusted=True)
                         for a, p in sorted(self.audio.items())]
            return {"ok": True, "pads": pads, "audio": audio}
        if cmd == "audio_scan_start":
            if self.session or self.audio_target:
                return {"ok": False, "error": "busy"}
            self.seq += 1
            self.session = dict(id=self.seq, mode="audio_scan", multi=True, owner=owner,
                                rssi_min=msg.get("rssi_min", -85))
            self.sessions.append(self.describe())
            for a in self.nearby:
                self.after.append(lambda a=a: self.audio_found(a))
            return {"ok": True, "session": self.describe()}
        if cmd == "audio_scan_stop":
            if not self.session or self.session.get("mode") != "audio_scan":
                return {"ok": False, "error": "no audio scan"}
            self.end("canceled")
            return {"ok": True}
        address = str(msg.get("address", "")).upper()
        if cmd in ("pair_device", "connect"):
            if self.audio_target or (self.session and self.session.get("mode") != "audio_scan"):
                return {"ok": False, "error": "busy"}
            if address not in (self.nearby if cmd == "pair_device" else self.audio):
                return {"ok": False, "error": "unknown device"}
            self.end("canceled")
            self.audio_target = address
            self.after.append(lambda: self.start_worker(self.connect_audio, cmd, address))
            return {"ok": True, "address": address}
        if cmd == "disconnect" and address in self.audio:
            self.audio[address]["connected"] = False
            self.emit(dict(event="disconnected", kind="audio", address=address))
            return {"ok": True}
        if cmd == "disconnect_pad":
            with self.lock:
                p = self.paired.get(address)
                if not p:
                    return {"ok": False, "error": "no such gamepad"}
                was = bool(p.get("connected"))
                p["connected"] = False
            if was:
                self.emit(dict(event="disconnected", kind="gamepad", address=address, name=p["name"]))
            return {"ok": True, "address": address, "disconnected": was}
        if cmd == "disconnect_pads":
            disconnected = []
            with self.lock:
                for a, p in sorted(self.paired.items()):
                    if p.get("connected"):
                        p["connected"] = False
                        disconnected.append((a, p["name"]))
            for a, name in disconnected:
                self.emit(dict(event="disconnected", kind="gamepad", address=a, name=name))
            return {"ok": True, "disconnected": [a for a, _ in disconnected]}
        if cmd == "forget" and (address in self.audio or address == self.audio_target):
            if self.audio_target == address:
                self.audio_target = None
            self.audio.pop(address, None)
            self.emit(dict(event="forgotten", kind="audio", address=address, reason="forget"))
            return {"ok": True}
        if cmd == "pair_start":
            if self.session and self.session.get("mode") == "audio_scan":
                self.end("canceled")
            with self.lock:
                if self.session:
                    return {"ok": False, "error": "a pair session is running", "session": self.describe()}
                self.seq += 1
                self.session = {"id": self.seq, "multi": msg.get("multi") is True, "found": [],
                                "rssi_min": msg.get("rssi_min")}
                self.sessions.append(self.describe())
                d = self.describe()
                self.after.append(self.kick)  # its events follow the reply, as couchmix-bt's do
            return {"ok": True, "session": d}
        if cmd == "pair_cancel":
            if not self.session:
                return {"ok": False, "error": "no session"}
            with self.lock:
                self.after.append(lambda: self.end("canceled"))
            return {"ok": True}
        if cmd == "forget":
            address = str(msg.get("address", "")).upper()
            with self.lock:
                p = self.paired.pop(address, None)
            if not p:
                return {"ok": False, "error": f"no device {address}"}
            self.emit({"event": "forgotten", "address": address, "name": p["name"], "reason": "forget"})
            return {"ok": True}
        if cmd == "answer":
            self.emit({"event": "prompt_closed", "id": msg.get("id"),
                       "result": "accepted" if msg.get("accept") else "rejected"})
            return {"ok": True}
        return {"ok": False, "error": f"unknown command {cmd!r}"}

    # ── sockets ──
    def emit(self, msg):
        line = (json.dumps(msg) + "\n").encode()
        with self.lock:
            for c in list(self.clients):
                try:
                    c.sendall(line)
                except OSError:
                    with suppress(OSError):
                        c.shutdown(socket.SHUT_RDWR)

    def accept(self):
        while not self.stopped.is_set():
            try:
                c, _ = self.srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self.lock:
                if self.stopped.is_set():
                    c.close()
                    return
                self.clients.append(c)
                self.start_worker(self.serve, c)

    def serve(self, c):
        with c:
            try:
                self.read_commands(c)
            finally:
                with self.lock:
                    self.clients.remove(c)
                    if self.session and self.session.get("owner") is c:
                        self.end("client_gone")

    def read_commands(self, c):
        buf = b""
        while True:
            try:
                data = c.recv(65536)
            except OSError:
                data = b""
            if not data:
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                with self.lock:
                    r = self.handle(msg if isinstance(msg, dict) else {}, c)
                    r["reply_to"] = msg.get("cmd") if isinstance(msg, dict) else None
                    try:
                        c.sendall((json.dumps(r) + "\n").encode())
                    except OSError:
                        pass
                    after, self.after = self.after, []
                for fn in after:
                    fn()
