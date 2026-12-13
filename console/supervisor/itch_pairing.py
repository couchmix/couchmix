"""One short-lived, authenticated phone handoff. Never log a request target."""

import base64
from dataclasses import dataclass
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import selectors
import socket
import subprocess
import threading
import time

from supervisor.itch_config import CLIENT_ID, REDIRECT_URI, SCOPES
from supervisor.itch_credentials import Credentials, Link

PRIVATE = tuple(map(ipaddress.IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
REQUEST = re.compile(
    rb"GET /link/itch\?sid=([A-Za-z0-9_-]{22})&c=([A-Za-z0-9_-]{2,1366})"
    rb"&mac=([A-Za-z0-9_-]{43}) HTTP/1\.[01]"
)
HEADER = re.compile(rb"([!#$%&'*+.^_`|~0-9a-zA-Z-]+):[ \t]*([\t -~]*)")
RESPONSE = (b"Content-Type: text/plain; charset=utf-8\r\nCache-Control: no-store\r\n"
            b"Referrer-Policy: no-referrer\r\nConnection: close\r\nContent-Length: 13\r\n\r\nCheck your TV")


def _elapsed():
    # Count time asleep as well, even if NTP has stepped the local clock.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


@dataclass(frozen=True)
class LAN:
    device: str
    address: ipaddress.IPv4Interface
    gateway: str

    def peer(self, address):
        peer = ipaddress.IPv4Address(address)
        subnet = self.address.network
        return (peer in subnet and peer not in (self.address.ip, subnet.network_address, subnet.broadcast_address)
                and any(peer in block for block in PRIVATE))


def _ip(*args):
    raw = subprocess.check_output(["ip", "-j", "-4", *args], stderr=subprocess.DEVNULL, timeout=1)
    return json.loads(raw)


def _lan():
    defaults = _ip("route", "show", "default")
    metric = min(route.get("metric", 0) for route in defaults)
    default, = [route for route in defaults if route.get("metric", 0) == metric]
    # Ask the kernel which source it would select. No packets are sent.
    route, = _ip("route", "get", "192.0.2.1")
    device = default["dev"]
    interface, = _ip("-details", "address", "show", "dev", device)
    address, = [row for row in interface["addr_info"] if row["local"] == route["prefsrc"]]
    source = ipaddress.IPv4Interface((address["local"], address["prefixlen"]))
    if (device != route["dev"] or route.get("gateway") != default.get("gateway") or
            interface["ifname"] != device or interface["operstate"] != "UP" or
            not {"UP", "LOWER_UP"} <= set(interface["flags"]) or
            "POINTOPOINT" in interface["flags"] or interface.get("master") or
            interface["link_type"] != "ether" or interface.get("linkinfo", {}).get("info_kind") or
            address["scope"] != "global" or address.get("deprecated") or address.get("tentative") or
            source.ip in (source.network.network_address, source.network.broadcast_address) or
            source.ip.packed[-1] in (0, 255) or
            not any(source.ip in block for block in PRIVATE)):
        raise ValueError
    return LAN(device, source, default.get("gateway", ""))


def select_lan():
    try:
        return _lan()
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        raise ValueError("Connect to a private IPv4 home network without a VPN and try again.") from None


def _encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode(value):
    raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if _encode(raw) != value:
        raise ValueError
    return raw


class Receiver:
    """Blocking adapter for one worker. cancel() is safe from the control loop."""

    def __init__(self, *, timeout=300):
        self.deadline = _elapsed() + min(300, timeout)
        self.lan = select_lan()
        self._claim = threading.Lock()
        self._closed = False
        self._started = False
        self._wake = None
        self._key = secrets.token_bytes(32)
        self._sid = _encode(secrets.token_bytes(16))
        self._verifier = _encode(secrets.token_bytes(32))
        self._challenge = _encode(hashlib.sha256(self._verifier.encode("ascii")).digest())
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self._listener.bind((str(self.lan.address.ip), 0))
            ip, port = self._listener.getsockname()
            if port < 32768:
                raise ValueError("Pairing port unavailable.")
            self._host = f"{ip}:{port}"
            fragment = (f"#v=1&sid={self._sid}&ip={ip}&port={port}"
                        f"&challenge={self._challenge}&k={_encode(self._key)}")
            self.url = REDIRECT_URI + fragment
            digest = hashlib.sha256(fragment.encode("ascii")).digest()
            self.comparison = f"{int.from_bytes(digest[:4], 'big') % 1000000:06d}"
            self._listener.setblocking(False)
            self._listener.listen(8)
        except BaseException:
            self.cancel()
            raise

    def _verify(self, request):
        """Only an exact, bodyless browser navigation can consume the attempt."""
        if not request.endswith(b"\r\n\r\n"):
            return None
        first, *lines = request[:-4].split(b"\r\n")
        match = REQUEST.fullmatch(first)
        if not match or not 1 <= len(lines) <= 64:
            return None
        headers = {}
        for line in lines:
            header = HEADER.fullmatch(line)
            if not header:
                return None
            key = header[1].lower()
            if key in headers or key in (b"content-length", b"transfer-encoding", b"expect", b"upgrade",
                                         b"purpose", b"sec-purpose", b"x-moz", b"x-purpose"):
                return None
            headers[key] = header[2]
        if (headers.get(b"host") != self._host.encode("ascii") or
                headers.get(b"sec-fetch-mode", b"navigate") != b"navigate" or
                headers.get(b"sec-fetch-dest", b"document") != b"document"):
            return None
        sid, c, tag = (field.decode("ascii") for field in match.groups())
        if sid != self._sid:
            return None
        message = f"couchmix-itch-v1.{sid}.{self._host}.{self._challenge}.{c}".encode("ascii")
        try:
            if not hmac.compare_digest(_decode(tag), hmac.digest(self._key, message, "sha256")):
                return None
            raw = _decode(c)
            code = raw.decode("utf-8")
            if len(raw) <= 1024 and code.isprintable():
                return code
        except ValueError:
            pass
        return None

    def _check(self, *, network=False):
        if _elapsed() >= self.deadline or self._closed:
            raise TimeoutError("Pairing expired or cancelled.")
        if network and select_lan() != self.lan:
            raise ValueError("Network changed. Scan again.")

    def cancel(self):
        with self._claim:
            if self._closed:
                return
            self._closed = True
            if self._wake:
                self._wake.send(b"x")
            else:
                self._listener.close()

    def wait(self):
        with self._claim:
            if self._started:
                raise ValueError("Already waiting for this link.")
            if self._closed:
                raise TimeoutError("Pairing cancelled.")
            wake, self._wake = socket.socketpair()
            self._started = True
        try:
            self._check()
            with selectors.DefaultSelector() as events:
                events.register(wake, selectors.EVENT_READ)
                events.register(self._listener, selectors.EVENT_READ)
                try:
                    return self._listen(events)
                finally:
                    for entry in list(events.get_map().values()):
                        if entry.data is not None:
                            entry.fileobj.close()
        finally:
            with self._claim:
                self._closed = True
                self._listener.close()
                wake.close()
                self._wake.close()
                self._wake = None

    def _listen(self, events):
        # One worker and at most four partial requests, each with an absolute
        # deadline. Stop accepting briefly on bursts, including malformed input.
        check_route = window = _elapsed()
        count = 0
        while True:
            now = _elapsed()
            self._check(network=now >= check_route)
            if now >= check_route:
                check_route = now + 2
            if now >= window:
                window, count = now + 1, 0
            for entry in list(events.get_map().values()):
                if entry.data is not None and entry.data[0] <= now:
                    events.unregister(entry.fileobj)
                    entry.fileobj.close()
            if count >= 12:
                time.sleep(min(0.1, max(0, window - _elapsed())))
                continue
            for entry, _ in events.select(0.2):
                conn = entry.fileobj
                if conn is self._listener:
                    try:
                        client, peer = conn.accept()
                    except BlockingIOError:
                        continue
                    count += 1
                    if not self.lan.peer(peer[0]) or len(events.get_map()) > 5:
                        client.close()
                        continue
                    client.setblocking(False)
                    events.register(client, selectors.EVENT_READ, (_elapsed() + 1.5, bytearray()))
                    continue
                if entry.data is None:  # cancellation socket
                    raise TimeoutError("Pairing cancelled.")
                _, request = entry.data
                try:
                    chunk = conn.recv(8193 - len(request))
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                request.extend(chunk)
                if chunk and len(request) <= 8192 and b"\r\n\r\n" not in request:
                    continue
                events.unregister(conn)
                with conn:
                    code = self._verify(bytes(request)) if len(request) <= 8192 else None
                    if code:
                        self._check(network=True)
                        with self._claim:
                            self._check()
                            self._closed = True
                            self._listener.close()
                    try:
                        conn.settimeout(0.25)
                        status = b"200 OK" if code else b"400 Bad Request"
                        conn.sendall(b"HTTP/1.1 " + status + b"\r\n" + RESPONSE)
                    except OSError:
                        pass  # Never redeem twice even if the HTTP response was lost.
                    if code:
                        return code, self._verifier
