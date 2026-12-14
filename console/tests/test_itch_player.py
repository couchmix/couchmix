"""Synthetic buyer, creator, API, signed storage and two-file Butler packages."""

import base64
from contextlib import contextmanager
import errno
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from library import itch, itch_package, itch_player, registry
from library.github import ReleaseError
from runner.architecture import host_arch
from test_github import Network, Response, tar_game

ID, GID, PROJECT = 123456, "itch:123456", "alice/star-hop"
PUBLIC = {"id": ID, "links": {"self": itch.project_url(PROJECT)}, "title": "Star Hop",
          "price": "$4.99", "suggested_price": "$8.99"}
LINK = SimpleNamespace(token="test-bearer", account_id=71)
SCOPES = "profile:me profile:owned game:view:uploads"
PAIR = "https://itch.io/user/oauth/device?code=test-qr-secret"
CODE = "KX7T-4MPB"
AUTH_CODE = "test-auth-secret"
# RFC 7636 Appendix B
VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
SIGNED = "https://cdn.itch.zone/paid?signature=secret"


def package(arch=None, edition="full", label="v1.0.0", slug="star-hop", *, change=None, size_delta=0,
            entry=None, extra=None, tail=b"", malformed=False, compression=zipfile.ZIP_DEFLATED):
    arch = arch or host_arch()
    files = {"entry": "index.html"} if arch == "web" else {"exec": ["bin/game"]}
    manifest = {"games": {slug: dict(files, title="Star Hop", **(entry or {}))}}
    payload = (tar_game(b"<p>Star Hop</p>", "index.html", manifest) if arch == "web"
               else tar_game(f"#!/bin/sh\n# {edition}\n".encode(), manifest=manifest)) + tail
    name = itch.archive_name(slug, arch)
    data = dict(format=1, game_id=ID, slug=slug, edition=edition, arch=arch, version=label,
                archive=name, size=len(payload) + size_delta, sha256=hashlib.sha256(payload).hexdigest())
    if size_delta < 0:
        data["sha256"] = hashlib.sha256(payload[:data["size"]]).hexdigest()
    data.update(change or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=compression) as z:
        z.writestr(itch.DESCRIPTOR, ('{"format": 1,' + json.dumps(data)[1:]) if malformed else json.dumps(data))
        z.writestr(name, payload)
        if extra:
            z.writestr(extra, "bad")
    raw = out.getvalue()
    if size_delta:
        # Forge matching uncompressed lengths in the ZIP directory and descriptor.
        raw = bytearray(raw)
        offset = raw.rindex(b"PK\x01\x02")
        struct.pack_into("<I", raw, offset + 24, data["size"])
        if size_delta < 0:
            # A reader that truncates at the declared length would see both
            # a valid checksum and a valid digest despite the extra bytes.
            struct.pack_into("<I", raw, offset + 16, zlib.crc32(payload[:data["size"]]))
    return raw


def upload(edition="full", arch=None, seq=1):
    demo = edition == "demo"
    return dict(storage="build", id=81 + demo, channel_name=itch.channel(arch or host_arch(), edition),
                type="default", demo=demo, platforms={"linux": "all"},
                build=dict(id=8200 + 2 * seq + demo, game_id=ID, upload_id=81 + demo,
                           state="completed", version=seq, user_version="v1.0.0"))


