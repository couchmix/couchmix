"""Supervisor client and virtual pad for the console soak."""

import json
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "setup"))
import claim  # noqa: E402  (setup/claim.py: who's using the Pi)

# ─── supervisor client ────────────────────────────────────────────────────


class Sup:
    def __init__(self, path, timeout=20):
        self.path = path
        self.connect(timeout)

    def connect(self, timeout):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self.sock.connect(self.path)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        self.events = []
        self.replies = []
        self.cv = threading.Condition()
        threading.Thread(target=self._read, args=(self.sock,), daemon=True).start()

    def _read(self, sock):
        buf = b""
        while True:
            try:
                data = sock.recv(65536)
            except OSError:
                data = b""
            if not data:
                with self.cv:
                    self.events.append({"event": "disconnected", "t_recv": time.monotonic()})
                    self.cv.notify_all()
                return
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                msg = json.loads(line)
                msg["t_recv"] = time.monotonic()
                with self.cv:
                    (self.replies if "reply_to" in msg else self.events).append(msg)
                    self.cv.notify_all()

    def call(self, cmd, timeout=5, **kw):
        msg = {"cmd": cmd, "t": time.monotonic(), **kw}
        with self.cv:
            n = len(self.replies)
        self.sock.sendall((json.dumps(msg) + "\n").encode())
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for r in self.replies[n:]:
                    if r["reply_to"] == cmd:
                        return r
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"no reply to {cmd}")
                self.cv.wait(left)

    def mark(self):
        with self.cv:
            return len(self.events)

    def wait(self, pred, since, timeout):
        deadline = time.monotonic() + timeout
        with self.cv:
            while True:
                for e in self.events[since:]:
                    if pred(e):
                        return e
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self.cv.wait(left)


# ─── virtual gamepad ──────────────────────────────────────────────────────


class Pad:
    """A uinput clone of a wired Xbox 360 pad (xpad layout), which SDL maps."""

    def __init__(self, phys="couchmix-bench/pad0", settle=1.5):
        from evdev import AbsInfo, UInput, ecodes as e
        self.e = e
        stick = AbsInfo(0, -32768, 32767, 16, 128, 0)
        trig = AbsInfo(0, 0, 255, 0, 0, 0)
        hat = AbsInfo(0, -1, 1, 0, 0, 0)
        caps = {
            e.EV_KEY: [e.BTN_A, e.BTN_B, e.BTN_X, e.BTN_Y, e.BTN_TL, e.BTN_TR, e.BTN_SELECT,
                       e.BTN_START, e.BTN_MODE, e.BTN_THUMBL, e.BTN_THUMBR],
            e.EV_ABS: [(e.ABS_X, stick), (e.ABS_Y, stick), (e.ABS_Z, trig), (e.ABS_RX, stick),
                       (e.ABS_RY, stick), (e.ABS_RZ, trig), (e.ABS_HAT0X, hat), (e.ABS_HAT0Y, hat)],
        }
        self.ui = UInput(caps, name="Microsoft X-Box 360 pad", vendor=0x045E, product=0x028E,
                         version=0x110, bustype=e.BUS_USB, phys=phys)
        self.keys = {"a": e.BTN_A, "b": e.BTN_B, "x": e.BTN_X, "y": e.BTN_Y, "home": e.BTN_MODE,
                     "start": e.BTN_START, "select": e.BTN_SELECT, "lb": e.BTN_TL, "rb": e.BTN_TR,
                     "ls": e.BTN_THUMBL, "rs": e.BTN_THUMBR}
        time.sleep(settle)  # let SDL in both processes notice the new device

    def close(self):
        self.ui.close()

    def set(self, name, value):
        e = self.e
        if name in ("up", "down"):
            self.ui.write(e.EV_ABS, e.ABS_HAT0Y, (-1 if name == "up" else 1) if value else 0)
        elif name in ("left", "right"):
            self.ui.write(e.EV_ABS, e.ABS_HAT0X, (-1 if name == "left" else 1) if value else 0)
        else:
            self.ui.write(e.EV_KEY, self.keys[name], 1 if value else 0)
        self.ui.syn()

    def down(self, name):
        t = time.monotonic()
        self.set(name, True)
        return t

    def up(self, name):
        self.set(name, False)

    def tap(self, name, hold=0.08):
        t = self.down(name)
        time.sleep(hold)
        self.up(name)
        return t
