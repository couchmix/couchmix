"""Per-player itch.io API. Credentials and signed locations never leave this adapter."""

import errno
import ipaddress
import random
import re
import socket
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection
from urllib.parse import unquote, urlencode, urlsplit

from runner.saves import available_space

from . import itch
from .catalog import load_json, numeric_id
from .github import ReleaseError

WRAPPER_LIMIT = itch.MAX_ASSET + (4 << 20)
DEVICE_URL_LIMIT = 458  # Maximum byte payload supported by the launcher's QR encoder.
REDIRECT = (301, 302, 303, 307, 308)
# Keep the pilot disabled until the actual delivery host has been confirmed.
STORAGE = re.compile(r"(?:[a-z0-9-]+\.)?itch\.zone|(?:w3g3a5v6|v6p9d9t4)\.ssl\.hwcdn\.net")
NETWORK = "Cannot reach itch.io. Check your connection and try again."
_guard = ContextVar("itch_guard", default=lambda: None)


@contextmanager
def guarded(check):
    """Recheck the initiating profile before every request, including retries."""
    marker = _guard.set(check)
    try:
        yield
    finally:
        _guard.reset(marker)


def invalid():
    return ReleaseError("itch_response", "Could not verify itch.io's response. Try again later.")


@dataclass(frozen=True)
class DeviceAuth:
    user_code: str
    expires_in: int
    interval: int
    device_code: str = field(repr=False)
    verification_uri_complete: str = field(repr=False)


def device_verification_url(url):
    # Match the original ASCII URL before any decoder can strip control characters.
    if not isinstance(url, str) or len(url) > DEVICE_URL_LIMIT:
        raise invalid()
    match = re.fullmatch(r"https://itch\.io/user/oauth/device\?code=([A-Za-z0-9._~%-]+)", url)
    if not match or not re.fullmatch(r"[A-Za-z0-9._~-]+", unquote(match[1])):
        raise invalid()
    return url


def storage_url(url):
    if (not isinstance(url, str) or len(url) > 8192 or not re.fullmatch(r"https://[!-~]+", url)
            or any(c in url for c in "\\#")):
        raise invalid()
    parts = urlsplit(url)
    if not STORAGE.fullmatch(parts.netloc) or not parts.path.startswith("/"):
        raise invalid()
    return parts


class PublicConnection(HTTPSConnection):
    """Connect to the address we checked, keeping TLS verification on the original host."""

    def connect(self):
        deadline = time.monotonic() + self.timeout
        for family, kind, proto, _, address in socket.getaddrinfo(self.host, 443, type=socket.SOCK_STREAM):
            ip = ipaddress.ip_address(address[0])
            if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback:
                continue
            sock = socket.socket(family, kind, proto)
            try:
                sock.settimeout(min(4, max(0.1, deadline - time.monotonic())))
                sock.connect(address)
                self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
                self.sock.settimeout(self.timeout)
                return
            except OSError:
                sock.close()
                if time.monotonic() >= deadline:
                    break
        raise OSError(NETWORK)


@contextmanager
def transport(method, url, headers, body):
    # No automatic redirects, proxies, cookies or HTTP request logging.
    parts = urlsplit(url)
    conn = PublicConnection(parts.hostname, timeout=12)
    try:
        conn.request(method, parts.path + ("?" + parts.query if parts.query else ""), body, headers)
        with conn.getresponse() as response:
            yield response
    finally:
        conn.close()


def _field(data, snake):
    first, *rest = snake.split("_")
    camel = first + "".join(part.title() for part in rest)
    if snake in data and camel in data:
        raise invalid()
    return data.get(snake, data.get(camel))


@dataclass(frozen=True)
class Build:
    game_id: int
    channel: str
    upload_id: int
    build_id: int
    sequence: int
    version: str
    key: int | None = field(default=None, repr=False)

    @property
    def target(self):
        return itch.CHANNELS[self.channel][0]

    @property
    def edition(self):
        return itch.CHANNELS[self.channel][1]

    def identity(self):
        return {"arch": self.target, "edition": self.edition, "channel": self.channel,
                "upload_id": self.upload_id, "build_id": self.build_id, "sequence": self.sequence}


