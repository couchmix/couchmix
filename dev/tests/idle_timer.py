"""A stand-in for couchmix-system, as far as its idle timer goes."""
import json
from pathlib import Path
import socketserver
import threading
import time


class Peer(socketserver.StreamRequestHandler):
    def handle(self):
        def send(*msgs):
            self.wfile.write("".join(json.dumps(m) + "\n" for m in msgs).encode())

        timer, held = self.server.timer, None
        timer.clients.append(self.request)
        send({"event": "system", "idle_power": {"inhibited": timer.inhibited}})
        for line in self.rfile:
            msg = json.loads(line)
            reply = {"reply_to": msg["cmd"], "ok": True}
            if msg["cmd"] == "info":
                send({**reply, "device": {"arch": "arm64"}})
            elif msg["cmd"] == "inhibit_idle":
                held = msg["reason"]
                timer.log.append("hold " + held)
                send({"event": "system", "idle_power": {"inhibited": True}}, reply)
        if held:
            timer.log.append("release " + held)


class IdleTimer:
    """Notes in log who holds it off, and who lets go."""

    def __init__(self, directory, inhibited=False):
        self.inhibited, self.log, self.clients = inhibited, [], []
        self.path = Path(directory) / "couchmix-system.sock"
        self.server = socketserver.ThreadingUnixStreamServer(str(self.path), Peer)
        self.server.daemon_threads = True
        self.server.timer = self
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        """Stop, and drop everyone, as a restart does."""
        self.server.shutdown()
        self.server.server_close()
        self.path.unlink(missing_ok=True)
        for client in self.clients:
            try:
                client.shutdown(2)
            except OSError:
                pass

    def wait(self, *log, timeout=5):
        deadline = time.monotonic() + timeout
        while self.log != list(log) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert self.log == list(log), self.log
