"""The game's firewall and its actual transport, on an isolated miniature network."""

from contextlib import contextmanager
import ctypes.util
import ipaddress
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

CONSOLE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(CONSOLE))
from runner import jail, manifest, network


class Firewall(unittest.TestCase):
    def test_routes_resolver_and_admission(self):
        nets = network.forbidden_networks(
            [{"addr_info": [{"family": "inet", "local": "12.0.0.19"}]}],
            [{"dst": "13.0.0.0/24", "dev": "eth0", "scope": "link"},
             {"dst": "default", "dev": "eth0", "gateway": "14.0.0.1"},
             {"dst": "15.0.0.0/24", "dev": "eth0", "gateway": "14.0.0.1"}])
        for dst in (*network.FORBIDDEN4, "12.0.0.19", "13.0.0.0/24", "14.0.0.1"):
            self.assertTrue(any(ipaddress.ip_network(dst).subnet_of(n) for n in nets), dst)
        self.assertFalse(any(ipaddress.ip_address("15.0.0.10") in n for n in nets))
        rules = network.ruleset(nets, "127.0.0.53")
        self.assertEqual(rules.count("policy drop;"), 3)
        self.assertIn("ct count over 256 drop", rules)
        self.assertLess(rules.index("meta nfproto ipv6 drop"), rules.index('oifname "lo"'))
        self.assertLess(rules.index("ip daddr 10.0.2.3"), rules.index("ip daddr @forbidden4 drop"))
        self.assertNotIn("ip daddr 10.0.2.3", network.ruleset(nets, None))

    def test_vpn_split_defaults_leave_internet_routable_and_local_routes_blocked(self):
        for device in ({"flags": ["POINTOPOINT"]}, {"linkinfo": {"info_kind": "tun"}},
                       {"linkinfo": {"info_kind": "wireguard"}}):
            with self.subTest(device=device):
                nets = network.forbidden_networks(
                    [{"ifname": "vpn0", **device}],
                    [{"dst": "0.0.0.0/1", "dev": "vpn0", "scope": "link"},
                     {"dst": "128.0.0.0/1", "dev": "vpn0", "scope": "link"},
                     {"dst": "16.0.0.0/24", "dev": "vpn0"},
                     {"dst": "0.0.0.0/1", "dev": "eth0", "gateway": "17.0.0.1"}])
                for addr in ("8.8.8.8", "200.0.0.1"):
                    self.assertFalse(any(ipaddress.IPv4Address(addr) in n for n in nets), addr)
                for addr in ("16.0.0.3", "17.0.0.1"):
                    self.assertTrue(any(ipaddress.IPv4Address(addr) in n for n in nets), addr)
        # A wide, directly attached Ethernet LAN still takes precedence.
        nets = network.forbidden_networks([{"ifname": "eth0", "flags": ["BROADCAST"]}],
                                          [{"dst": "128.0.0.0/1", "dev": "eth0", "scope": "link"}])
        self.assertTrue(any(ipaddress.IPv4Address("200.0.0.1") in n for n in nets))

    def test_ipv4_routes_with_ipv6_nexthops_and_policy_routes(self):
        nets = network.forbidden_networks([], [
            {"dst": "15.0.0.0/8", "via": {"family": "inet6", "host": "fe80::1"}, "dev": "eth0"},
            {"dst": "16.0.0.0/8", "nexthops": [{"gateway": "fe80::2", "dev": "eth0"},
                                                 {"gateway": "18.0.0.1", "dev": "eth1"}]},
            *({"dst": "17.0.0.0/8", "dev": "lo", "type": t}
              for t in ("blackhole", "unreachable", "prohibit", "throw"))])
        for addr in ("15.0.0.1", "16.0.0.1", "17.0.0.1"):
            self.assertFalse(any(ipaddress.IPv4Address(addr) in n for n in nets), addr)
        self.assertTrue(any(ipaddress.IPv4Address("18.0.0.1") in n for n in nets))

    def test_transport_disables_port_and_loopback_mapping(self):
        argv = network.pasta_command(123, "/private/pid", "127.0.0.53", "/private/game.netns")
        for option in ("--tcp-ports", "--tcp-ns", "--udp-ports", "--udp-ns",
                       "--map-host-loopback", "--map-guest-addr"):
            self.assertEqual(argv[argv.index(option) + 1], "none", option)
        for option in ("--no-map-gw", "--no-splice", "--no-icmp", "--ipv4-only"):
            self.assertIn(option, argv)
        self.assertEqual(argv[argv.index("--dns-forward") + 1], network.DNS)
        self.assertNotIn("--dns-forward", network.pasta_command(123, "/pid", None, "/netns"))

    def test_no_host_resolver(self):
        with mock.patch.object(Path, "read_text", return_value="nameserver ::1\n"):
            self.assertIsNone(network.nameserver())
        with mock.patch.object(Path, "read_text", side_effect=FileNotFoundError):
            self.assertIsNone(network.nameserver())