class Provider:
    def __init__(self):
        self.calls = []
        self.device = dict(device_code="test-device-secret", user_code=CODE, verification_uri_complete=PAIR,
                           verification_uri="https://itch.io/user/oauth/device", interval=5, expires_in=600)
        self.challenge = self.verifier = self.finish = None
        self.polls = []
        self.start_status = self.token_status = self.profile_status = 200
        self.retry_after = "1"
        self.has_key = self.authorized = False
        self.username, self.account = "bob", 71
        self.full, self.demo = upload(), upload("demo")
        self.location = SIGNED
        self.archives = {81: package(), 82: package(edition="demo")}
        self.denied = set()
        self.public = Network()
        self.public.routes[PUBLIC["links"]["self"] + "/data.json"] = PUBLIC
        for target in (host_arch(), "web"):
            for edition in ("full", "demo"):
                url = itch.API + "/wharf/latest?game_id=123456&channel_name=" + itch.channel(target, edition)
                self.public.routes[url] = {"latest": "v1.0.0" if target != "web" else None}

    def _oauth(self, path, form):
        assert form["client_id"] == ["test-public"]
        if path == "/oauth/device":
            self.challenge, = form["code_challenge"]
            assert re.fullmatch(r"[A-Za-z0-9_-]{43}", self.challenge)
            assert form == dict(client_id=["test-public"], scope=[SCOPES], code_challenge=[self.challenge],
                                code_challenge_method=["S256"])
            return self.start_status, self.device
        if path == "/oauth/device/poll":
            assert set(form) == {"client_id", "device_code"}
            if form["device_code"] != [self.device["device_code"]]:
                return 400, dict(error="invalid_grant")
            if self.polls:
                result = self.polls.pop(0)
                if callable(result):
                    result = result()
            else:
                result = "approved" if self.finish is None or self.finish.is_set() else "pending"
            if isinstance(result, dict):
                return 200, result
            if isinstance(result, str):
                return 200, dict(status=result, code=AUTH_CODE) if result == "approved" else dict(status=result)
            return result, dict(error="invalid_grant")
        assert path == "/oauth/token"
        self.verifier, = form["code_verifier"]
        assert form == dict(client_id=["test-public"], grant_type=["authorization_code"], code=[AUTH_CODE],
                            code_verifier=[self.verifier], redirect_uri=["urn:itchio:poll"])
        digest = hashlib.sha256(self.verifier.encode("ascii")).digest()
        if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.challenge:
            return 400, dict(error="invalid_grant")
        assert re.fullmatch(r"[A-Za-z0-9_-]{43}", self.verifier)
        return self.token_status, dict(token_type="bearer", access_token=LINK.token, scope=SCOPES)

    @contextmanager
    def request(self, method, url, headers, body):
        parts = urlsplit(url)
        path = parts.path
        query = parse_qs(parts.query)
        form = parse_qs(body.decode(), keep_blank_values=True) if body else {}
        self.calls.append((method, path, query, form))
        status, data, reply = 200, {}, {}
        if url.startswith(SIGNED):
            assert set(headers) == {"User-Agent"}
            data = self.archives[int(url.split("=")[-1])]
        elif path.startswith("/oauth/"):
            assert url == itch.API + path
            assert "Authorization" not in headers and method == "POST"
            assert headers["Content-Type"] == "application/x-www-form-urlencoded"
            assert headers["Accept"] == "application/vnd.itch.v2"
            status, data = self._oauth(path, form)
            if isinstance(status, Exception):
                raise status
            if status == 429:
                reply["Retry-After"] = self.retry_after
        else:
            assert parts.netloc == "api.itch.io" and headers["Authorization"] == "Bearer test-bearer"
            if path in self.denied:
                status = 403
            elif path == "/profile":
                status = self.profile_status
                data = dict(user=dict(id=self.account, username=self.username))
            elif path == "/profile/owned-keys":
                assert query["game_ids"] == ["123456"]
                data = dict(page=1, per_page=50, owned_keys=[dict(id=4, game_id=ID)] if self.has_key else [])
            elif path == "/games/123456/uploads":
                data = dict(uploads=[self.full, self.demo])
            elif path == "/games/123456/download-sessions":
                assert method == "POST"
                data = dict(uuid="ephemeral")
            elif path in ("/uploads/81/download", "/uploads/82/download"):
                if path.startswith("/uploads/81/") and not self.authorized:
                    status = 403
                else:
                    status = 302
                    reply["Location"] = self.location + "&file=" + path.split("/")[2]
            else:
                raise AssertionError("Unexpected request")
        response = Response(data if isinstance(data, bytes) else json.dumps(data).encode())
        response.status, response.headers = status, reply
        yield response


