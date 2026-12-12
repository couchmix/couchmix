"""Supervise one real link in the isolated Playwright network, with a synthetic TV."""

from contextlib import closing
import ipaddress
import json
import os
from pathlib import Path
from queue import Queue
import sys
import tempfile
import threading
import traceback
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "console"), str(ROOT / "launcher")]

from couchmix_launcher import qr
from library import itch
from supervisor import itch_config, itch_pairing
from supervisor.library_service import LibraryService


def emit(**result):
    # A private pipe to the Playwright driver, never test output.
    print(json.dumps(result), flush=True)


def run(library, conn, messages):
    store = library.store
    profile = store.active
    other = store.profile_command("add_profile", {"name": "Other"}, False)["id"]
    requests = []
    contacts = []
    tapped = threading.Event()

    class ObservedSocket:
        """Count early connections, including rejected peers and incomplete requests."""

        def __init__(self, listener):
            self.listener = listener

        def __getattr__(self, name):
            return getattr(self.listener, name)

        def accept(self):
            client = self.listener.accept()
            contacts.append(tapped.is_set())
            return client

    class ObservedReceiver(itch_pairing.Receiver):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._listener = ObservedSocket(self._listener)

        def _verify(self, raw):
            request = raw.lower()
            accepted = super()._verify(raw)
            requests.append(tapped.is_set() and raw.startswith(b"GET ") and bool(accepted)
                            and b"\r\ncookie:" not in request and b"\r\nreferer:" not in request)
            return accepted

    library.itch.receiver = ObservedReceiver
    operation = {"operation": "0123456789abcdef"}
    with library.sup.lock:
        result = library.command("itch_start", dict(operation, action="connect"), conn)
        if not result["ok"]:
            raise RuntimeError
    event = messages.get(timeout=5)
    url = event["url"]
    fixture = url.replace("192.168.1.10", "192.168.255.254")
    checkout = itch.project_url("a" * 63 + "/" + "b" * 128)
    emit(qr=qr.encode(url), comparison=event["comparison"], largest=qr.encode(fixture), checkout=qr.encode(checkout))
    for command in sys.stdin:
        if command == "tap\n":
            tapped.set()
            emit(quiet=not contacts and not requests and messages.empty())
        elif command == "done\n":
            if tapped.is_set():
                result = messages.get(timeout=5)
                ok = (result["state"] == "connected" and result["username"] == "bob"
                      and not result["continuing"] and requests == [True])
            else:
                with library.sup.lock:
                    ok = library.command("itch_cancel", operation, conn)["ok"]
            # Join workers before checking that the intended profile alone changed.
            library.pool.shutdown(wait=True)
            links = library.itch.credentials
            saved = links.get(profile)
            if tapped.is_set():
                ok = (ok and contacts and all(contacts) and saved and saved.account_id == 77
                      and saved.username == "bob" and saved.connected)
            else:
                ok = ok and not contacts and not requests and saved is None
            emit(ok=bool(ok and messages.empty() and links.get(other) is None),
                 attempts=len(requests), accepted=sum(requests))
            break


def main():
    if os.readlink("/proc/self/ns/net") == os.environ["OUTSIDE_NS"]:
        raise RuntimeError
    lan = itch_pairing.LAN("tv0", ipaddress.IPv4Interface("192.168.1.10/24"), "")
    conn, messages = object(), Queue()
    sup = SimpleNamespace(lock=threading.RLock(), clients={conn}, args=SimpleNamespace(scope=False),
                          broadcast=lambda message: None,
                          reply=lambda client, msg: messages.put(msg) if client is conn else None)
    with (tempfile.TemporaryDirectory() as home,
          mock.patch.object(itch_pairing, "select_lan", return_value=lan),
          mock.patch.multiple(itch_config, CLIENT_ID="offline-client", BUY_INSTALL=True),
          closing(LibraryService(sup, home)) as library):
        run(library, conn, messages)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # Keep callback data and request targets out of error messages and tracebacks.
        exc = sys.exception()
        last = traceback.extract_tb(exc.__traceback__)[-1]
        sys.exit(f"Pairing fixture failed ({type(exc).__name__} at {Path(last.filename).name}:{last.lineno}).")