@contextmanager
def held_game(root, script, *, online=True):
    game = root / "app"
    game.mkdir(exist_ok=True)
    (game / "play").write_text("#!/usr/bin/python3\n" + textwrap.dedent(script))
    (game / "play").chmod(0o755)
    (game / "couchmix.json").write_text('{"games":{"network":{"exec":["play"]}}}')
    man = manifest.load_tree(game)
    j = jail.Jail(game, None, man, network=online, data_dir=root / "data", environ={}, dri=[], shim="/dev/null")
    proc = None
    try:
        argv, fds = j.build()
        proc = subprocess.Popen(["setpriv", "--ambient-caps=-all", *argv], pass_fds=fds, start_new_session=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        j.close()
        yield j, proc
    finally:
        if proc is not None:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate(timeout=3)
        j.release()


def namespace_tools():
    if (not all(shutil.which(tool) for tool in ("bwrap", "pasta", "ip", "unshare", "mount", "nsenter", "setpriv"))
            or not ctypes.util.find_library("nftables") or not os.path.exists("/dev/net/tun")
            or not jail.seccomp or not hasattr(os, "setns")):
        return False
    probe = subprocess.run(["unshare", "--map-current-user", "--keep-caps", "--mount", "--net",
                            "ip", "link", "add", "testveth0", "type", "veth", "peer", "testveth1"],
                           capture_output=True)
    return probe.returncode == 0


class Transport(unittest.TestCase):
    def test_live_namespaces(self):
        if not namespace_tools():
            self.skipTest("needs user namespaces, TUN, bwrap, pasta, libnftables and veth")
        orig = [str(os.stat("/proc/self/ns/" + name).st_ino) for name in ("net", "mnt")]
        test = subprocess.run(
            ["unshare", "--map-current-user", "--keep-caps", "--mount", "--net",
             sys.executable, "-m", "runner.tests.test_game_network", "--isolated", *orig],
            cwd=CONSOLE, capture_output=True, text=True, timeout=45)
        self.assertEqual(test.returncode, 0, test.stdout + test.stderr)


# This fixture has no route to the real host or internet. The peer's public
# address is reached via its private gateway, while a second public prefix
# represents a locally connected LAN which must still be denied.
PEER = """
import select, socket, sys
print("namespace", flush=True)
sys.stdin.readline()
tcp = socket.create_server(("", 6000), backlog=512)
dns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
dns.bind(("10.23.0.1", 53))
public_dns = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
public_dns.bind(("16.9.8.7", 53))
tcp_dns = socket.create_server(("", 53))
conns = []
print("listening", flush=True)
while True:
    for s in select.select([tcp, tcp_dns, dns, public_dns], [], [])[0]:
        if s in (dns, public_dns):
            request, sender = s.recvfrom(512)
            # One IPv4 A answer to the original question.
            question = request[12:request.index(bytes([0]), 12) + 5]
            reply = request[:2] + bytes.fromhex("81800001000100000000") + question
            s.sendto(reply + bytes.fromhex("c00c000100010000003c0004") + socket.inet_aton(
                "16.9.8.7" if s is dns else "16.9.8.8"), sender)
        elif s is tcp_dns:
            c, _ = s.accept()
            c.sendall(socket.inet_aton(c.getsockname()[0]))
            c.close()
        else:
            c, _ = s.accept()
            c.sendall(b"ok")
            conns.append(c)
"""


def isolated_cases():
    # Adopt pasta if its immediate parent is deliberately crashed below. A CI
    # container's PID 1 can be a test command with no orphan-reaping loop.
    assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        resolv = root / "resolv.conf"
        resolv.write_text("")
        subprocess.run(["mount", "--bind", str(resolv), "/etc/resolv.conf"], check=True)
        # No external route, and an empty /etc/resolv.conf; still launchable.
        with held_game(root, """
                import os, shutil, socket, ssl
                assert ssl.create_default_context().get_ca_certs()
                assert os.environ["COUCHMIX_DATA_DIR"] == "/data"
                open("/data/item", "w").write("live")
                assert open("/data/item").read() == "live"
                try: socket.gethostbyname("offline.example")
                except socket.gaierror: pass
                else: raise AssertionError("unexpected offline DNS answer")
                shutil.copy("/usr/bin/true", "/data/full-game")
                os.execv("/data/full-game", ["/data/full-game"])
                """) as (j, p):
            j.start_network()
            _, err = p.communicate(timeout=8)
            assert p.returncode == 0, err
        with held_game(root, 'open("/data/ran", "w").close()') as (j, p):
            # A foreign namespace identity must never install a table or
            # release the game, even when the supervisor closes its own FDs.
            assert j.read_info(2)
            j.net_inode += 1
            try:
                j.start_network()
            except RuntimeError as error:
                assert "namespace" in str(error), str(error)
            else:
                raise AssertionError("unexpected startup success")
            j.release()
            assert p.poll() is None and not (root / "data/ran").exists()
        resolv.write_text("nameserver 10.23.0.1\n")
        peer = subprocess.Popen(["unshare", "--net", sys.executable, "-c", PEER],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            assert peer.stdout.readline().strip() == "namespace"
            peer_ns = ["nsenter", "-t", str(peer.pid), "-n"]
            commands = [
                ["ip", "link", "add", "host0", "type", "veth", "peer", "peer0"],
                ["ip", "link", "set", "peer0", "netns", str(peer.pid)],
                ["ip", "addr", "add", "10.23.0.2/24", "dev", "host0"],
                ["ip", "addr", "add", "17.23.0.2/24", "dev", "host0"],
                ["ip", "link", "set", "host0", "up"],
                ["ip", "route", "add", "default", "via", "10.23.0.1"],
                [*peer_ns, "ip", "link", "set", "lo", "up"],
                [*peer_ns, "ip", "link", "set", "peer0", "up"],
                [*peer_ns, "ip", "addr", "add", "10.23.0.1/24", "dev", "peer0"],
                [*peer_ns, "ip", "addr", "add", "17.23.0.1/24", "dev", "peer0"],
                [*peer_ns, "ip", "addr", "add", "16.9.8.7/32", "dev", "lo"],
            ]
            for cmd in commands:
                subprocess.run(cmd, check=True)
            peer.stdin.write("go\n")
            peer.stdin.flush()
            assert peer.stdout.readline().strip() == "listening"
            # The synthetic LAN uses a veth, so inject only interface selection.
            # Even an online game must not be able to open the phone listener.
            from supervisor import itch_pairing
            lan = itch_pairing.LAN("host0", ipaddress.IPv4Interface("10.23.0.2/24"), "10.23.0.1")
            with mock.patch.object(itch_pairing, "select_lan", return_value=lan):
                receiver = itch_pairing.Receiver()
            try:
                target = receiver._listener.getsockname()
                with socket.create_connection(target, 1):
                    pass
                for online in (False, True):
                    with held_game(root, f"""
                            import os, socket
                            assert not any("ITCH" in name for name in os.environ)
                            try: socket.create_connection({target!r}, .2)
                            except OSError: pass
                            else: raise AssertionError("reached pairing listener")
                            """, online=online) as (j, p):
                        j.start_network()
                        _, err = p.communicate(timeout=3)
                        assert p.returncode == 0, err
            finally:
                receiver.cancel()
            with socket.create_server(("127.0.0.1", 6000)), held_game(root, """
                    import os, socket
                    assert socket.gethostbyname("game.example") == "16.9.8.7"
                    for addr, dest in (("10.0.2.3", "10.23.0.1"), ("16.9.8.7", "16.9.8.7")):
                        with socket.create_connection((addr, 53), 1) as s:
                            assert s.recv(4, socket.MSG_WAITALL) == socket.inet_aton(dest)
                    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                        s.settimeout(1)
                        question = bytes.fromhex("1234010000010000000000000467616d65076578616d706c650000010001")
                        s.sendto(question, ("16.9.8.7", 53))
                        assert s.recv(512)[-4:] == socket.inet_aton("16.9.8.8")
                    for addr in ("10.23.0.1", "17.23.0.1"):
                        try: socket.create_connection((addr, 53), .15)
                        except OSError: pass
                        else: raise AssertionError(addr)
                    for addr in ("127.0.0.1", "10.23.0.1", "17.23.0.1", "10.0.2.3"):
                        try: socket.create_connection((addr, 6000), .15)
                        except OSError: pass
                        else: raise AssertionError(addr)
                    held = []
                    for _ in range(260):
                        try:
                            s = socket.create_connection(("16.9.8.7", 6000), .3)
                        except TimeoutError:
                            break
                        assert s.recv(2) == b"ok"
                        held.append(s)
                    assert 240 <= len(held) <= 256, len(held)
                    """) as (j, p):
                j.start_network()
                reaper = j.network_session.process
                kids = jail.children(reaper.pid)
                assert len(kids) == 1, kids  # only pasta survives setup
                with os.fdopen(os.pidfd_open(kids[0]), "rb", buffering=0) as transport:
                    _, err = p.communicate(timeout=15)
                    assert p.returncode == 0, err
                    j.release()
                    assert select.select([transport], [], [], 1)[0], "pasta survived game exit"
            for ending in ("supervisor_exit", "route_change", "reaper_crash"):
                with held_game(root, "import time; time.sleep(20)") as (j, p):
                    j.start_network()
                    reaper = j.network_session.process
                    session_dir = Path(j.network_session.directory.name)
                    pasta, = jail.children(reaper.pid)
                    with os.fdopen(os.pidfd_open(pasta), "rb", buffering=0) as transport:
                        if ending == "route_change":
                            subprocess.run(["ip", "addr", "add", "18.23.0.1/32", "dev", "lo"], check=True)
                        elif ending == "reaper_crash":
                            reaper.kill()
                            j.wait_network()
                        else:
                            # When the supervisor dies, this lifetime pipe closes.
                            reaper.stdin.close()
                        assert reaper.wait(timeout=3) == (-signal.SIGKILL if ending == "reaper_crash" else 0)
                        assert p.poll() is None, "network loss ended the game"
                        assert select.select([transport], [], [], 1)[0], "pasta outlived its reaper"
                        assert not session_dir.exists()
                        if ending == "reaper_crash":
                            os.waitpid(pasta, 0)
                        try:
                            os.killpg(reaper.pid, 0)
                        except ProcessLookupError:
                            pass
                        else:
                            raise AssertionError("network process group survived shutdown")
            # A console without an IPv4 resolver still permits a game's
            # explicit public DNS, while the private forwarder stays closed.
            resolv.write_text("")
            with held_game(root, """
                    import socket
                    with socket.create_connection(("16.9.8.7", 53), 1) as s:
                        assert s.recv(4, socket.MSG_WAITALL) == socket.inet_aton("16.9.8.7")
                    try: socket.create_connection(("10.0.2.3", 53), .15)
                    except OSError: pass
                    else: raise AssertionError("unexpected DNS forwarder")
                    """) as (j, p):
                j.start_network()
                _, err = p.communicate(timeout=3)
                assert p.returncode == 0, err
            with held_game(root, """
                    import socket
                    assert socket.if_nameindex() == [(1, 'lo')]
                    """, online=False) as (j, p):
                j.start_network()
                _, err = p.communicate(timeout=3)
                assert p.returncode == 0, err
        finally:
            peer.kill()
            peer.communicate()


if __name__ == "__main__" and sys.argv[1:2] == ["--isolated"]:
    # Never modify network or resolver state in the caller's namespaces.
    assert all(os.stat("/proc/self/ns/" + ns).st_ino != int(inode)
               for ns, inode in zip(("net", "mnt"), sys.argv[2:], strict=True))
    isolated_cases()