class PlayerTests(unittest.TestCase):
    def setUp(self):
        self.fake = Provider()
        self.player = itch_player.Player(self.fake.request)
        self.channel = itch.channel(host_arch())
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.zip = Path(self.tmp.name) / "outer"

    def test_public_contract(self):
        source = itch.Source()
        source.open = self.fake.public.open
        self.assertEqual(source.resolve("Alice/Star-Hop"), dict(game_id=ID, project=PROJECT,
                         title="Star Hop", price="$4.99"))
        self.assertEqual(source.latest(ID, self.channel), "v1.0.0")
        self.assertIsNone(source.latest(ID, itch.channel("web")))
        self.assertEqual(registry.parts(GID), ("itch", "123456"))
        self.assertEqual(itch.game_id(2**63-1), "itch:9223372036854775807")
        for bad in ("@alice/game", "a.b/g", "https://alice.itch.io/g", "alice/../game", "alice/%2f",
                    "a/g#f", "a/g?f", "a:443/g", "ſ/g", "a/g\n"):
            with self.assertRaises(ValueError):
                itch.project(bad)
        for bad in ("01", "0", "+5", "alice/game", "１２", str(2**63)):
            with self.assertRaises(ValueError):
                registry.parts("itch:" + bad)
        for invalid in (False, 0, -1, 2**63, 1.0, "2"):
            with self.assertRaises(ValueError):
                itch.game_id(invalid)
        url = itch.API + "/wharf/latest?game_id=123456&channel_name=" + self.channel
        for value in ({}, {"latest": "v1-rc"}):
            self.fake.public.routes[url] = value
            self.assertIsNone(source.latest(ID, self.channel))
        for value in ({"errors": ["not available"]}, {"error": "missing"}, b'{"latest":1,"latest":2}'):
            self.fake.public.routes[url] = value
            with self.assertRaises(ValueError):
                source.latest(ID, self.channel)

    def start(self):
        return self.player.device_start("test-public", SCOPES, CHALLENGE)

    def test_device_to_profile_with_pkce(self):
        auth = self.start()
        self.assertEqual((auth.user_code, auth.expires_in, auth.interval), (CODE, 600, 5))
        self.assertEqual(auth.verification_uri_complete, PAIR)
        for private in (auth.device_code, PAIR, "test-qr-secret"):
            self.assertNotIn(private, repr(auth))
        self.fake.polls = ["pending", "approved"]
        self.assertEqual(self.player.device_poll("test-public", auth.device_code), ("pending", None))
        status, code = self.player.device_poll("test-public", auth.device_code)
        self.assertEqual((status, code), ("approved", AUTH_CODE))
        with self.assertRaises(ReleaseError) as cm:
            self.player.exchange(code, "wrong", "test-public", "urn:itchio:poll", SCOPES)
        self.assertEqual(cm.exception.kind, "itch_response")
        result = self.player.exchange(code, VERIFIER, "test-public", "urn:itchio:poll", SCOPES)
        self.assertEqual((result["account_id"], result["username"]), (71, "bob"))

    def test_device_verification_url(self):
        limit = PAIR.ljust(458, "a")
        for url in (limit, PAIR + "%41._~-"):
            self.fake.device["verification_uri_complete"] = url
            self.assertEqual(self.start().verification_uri_complete, url)
        for url in (None, 123, limit + "a", PAIR.replace("https:", "http:"), PAIR.replace("itch.io", "itch.io.evil"),
                    PAIR.replace("itch.io", "user@itch.io"), PAIR.replace("itch.io", "itch.io:443"),
                    PAIR.replace("itch.io", "[broken"), PAIR.replace("device?", "device/?"), PAIR.split("?")[0],
                    PAIR.split("=")[0] + "=", PAIR.replace("?code=", "?other="), PAIR + "&code=other",
                    PAIR + "&other=x", PAIR + "#", PAIR + "\\", PAIR + " ", PAIR + "\n", PAIR + "é",
                    PAIR + "%", PAIR + "%G0", PAIR + "%0a", PAIR + "%26code%3Dother"):
            with self.subTest(url=url), self.assertRaises(ReleaseError) as cm:
                self.fake.device["verification_uri_complete"] = url
                self.start()
            self.assertEqual(cm.exception.kind, "itch_response")

    def test_device_start_fields(self):
        for expires, interval in ((1, 1), (3600, 60)):
            self.fake.device.update(expires_in=expires, interval=interval)
            auth = self.start()
            self.assertEqual((auth.expires_in, auth.interval), (expires, interval))
        for field, values in (("user_code", (None, True, "123", "A"*33, "123 4", "ABC_4", "123Å")),
                              ("device_code", (None, True, "", "a"*1025, "ab c", "é", "abc\n")),
                              ("interval", (None, 0, 61, True, 1.0, "1")),
                              ("expires_in", (None, 0, 3601, True, 1.0, "1"))):
            for value in values:
                with self.subTest(field=field, value=value), patch.dict(self.fake.device, {field: value}):
                    with self.assertRaises(ReleaseError) as cm:
                        self.start()
                    self.assertEqual(cm.exception.kind, "itch_response")

    def test_device_poll_states_and_code(self):
        auth = self.start()
        for status in ("pending", "denied", "expired"):
            self.fake.polls = [dict(status=status, code="ignore")]
            self.assertEqual(self.player.device_poll("test-public", auth.device_code), (status, None))
        code = "é"*512
        self.fake.polls = [dict(status="approved", code=code)]
        self.assertEqual(self.player.device_poll("test-public", auth.device_code), ("approved", code))
        bad = [{}, dict(status="unknown"), dict(status=[]), dict(status="approved")]
        bad.extend(dict(status="approved", code=c) for c in (None, True, "", "x\n", "\ud800", code+"a"))
        for result in bad:
            with self.subTest(result=result), self.assertRaises(ReleaseError) as cm:
                self.fake.polls = [result]
                self.player.device_poll("test-public", auth.device_code)
            self.assertEqual(cm.exception.kind, "itch_response")

    def test_device_http_errors(self):
        auth = self.start()
        with self.assertRaises(ReleaseError) as cm:
            self.player.device_poll("test-public", "unknown")
        self.assertEqual(cm.exception.kind, "itch_response")
        for status, kind in ((400, "itch_response"), (401, "itch_response"), (403, "itch_unavailable"),
                             (404, "itch_unavailable"), (500, "server"), (TimeoutError(), "offline"),
                             (429, "rate_limit")):
            self.fake.start_status = self.fake.token_status = status
            self.fake.polls = [status]
            for method in (self.start, lambda: self.player.device_poll("test-public", auth.device_code),
                           lambda: self.player.exchange(AUTH_CODE, VERIFIER, "test-public", "urn:itchio:poll", SCOPES)):
                with self.subTest(status=status, method=method), self.assertRaises(ReleaseError) as cm:
                    self.player.retry_at = 0
                    method()
                self.assertEqual(cm.exception.kind, kind)
            self.assertFalse(self.fake.polls)
        self.fake.start_status = self.fake.token_status = 200
        self.player.retry_at = 0
        for status, kind in ((403, "itch_scope"), (404, "itch_unavailable")):
            with self.subTest(profile_status=status), self.assertRaises(ReleaseError) as cm:
                self.fake.profile_status = status
                self.player.exchange(AUTH_CODE, VERIFIER, "test-public", "urn:itchio:poll", SCOPES)
            self.assertEqual(cm.exception.kind, kind)

    def test_access(self):
        self.assertFalse(self.player.access(LINK, ID, self.channel).build)
        self.fake.has_key = True
        access = self.player.access(LINK, ID, self.channel)
        self.assertTrue(access.owned)
        self.assertIsNone(access.build)
        self.assertFalse(any(path == "/paid" for _, path, _, _ in self.fake.calls))
        self.fake.authorized = True
        build = self.player.access(LINK, ID, self.channel).build
        self.player.download(LINK, build, self.zip, None, lambda: None)
        self.assertEqual(self.zip.read_bytes(), self.fake.archives[81])
        self.assertEqual(self.fake.calls[-3][2], {"uuid": ["ephemeral"], "download_key_id": ["4"]})
        self.assertNotIn("key=", repr(build))

    def test_paginate_and_no_unrelated_keys(self):
        pages = [{"page": i, "per_page": 1, "owned_keys": rows} for i, rows in enumerate(
                 ([dict(id=2, game_id=ID)], [dict(id=3, game_id=ID)], []), 1)]
        with patch.object(self.player, "_json", side_effect=pages):
            self.assertEqual(self.player.keys(LINK, ID), [2, 3])
        pages[0]["owned_keys"][0]["game_id"] += 1
        with patch.object(self.player, "_json", side_effect=pages), self.assertRaises(ReleaseError):
            self.player.keys(LINK, ID)

    def test_free_and_redirect_guards(self):
        demo = itch.channel(host_arch(), "demo")
        build = self.player.access(LINK, ID, demo).build
        self.assertEqual(build.edition, "demo")
        for location in ("http://cdn.itch.zone/evil", "https://cdn.itch.zone@bad.test/",
                         "https://127.0.0.1/", "https://cdn.itch.zone:444/", "https://bad.test/",
                         "https://api.itch.io/evil", "https://[::1]/"):
            self.fake.location = location
            with self.assertRaises(ReleaseError):
                self.player.access(LINK, ID, demo)
        self.fake.location = SIGNED
        self.fake.demo = upload("demo", seq=2)
        with self.assertRaisesRegex(ReleaseError, "changed"):
            self.player.download(LINK, build, self.zip, None, lambda: None)

    def test_denials_and_rate_limit(self):
        for code, kind in ((403, "denied"), (401, "itch_auth"), (429, "rate_limit")):
            response = Response(b"secret")
            response.status, response.headers = code, {"Retry-After": "90"}
            player = itch_player.Player(lambda *args: response, clock=lambda: 1)
            with self.assertRaises(ReleaseError) as cm:
                player.profile(LINK.token)
            self.assertEqual(cm.exception.kind, kind)
            self.assertNotIn("secret", str(cm.exception))
        self.assertEqual(player.retry_at, 91)
        self.assertEqual(itch_player._retry_after("999999999999"), 3600)
        with patch("time.time", return_value=1):
            self.assertEqual(itch_player._retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), 3600)

    def test_missing_demo_flag_does_not_confuse_edition_or_grant_access(self):
        del self.fake.full["demo"]
        self.assertIsNone(self.player.access(LINK, ID, self.channel).build)
        self.fake.authorized = True
        self.assertEqual(self.player.access(LINK, ID, self.channel).build.edition, "full")
        del self.fake.demo["demo"]
        with self.assertRaises(ReleaseError):
            self.player.access(LINK, ID, itch.channel(host_arch(), "demo"))

    def test_invalid_upload_and_pending(self):
        for change in (dict(demo=True), dict(preorder=True), dict(storage="external"), dict(id=True),
                       dict(demo=None), dict(demo=0), dict(demo="false"),
                       dict(build=None), dict(platforms={"linux": "386"}), dict(type="soundtrack"),
                       dict(build=dict(upload()["build"], user_version=None)),
                       dict(build=dict(upload()["build"], game_id=7)), dict(build=dict(upload()["build"], state="queued"))):
            with self.assertRaises(ReleaseError):
                itch_player.select([dict(upload(), **change)], ID, self.channel, None)
        with self.assertRaises(ReleaseError):
            itch_player.select([upload(), upload()], ID, self.channel, None)

    def test_steady_transfer_can_exceed_thirty_minutes_and_stalls_still_fail(self):
        # Each read finishes inside the transport's 12-second socket timeout.
        response = Response(b"x" * 400)
        now = 0

        def slow_read(size):
            nonlocal now
            now += 5
            return response.read(1)

        player = itch_player.Player(lambda *args: response, clock=lambda: now)
        with patch.object(response, "read1", slow_read):
            player._spool(SIGNED, self.zip, None, lambda: None)
        self.assertGreater(now, 1800)
        self.assertEqual(self.zip.read_bytes(), b"x" * 400)

        response = Response()
        with patch.object(response, "read1", side_effect=[b"x", TimeoutError()]), self.assertRaises(ReleaseError) as cm:
            player._spool(SIGNED, self.zip.with_suffix(".stalled"), None, lambda: None)
        self.assertEqual(cm.exception.kind, "offline")

    def test_cdn_interruption_and_full_disk(self):
        self.fake.has_key = self.fake.authorized = True
        build = self.player.access(LINK, ID, self.channel).build

        @contextmanager
        def interrupted(method, url, headers, body):
            with self.fake.request(method, url, headers, body) as response:
                if url.startswith(SIGNED):
                    with patch.object(response, "read1", side_effect=[b"PK", ConnectionResetError(SIGNED)]):
                        yield response
                else:
                    yield response

        with self.assertRaises(ReleaseError) as cm:
            itch_player.Player(interrupted).download(LINK, build, self.zip, None, lambda: None)
        self.assertEqual(cm.exception.kind, "offline")
        self.assertNotIn("secret", str(cm.exception))
        with patch.object(itch_player, "available_space", return_value=1), self.assertRaises(OSError) as disk:
            self.player.download(LINK, build, self.zip.with_suffix(".retry"), None, lambda: None)
        self.assertEqual(disk.exception.errno, errno.ENOSPC)

    def unpack(self, data, arch=None, edition="full", check=lambda: None):
        self.zip.write_bytes(data)
        self.root = Path(tempfile.mkdtemp(dir=self.tmp.name))
        build = itch_player.Build(ID, itch.channel(arch or host_arch(), edition), 81, 8202, 1, "v1.0.0")
        return itch_package.unpack(self.zip, self.root, build, "star-hop", check)[0]

    def test_reject_duplicate_and_oversized_directory_before_parsing(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as wrapper:
            wrapper.writestr(itch.DESCRIPTOR, "{}")
            with self.assertWarns(UserWarning):
                wrapper.writestr(itch.DESCRIPTOR, "{}")
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError), self.assertRaises(ReleaseError):
            self.unpack(out.getvalue())

        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(package())) as src, zipfile.ZipFile(out, "w") as wrapper:
            for item in src.infolist():
                item.comment = b"x" * 4096
                wrapper.writestr(item, src.read(item))
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError), self.assertRaises(ReleaseError):
            self.unpack(out.getvalue())

    def test_space_for_wrapper_and_tree_only(self):
        self.fake.authorized = self.fake.has_key = True
        self.fake.archives[81] = package(tail=b"x" * (1 << 20))
        budget = len(self.fake.archives[81]) + 1024
        build = self.player.access(LINK, ID, self.channel).build
        root = self.zip.parent / "tree"
        root.mkdir()

        def space(_):
            files = {path for path in self.zip.parent.rglob("*") if path.is_file()}
            self.assertLessEqual(files, {self.zip, root / "bin/game", root / "couchmix.json"})
            return budget - sum(path.stat().st_size for path in files)

        with patch.object(itch_player, "available_space", space), patch("library.archives.available_space", space):
            self.player.download(LINK, build, self.zip, None, lambda: None)
            itch_package.unpack(self.zip, root, build, "star-hop", lambda: space(root))
        self.assertGreater(space(root), 0)
        self.assertTrue((root / "bin/game").is_file())

    def test_late_size_and_cancellation_after_tar_end(self):
        tail = b"x" * (1 << 20)
        for delta in (-1, 1):
            with self.subTest(delta=delta), self.assertRaises(ReleaseError) as cm:
                self.unpack(package(tail=tail, size_delta=delta))
            self.assertEqual(cm.exception.kind, "bad_archive")
            self.assertTrue((self.root / "couchmix.json").is_file())

        def cancel():
            if (self.root / "couchmix.json").is_file():
                raise ReleaseError("cancelled", "Cancelled")

        with self.assertRaises(ReleaseError) as cm:
            self.unpack(package(tail=tail), check=cancel)
        self.assertEqual(cm.exception.kind, "cancelled")

    def test_stream_to_tree_each_target(self):
        for arch in itch.ARCHS:
            for edition in ("full", "demo"):
                record = self.unpack(package(arch, edition), arch, edition)
                self.assertEqual(record.itch_release["arch"], arch)
                itch_package.validate_release(GID, record.tag, record.asset_id, record.itch_release)
        self.assertFalse(list(Path(self.tmp.name).rglob("*.tar.gz")))

    def test_reject_swaps_late_damage_and_bombs(self):
        for data in (package(change={"game_id": True}), package(change={"game_id": 12}), package("web"),
                     package(edition="demo"), package(slug="other"), package(change={"size": 5}),
                     package(change={"sha256": "0"*64}, tail=b"x" * 65536), package(extra="../bad"),
                     package(malformed=True), package(change={"format": True}), package()[:-1]):
            with self.assertRaises(ReleaseError):
                self.unpack(data)
        with patch.object(itch_package, "MAX_EXPANDED", 10), self.assertRaises(ReleaseError):
            self.unpack(package())
        with patch("library.archives.available_space", return_value=0), self.assertRaises(OSError) as cm:
            self.unpack(package())
        self.assertEqual(cm.exception.errno, 28)
        info = zipfile.ZipInfo("bad")
        info.external_attr = stat.S_IFLNK << 16
        with self.assertRaises(ValueError):
            itch_package._member(info)
        data = bytearray(package(tail=b"x"*100000, compression=zipfile.ZIP_STORED))
        data[data.index(b"x"*50000)+45000] = 0
        with self.assertRaises(ReleaseError):
            self.unpack(data)


if __name__ == "__main__":
    unittest.main()
