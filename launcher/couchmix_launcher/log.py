"""launcher.jsonl: one JSON object per line, timestamped with
CLOCK_MONOTONIC, the clock the supervisor, couchmix-input, the runner and
the bench all use. Logged from the GUI and render threads.

Kept bounded like every service's log (the supervisor's JsonLog): past
max_bytes it becomes launcher.jsonl.1, replacing the last one, and a new
file starts.

Written by a thread of its own, as the supervisor's and couchmix-input's
are: on the Pi, under a big synced write elsewhere, one
append waited 3 to 9.5 s on the SD card, and a GUI or render thread
waiting with it is a frozen screen. Lines are in the file a moment after
the call returns; flush() waits for them."""

import json
import os
import threading
import time


LOG_MAX = 8 << 20


class Log:
    def __init__(self, results, max_bytes=LOG_MAX):
        os.makedirs(results, exist_ok=True)
        self.path, self.max_bytes = os.path.join(results, "launcher.jsonl"), max_bytes
        self.f = open(self.path, "a", buffering=1)
        self.size = os.fstat(self.f.fileno()).st_size
        self.cv = threading.Condition()
        self.queue, self.busy, self.closed = [], False, False
        self.thread = threading.Thread(target=self.writer, daemon=True, name="launcher.jsonl")
        self.thread.start()

    def __call__(self, kind, t=None, **fields):
        # json.dumps writes ASCII, so the line's length is its size.
        line = json.dumps({"t": time.monotonic() if t is None else t, "kind": kind, **fields}) + "\n"
        with self.cv:
            if not self.closed:
                self.queue.append(line)
                self.cv.notify_all()

    def writer(self):
        while True:
            with self.cv:
                while not self.queue and not self.closed:
                    self.cv.wait()
                if not self.queue:
                    break
                lines, self.queue, self.busy = self.queue, [], True
            for line in lines:
                self.append(line)
            with self.cv:
                self.busy = False
                self.cv.notify_all()
        try:
            self.f.close()
        except OSError:
            pass

    def append(self, line):
        try:
            if self.size and self.size + len(line) > self.max_bytes:
                self.f.close()
                try:
                    os.replace(self.path, self.path + ".1")
                except OSError:
                    pass
                self.f = open(self.path, "a", buffering=1)
                self.size = os.fstat(self.f.fileno()).st_size
            # Keep a boot boundary within the reporter's bounded log tail,
            # including after rotation. The marker never leaves the console.
            if not self.size or self.size // 262144 != (self.size + len(line)) // 262144:
                boot = os.environ.get("COUCHMIX_BOOT_ID")
                if boot:
                    marker = json.dumps({"kind": "log_boot", "boot_id": boot, "t": time.monotonic()}) + "\n"
                    self.f.write(marker)
                    self.size += len(marker)
            self.f.write(line)
            self.size += len(line)
        except (OSError, ValueError):
            pass  # a full or failing card loses the line, not the screen

    def flush(self, timeout=10.0):
        """Wait until every line logged so far is in the file."""
        end = time.monotonic() + timeout
        with self.cv:
            while (self.queue or self.busy) and time.monotonic() < end:
                self.cv.wait(max(0.0, end - time.monotonic()))

    def close(self, timeout=10.0):
        """What's queued goes to the file first, then the file closes."""
        with self.cv:
            self.closed = True
            self.cv.notify_all()
        self.thread.join(timeout)