def select(uploads, number, channel, key):
    """An absent upload, an ambiguous upload and a processing build are different states."""
    if not isinstance(uploads, list) or any(not isinstance(u, dict) for u in uploads):
        raise invalid()
    matches = [u for u in uploads if _field(u, "channel_name") == channel]
    if not matches:
        return None
    target, edition = itch.CHANNELS[channel]
    upload = matches[0]
    if (len(matches) != 1 or upload.get("storage") != "build" or upload.get("type") != "default"
            or upload.get("preorder", False) is not False or not numeric_id(upload.get("id"))
            or upload.get("demo", False) is not (edition == "demo")):
        raise invalid()
    platforms = upload.get("platforms", {})
    if not isinstance(platforms, dict):
        raise invalid()
    if target != "web" and platforms.get("linux") not in ("all", target) and _field(upload, "p_linux") is not True:
        raise ReleaseError("unsupported_arch", "This upload does not support this console.")
    build = upload.get("build")
    if not isinstance(build, dict) or build.get("state") != "completed":
        raise ReleaseError("processing", "The itch.io build is not ready yet. Check again later.")
    for record, name, expected in ((upload, "game_id", number), (build, "game_id", number),
                                   (build, "upload_id", upload["id"]), (upload, "build_id", build.get("id"))):
        observed = _field(record, name)
        if observed is not None and (not numeric_id(observed) or observed != expected):
            raise invalid()
    if not numeric_id(build.get("id")) or not numeric_id(build.get("version")):
        raise invalid()
    try:
        version = itch.version(_field(build, "user_version"))
    except ValueError:
        raise invalid() from None
    return Build(number, channel, upload["id"], build["id"], build["version"], version, key)


@dataclass(frozen=True)
class Access:
    build: Build | None
    owned: bool


def _retry_after(value):
    try:
        return min(3600, max(1, int(value)))
    except (ValueError, TypeError):
        try:
            return min(3600, max(1, int(parsedate_to_datetime(value).timestamp() - time.time()) + 1))
        except (TypeError, ValueError, OverflowError):
            return 60


