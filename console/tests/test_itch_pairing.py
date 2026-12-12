"""Offline receiver, route and per-profile credential invariants."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import hmac
import ipaddress
import os
from pathlib import Path
import socket
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from supervisor import itch_pairing as pairing


class Network(unittest.TestCase):
    def select(self, *, ip="192.168.1.10", device="eth0", backup=100, **interface):
        routes = [{"dev": "eth0", "metric": 10}, {"dev": "wlan0", "metric": backup}]
        choice = {"dev": device, "prefsrc": ip}
        config = {"ifname": "eth0", "operstate": "UP", "flags": ["UP", "LOWER_UP"],
                  "link_type": "ether", "addr_info": [{"local": ip, "prefixlen": 24, "scope": "global"}]}
        with patch.object(pairing, "_ip", side_effect=[routes, [choice], [dict(config, **interface)]]):
            return pairing.select_lan()

    def test_route_and_peers(self):
        lan = self.select()
        self.assertEqual(lan.device, "eth0")
        self.assertTrue(lan.peer("192.168.1.2"))
        for address in ("192.168.1.0", "192.168.1.255", "192.168.1.10", "192.168.2.10", "1.1.1.1"):
            self.assertFalse(lan.peer(address))
        for ip in ("10.0.2.35", "172.16.11.3", "172.31.88.9"):
            self.assertEqual(str(self.select(ip=ip).address.ip), ip)

    def test_no_private_wired_or_wifi_default(self):
        bad = [{"ip": ip} for ip in ("127.0.0.1", "0.0.0.0", "224.0.0.1", "192.168.1.255", "192.168.1.0",
                                      "169.254.1.2", "1.1.1.1", "172.32.0.2", "100.64.0.2")]
        bad.extend({"linkinfo": {"info_kind": kind}} for kind in ("tun", "wireguard", "veth", "bridge"))
        bad.extend([{"device": "tun0"}, {"backup": 10}, {"master": "br0"}, {"operstate": "DOWN"},
                    {"flags": ["UP"]}, {"flags": ["UP", "LOWER_UP", "POINTOPOINT"]}, {"addr_info": []}])
        for overrides in bad:
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.select(**overrides)
        for error in (OSError, ValueError, KeyError):
            with patch.object(pairing, "_ip", side_effect=error), self.assertRaises(ValueError):
                pairing.select_lan()


def request(receiver, code="test-códe", **overrides):
    fields = dict(sid=receiver._sid, addr=receiver._host, challenge=receiver._challenge,
                  c=pairing._encode(code.encode()))
    fields.update(overrides)
    message = "couchmix-itch-v1.{sid}.{addr}.{challenge}.{c}".format(**fields).encode()
    fields["mac"] = pairing._encode(hmac.digest(receiver._key, message, "sha256"))
    return ("GET /link/itch?sid={sid}&c={c}&mac={mac} HTTP/1.1\r\nHost: " + receiver._host +
            "\r\n\r\n").format(**fields).encode()


class Handoff(unittest.TestCase):
    def setUp(self):
        # Unit sockets never bind a real LAN. The browser suite exercises the
        # production peer check on an isolated RFC 1918 subnet.
        self.lan = pairing.LAN("local", ipaddress.IPv4Interface("127.0.0.1/8"), "")
        self.select = self.enterContext(patch.object(pairing, "select_lan", return_value=self.lan))
        self.enterContext(patch.object(pairing.LAN, "peer", return_value=True))
        self.receiver = pairing.Receiver(timeout=5)
        self.addCleanup(self.receiver.cancel)
        self.endpoint = self.receiver._listener.getsockname()

    def test_known_vector(self):
        key = bytes(range(32))
        sid = bytes(range(32, 48))
        verifier = bytes(range(48, 80))
        fake = self.enterContext(patch.object(pairing.socket, "socket")).return_value
        fake.getsockname.return_value = ("192.168.1.10", 49152)
        with patch.object(pairing.secrets, "token_bytes", side_effect=[key, sid, verifier]):
            receiver = pairing.Receiver()
        self.assertEqual(receiver._challenge, "f83nC9hdXQsHEZE_8X6ONhcwXB2CfSt9S1XjhVCHGFo")
        code = "fixture/code+one="
        raw = request(receiver, code)
        self.assertIn(b"&mac=Dpj8DTVFc0nezzYM8JMBPrsSQPCWfxQAGgpTcTtD3pU ", raw)
        self.assertEqual(receiver._verify(raw), code)
        receiver.cancel()

    def test_qr_and_pkce(self):
        receiver = self.receiver
        self.assertLessEqual(len(receiver.url.encode()), 458)
        self.assertTrue(receiver.url.startswith(pairing.REDIRECT_URI + "#v=1&sid="))
        self.assertNotIn(receiver._verifier, receiver.url)
        fragment = urlsplit(receiver.url).fragment
        values = parse_qs(fragment)
        self.assertEqual(list(values), ["v", "sid", "ip", "port", "challenge", "k"])
        self.assertEqual(pairing._decode(values["challenge"][0]),
                         hashlib.sha256(receiver._verifier.encode()).digest())
        self.assertEqual(len(pairing._decode(values["sid"][0])), 16)
        self.assertEqual(len(pairing._decode(values["k"][0])), 32)
        self.assertEqual(len(pairing._decode(receiver._verifier)), 32)
        self.assertEqual(values["ip"], [self.endpoint[0]])
        self.assertEqual(values["port"], [str(self.endpoint[1])])
        digest = hashlib.sha256(("#" + fragment).encode()).digest()
        self.assertEqual(receiver.comparison, "%06d" % (int.from_bytes(digest[:4], "big") % 1000000))

    def test_only_canonical_navigation(self):
        receiver = self.receiver
        raw = request(receiver)
        invalid = [
            raw.replace(b"GET", b"HEAD"), raw.replace(b"GET", b"POST"), raw.replace(b"link", b"other"),
            raw.replace(b"sid=", b"sid=x&sid="), raw.replace(b"&c=", b"&next=x&c="),
            raw.replace(b"Host:", b"host: foo\r\nHost:"), raw.replace(b"Host:", b"X: 1\r\nx: 2\r\nHost:"),
            raw.replace(b"127.0.0.1", b"localhost"), raw.replace(b"127.", b"0127."),
            raw.replace(b" HTTP/", b"= HTTP/"), raw.replace(b" HTTP/", b"&b=1 HTTP/"),
            raw + b"body", raw + raw, raw.rstrip(), raw[:-6] + b"0\r\n\r\n",
            request(receiver, sid="a" * 22), request(receiver, addr="192.168.1.10:49152"),
            request(receiver, challenge="x" * 43), request(receiver, c="AA"), request(receiver, c="AB"),
            request(receiver, c="AA="), request(receiver, c="x" * 1365), request(receiver, c="_w"),
            request(receiver, code=""), request(receiver, code="a" * 1025), request(receiver, code="a\nb"),
        ]
        for field in (b"sid", b"c", b"mac"):
            pos = raw.index(field + b"=") + len(field) + 1
            invalid.append(raw[:pos] + (b"x" if raw[pos] != 120 else b"y") + raw[pos + 1:])
        for header in (b"Sec-Purpose: prefetch", b"Purpose: prefetch", b"Sec-Fetch-Dest: image",
                       b"Sec-Fetch-Mode: cors", b"Content-Length: 0", b"Transfer-Encoding: chunked"):
            invalid.append(raw.replace(b"Host:", header + b"\r\nHost:"))
        for index, case in enumerate(invalid):
            with self.subTest(index=index):
                self.assertIsNone(receiver._verify(case))
        self.assertEqual(receiver._verify(raw), "test-códe")

    def test_invalid_does_not_consume_then_one_valid_request_closes_listener(self):
        receiver = self.receiver
        with ThreadPoolExecutor() as pool:
            waiter = pool.submit(receiver.wait)
            with socket.create_connection(self.endpoint, 2) as slow:
                slow.sendall(b"G")
                for bad in (True, False):
                    with socket.create_connection(self.endpoint, 2) as client:
                        raw = request(receiver)
                        client.sendall(raw.replace(b"GET", b"HEAD") if bad else raw)
                        response = client.makefile("rb").read()
                        self.assertIn(b"400" if bad else b"200 OK", response)
                        self.assertIn(b"Cache-Control: no-store", response)
                        self.assertIn(b"Referrer-Policy: no-referrer", response)
                        self.assertEqual(response.split(b"\r\n\r\n")[1], b"Check your TV")
            self.assertEqual(waiter.result(2), ("test-códe", receiver._verifier))
        with self.assertRaises(OSError):
            socket.create_connection(self.endpoint, 1)
        with self.assertRaises(ValueError):
            receiver.wait()

    def test_disconnected_phone_still_consumes_once(self):
        with socket.create_connection(self.endpoint, 2) as client:
            client.sendall(request(self.receiver))
        self.assertEqual(self.receiver.wait()[0], "test-códe")
        self.assertEqual(self.receiver._listener.fileno(), -1)

    def test_network_change_timeout_and_cancel(self):
        self.select.return_value = pairing.LAN("different", self.lan.address, "")
        with self.assertRaises(ValueError):
            self.receiver.wait()
        self.assertEqual(self.receiver._listener.fileno(), -1)
        receiver = pairing.Receiver(timeout=0)
        with self.assertRaises(TimeoutError):
            receiver.wait()
        self.assertEqual(receiver._listener.fileno(), -1)
        with ThreadPoolExecutor() as pool:
            receiver = pairing.Receiver()
            waiter = pool.submit(receiver.wait)
            receiver.cancel()
            receiver.cancel()
            with self.assertRaises(TimeoutError):
                waiter.result(1)
            self.assertEqual(receiver._listener.fileno(), -1)


class Vault(unittest.TestCase):
    def setUp(self):
        from library.store import Store
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(directory)
        self.addCleanup(self.store.close)
        self.first = self.store.active
        self.second = self.store.profile_command("add_profile", {"name": "Second"}, False)["id"]
        self.vault = pairing.Credentials(self.store)
        self.path = self.vault.path

    def save(self, **options):
        values = dict(profile=self.first, expected=None, account_id=55, username="bob", token="test-private-token",
                      client_id="test-client", scopes=pairing.SCOPES)
        return self.vault.save(**dict(values, **options))

    def test_revision_rotation_and_cancellation(self):
        original = self.save()
        self.assertEqual(self.vault.get(self.first), original)
        self.assertNotIn(original.token, repr(original))
        self.assertIsNone(self.vault.get(self.first, metadata_only=True).token)
        self.assertNotIn(original.token, "".join(self.store.db.iterdump()))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o700)
        first_file, = self.path.iterdir()
        self.assertEqual(stat.S_IMODE(first_file.stat().st_mode), 0o600)
        changed = self.save(username="new", expected=original.revision)
        self.assertNotEqual(changed.revision, original.revision)
        self.assertFalse(first_file.exists())
        self.assertFalse(self.vault.invalidate(self.first, original.revision))
        with self.assertRaises(ValueError):
            self.save(expected=original.revision)
        with self.assertRaises(ValueError):
            self.save(expected=changed.revision, account_id=56)
        self.assertEqual(self.vault.get(self.first), changed)
        self.assertTrue(self.vault.invalidate(self.first, changed.revision))
        expired = self.vault.get(self.first)
        self.assertIsNone(expired.token)
        self.assertFalse(expired.connected)
        self.assertEqual(expired.account_id, 55)
        self.assertNotEqual(expired.revision, changed.revision)
        with self.assertRaises(ValueError):
            self.save(expected=expired.revision, account_id=56)
        replaced = self.save(expected=expired.revision, account_id=56, replace=True)
        self.assertEqual(self.vault.get(self.first), replaced)

    def test_shared_token_has_one_copy_per_profile_and_no_backfill(self):
        first = self.save()
        second = self.save(profile=self.second)
        self.assertEqual(len(list(self.path.iterdir())), 2)
        self.assertTrue(self.vault.disconnect(self.first))
        self.assertIsNone(self.vault.get(self.first))
        self.assertFalse(self.vault.disconnect(self.first))
        self.assertEqual(self.vault.get(self.second), second)
        self.assertFalse(self.vault.invalidate(self.second, first.revision))
        self.store.profile_command("delete_profile", {"id": self.second}, False)
        self.assertIsNone(self.vault.get(self.second))
        (self.path / ("a" * 64)).write_text("orphan")
        pairing.Credentials(self.store)
        self.assertEqual(list(self.path.iterdir()), [])

    def test_missing_or_unsafe_files_never_yield_tokens(self):
        self.save()
        path, = self.path.iterdir()
        path.chmod(0o640)
        self.assertIsNone(self.vault.get(self.first).token)
        outside = self.path.parent / "outside"
        path.rename(outside)
        outside.chmod(0o600)
        path.symlink_to(outside)
        self.assertIsNone(self.vault.get(self.first).token)
        self.vault.disconnect(self.first)
        self.assertTrue(outside.exists())
        self.path.rmdir()
        self.path.symlink_to(outside.parent)
        with self.assertRaises(OSError):
            self.save()

    def test_failed_rotation_preserves_previous_credential(self):
        previous = self.save()
        with patch.object(os, "fsync", side_effect=OSError), self.assertRaises(OSError):
            self.save(expected=previous.revision)
        with self.assertRaises(sqlite3.IntegrityError):
            self.save(profile="unknown")
        self.assertEqual(self.vault.get(self.first), previous)
        self.assertEqual(len(list(self.path.iterdir())), 1)
        for changes in ({"scopes": "profile:me"}, {"account_id": True}, {"token": "a\nb"}, {"username": ""}):
            with self.assertRaises(ValueError):
                self.save(expected=previous.revision, **changes)