class Player:
    """Only the supervisor instantiates this. It shares an API budget across profiles."""

    def __init__(self, request=transport, clock=time.monotonic):
        self.request = request
        self.clock = clock
        self.retry_at = 0
        self.slots = threading.BoundedSemaphore(3)

    @contextmanager
    def _send(self, url, token=None, form=None, *, storage=False):
        headers = {"User-Agent": "Couchmix"}
        if storage:
            storage_url(url)
        elif not url.startswith(itch.API + "/"):
            raise invalid()
        elif token:
            if not isinstance(token, str) or not re.fullmatch("[!-~]{1,4096}", token):
                raise invalid()
            headers["Authorization"] = "Bearer " + token
        body = None
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            body = urlencode(form).encode()
        if not storage and self.clock() < self.retry_at:
            raise ReleaseError("rate_limit", "itch.io asked us to wait. Try again later.")
        if not storage and not self.slots.acquire(timeout=2):
            raise ReleaseError("busy", "Another itch.io request is in progress.")
        try:
            _guard.get()()
            if not storage:
                headers["Accept"] = "application/vnd.itch.v2"
                if self.clock() < self.retry_at:
                    raise ReleaseError("rate_limit", "itch.io asked us to wait. Try again later.")
            with self.request("GET" if body is None else "POST", url, headers, body) as response:
                status = response.status
                if status == 429:
                    delay = _retry_after(response.headers.get("Retry-After"))
                    if not storage:
                        self.retry_at = max(self.retry_at, self.clock() + delay)
                    raise ReleaseError("rate_limit", "itch.io asked us to wait. Try again later.")
                if status == 401 and token and not storage:
                    raise ReleaseError("itch_auth", "Reconnect this profile to itch.io.")
                if storage and status in (401, 403, 410):
                    raise ReleaseError("expired_url", "The itch.io download expired.")
                if status == 403:
                    raise ReleaseError("denied", "This account cannot download that file.")
                if status == 404:
                    raise ReleaseError("missing_upload", "The itch.io file is unavailable.")
                if status >= 500:
                    raise ReleaseError("server", "itch.io is unavailable. Try again later.")
                if status != 200 and status not in REDIRECT:
                    raise invalid()
                yield response
        except (HTTPException, OSError) as exc:
            if isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
                raise
            if isinstance(exc, OSError) and exc.errno in (errno.EROFS, errno.EEXIST, errno.EACCES, errno.EIO):
                raise ReleaseError("storage", "Could not save this download to the console.") from None
            raise ReleaseError("offline", NETWORK) from None
        finally:
            if not storage:
                self.slots.release()

    def _json(self, path, token=None, *, form=None):
        for attempt in range(2):
            try:
                with self._send(itch.API + path, token, form) as response:
                    if response.status != 200:
                        raise invalid()
                    deadline = self.clock() + 30
                    raw = bytearray()
                    while len(raw) <= 1 << 20:
                        if self.clock() > deadline:
                            raise ReleaseError("offline", NETWORK)
                        chunk = response.read1((1 << 20) + 1 - len(raw))
                        if not chunk:
                            break
                        raw.extend(chunk)
                break
            except ReleaseError as exc:
                if form is not None or attempt or exc.kind not in ("server", "offline"):
                    raise
                time.sleep(random.uniform(0.15, 0.4))
        if len(raw) > 1 << 20:
            raise invalid()
        try:
            result = load_json(raw.decode("utf-8"))
        except ValueError:
            raise invalid() from None
        if not isinstance(result, dict) or result.get("errors") or result.get("error"):
            raise invalid()
        return result

    def profile(self, token):
        user = self._json("/profile", token).get("user")
        if (not isinstance(user, dict) or not numeric_id(user.get("id"))
                or not isinstance(user.get("username"), str)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", user["username"])):
            raise invalid()
        return user["id"], user["username"]

    def _oauth(self, path, **form):
        try:
            return self._json(path, form=form)
        except ReleaseError as exc:
            # A disabled grant or unknown client is unrelated to upload access.
            if exc.kind in ("missing_upload", "denied"):
                raise ReleaseError("itch_unavailable", "Could not complete itch.io sign-in. Try again later.") from None
            raise

    def device_start(self, client_id, scopes, challenge) -> DeviceAuth:
        result = self._oauth("/oauth/device", client_id=client_id, scope=scopes,
                             code_challenge=challenge, code_challenge_method="S256")
        user, device = result.get("user_code"), result.get("device_code")
        expires, interval = result.get("expires_in"), result.get("interval")
        if (not isinstance(user, str) or not re.fullmatch(r"[A-Za-z0-9-]{4,32}", user)
                or not isinstance(device, str) or not re.fullmatch(r"[!-~]{1,1024}", device)
                or not numeric_id(expires) or expires > 3600
                or not numeric_id(interval) or interval > 60):
            raise invalid()
        url = device_verification_url(result.get("verification_uri_complete"))
        return DeviceAuth(user, expires, interval, device, url)

    def device_poll(self, client_id, device_code) -> tuple[str, str | None]:
        result = self._oauth("/oauth/device/poll", client_id=client_id, device_code=device_code)
        status = result.get("status")
        if status in ("pending", "denied", "expired"):
            return status, None
        code = result.get("code")
        if (status != "approved" or not isinstance(code, str) or not code
                or not code.isprintable() or len(code.encode("utf-8")) > 1024):
            raise invalid()
        return status, code

    def exchange(self, code, verifier, client_id, redirect_uri, scopes):
        result = self._oauth("/oauth/token", grant_type="authorization_code", code=code,
                             code_verifier=verifier, client_id=client_id, redirect_uri=redirect_uri)
        token, granted = result.get("access_token"), result.get("scope")
        if (not isinstance(token, str) or not token or not isinstance(granted, str)
                or not re.fullmatch("[ -~]{1,2048}", granted)
                or str(result.get("token_type")).lower() != "bearer"
                or not set(scopes.split()) <= set(granted.split())):
            raise ReleaseError("itch_scope", "Connect again and allow access to your games.")
        try:
            account, username = self.profile(token)
        except ReleaseError as exc:
            if exc.kind == "denied":
                raise ReleaseError("itch_scope", "Connect again and allow access to your games.") from None
            if exc.kind == "missing_upload":
                raise ReleaseError("itch_unavailable", "Could not complete itch.io sign-in. Try again later.") from None
            raise
        return dict(account_id=account, username=username, token=token, client_id=client_id, scopes=granted)

    def keys(self, link, number):
        itch.game_id(number)
        found = []
        for page in range(1, 11):
            params = urlencode(dict(game_ids=number, page=page, per_page=50))
            result = self._json("/profile/owned-keys?" + params, link.token)
            keys = _field(result, "owned_keys")
            size = _field(result, "per_page")
            if (not isinstance(keys, list) or not numeric_id(size) or len(keys) > size
                    or not numeric_id(result.get("page")) or result["page"] != page):
                raise invalid()
            for key in keys:
                if not isinstance(key, dict) or not numeric_id(key.get("id")):
                    raise invalid()
                owner, game = _field(key, "owner_id"), _field(key, "game_id")
                if not numeric_id(game) or game != number or (
                        owner is not None and (not numeric_id(owner) or owner != link.account_id)):
                    raise invalid()
                if key["id"] not in found:
                    found.append(key["id"])
            if len(keys) < size:
                return found
        raise invalid()

    def _uploads(self, link, number, channel, key):
        query = "?download_key_id=" + str(key) if key else ""
        result = self._json(f"/games/{number}/uploads" + query, link.token)
        return select(result.get("uploads"), number, channel, key)

    def _location(self, link, build, *, session=None):
        params = {"uuid": session} if session else {"probe": "true"}
        if build.key:
            params["download_key_id"] = build.key
        url = f"{itch.API}/uploads/{build.upload_id}/download?" + urlencode(params)
        with self._send(url, link.token) as response:
            if response.status not in REDIRECT:
                raise invalid()
            url = response.headers.get("Location")
            storage_url(url)
            return url

    def access(self, link, number, channel):
        """Even without a key, ask the service about free or otherwise accessible files."""
        keys = self.keys(link, number)
        if len(keys) > 10:
            raise invalid()
        for key in [*keys, None]:
            try:
                build = self._uploads(link, number, channel, key)
                if build:
                    self._location(link, build)
                    return Access(build, bool(keys))
            except ReleaseError as exc:
                if exc.kind != "denied":
                    raise
        return Access(None, bool(keys))

    def download(self, link, build, archive, progress, check):
        check()
        form = {"download_key_id": build.key} if build.key else {}
        session = self._json(f"/games/{build.game_id}/download-sessions", link.token, form=form).get("uuid")
        if not isinstance(session, str) or not re.fullmatch("[a-zA-Z0-9_-]{1,128}", session):
            raise invalid()
        for attempt in range(2):
            check()
            location = self._location(link, build, session=session)
            try:
                self._spool(location, archive, progress, check)
                break
            except ReleaseError as exc:
                if attempt or exc.kind != "expired_url":
                    raise
        check()
        if self._uploads(link, build.game_id, build.channel, build.key) != build:
            raise ReleaseError("itch_changed", "The build changed during the download. Try again.")

    def _spool(self, url, archive, progress, check):
        for _ in range(4):
            check()
            with self._send(url, storage=True) as response:
                if response.status in REDIRECT:
                    url = response.headers.get("Location")
                    continue
                raw_size = response.headers.get("Content-Length")
                size = int(raw_size) if raw_size is not None and re.fullmatch("[0-9]{1,12}", raw_size) else 0
                if size > WRAPPER_LIMIT or raw_size is not None and not size:
                    raise invalid()
                done = 0
                last = None
                with archive.open("xb") as out:
                    while True:
                        check()
                        # read1 uses the socket's inactivity timeout. A steady
                        # download can take hours on a slow connection.
                        chunk = response.read1(min((1 << 18), WRAPPER_LIMIT - done + 1))
                        if not chunk:
                            break
                        if done + len(chunk) > WRAPPER_LIMIT or size and done + len(chunk) > size:
                            raise invalid()
                        if max(len(chunk), size - done) > available_space(archive.parent):
                            raise OSError(errno.ENOSPC, "Not enough space.")
                        out.write(chunk)
                        done += len(chunk)
                        if progress and (last is None or self.clock() - last >= 0.25):
                            progress("downloading", done, size)
                            last = self.clock()
                if not done or size and size != done:
                    raise invalid()
                if progress:
                    progress("downloading", done, done)
                return
        raise invalid()
