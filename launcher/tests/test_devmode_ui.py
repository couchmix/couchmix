#!/usr/bin/env python3
"""Developer mode's screens in the launcher, headless (as
test_network_ui): About's Developer mode row from the pad, the Developer
mode screen off, turning on, and on (the command to run, the keys, how
the last pairing went), a computer pairing over TCP as couchmix pair
does, its prompt over Home and over the Developer mode screen with the
code, Allow adding its key and Don't allow not, Turn off's question, a
console set up by setup.sh, and one without developer mode, in light and
dark, each on the window and readable, and Settings saying it's on.

Against the fake library supervisor's design seed, couchmix-bt's fake,
and the real couchmix-system, its devmode.py over the real root helper's
logic (devhelper.py) behind a pretend systemctl and a pretend root
filesystem. Needs PySide6: in the launcher test image
(console/sim/Dockerfile.launcher), from the repo root,

  docker run --rm -v "$PWD":/repo:ro -w /repo/launcher couchmix-sim-launcher python3 -m unittest -v tests.test_devmode_ui

With COUCHMIX_SCREENS=<dir> it saves what it renders there.
"""

import base64
import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from driver import Driver, CONSOLE, qt  # noqa: E402

sys.path.insert(0, os.path.join(CONSOLE, "tests"))
sys.path.insert(0, os.path.join(REPO, "system"))
sys.path.insert(0, os.path.join(REPO, "system", "tests"))

from couchmix_system import devhelper  # noqa: E402
from test_devhelper import ED, Run, line  # noqa: E402

if qt:
    from couchmix_launcher import devmode, theme
    from test_settings_ui import System
    from test_system_ui import design_tv

PRO = "E4:17:D8:00:00:01"
LAPTOP_KEY = line(b"ssh-ed25519", bytes(range(32, 64)), comment="laptop")
HOST_KEY = line(b"ssh-ed25519", bytes(range(100, 132)), comment="root@couchmix")
MACHINE_ID = "0123456789abcdef0123456789abcdef"
CONSOLE_ID = "21a43c32dcb2"  # info.console_id's for MACHINE_ID


def blob(keyline):
    return base64.b64decode(keyline.split()[1])


def lp(b):
    return len(b).to_bytes(4, "big") + b


def pair_code(console_id, nc, ns, client=ED, host=HOST_KEY, development=False):
    """The code, as couchmix works it out (couchmix-system's pair_code)."""
    domain = b"couchmix-pair-development-v1\0" if development else b"couchmix-pair-v1\0"
    h = hashlib.sha256(domain + lp(blob(client)) + lp(blob(host)) + lp(console_id.encode())
                       + lp(nc) + lp(ns)).digest()
    return "%06d" % (int.from_bytes(h[:8], "big") % 1_000_000)


class DevSystem(System if qt else object):
    """couchmix-system in a thread, as test_settings_ui's, with developer
    mode over a pretend root: systemctl starting the helper's units runs
    the helper's own logic there (held at gate while the test looks at
    the screen turning on)."""

    def __init__(self, tmp, sup_sock, locked=False, installed=True):
        self.paths = devhelper.Paths(os.path.join(tmp, "root"))
        self.home = os.path.join(tmp, "home")
        os.makedirs(self.home, exist_ok=True)
        self.keys = os.path.join(self.home, ".ssh", "authorized_keys")
        helper = os.path.join(tmp, "couchmix-devmode")
        if installed:
            open(helper, "w").close()
        if locked:
            os.makedirs(os.path.dirname(self.paths.marker))
            with open(self.paths.marker, "w") as f:
                f.write("# setup.sh\n")
            devhelper.add_key(self.keys, devhelper.parse_key(ED))
        self.inner = Run()
        self.gate = threading.Event()
        self.gate.set()
        self.ssh = "active" if locked else "inactive"
        host_key = os.path.join(tmp, "ssh_host_ed25519_key.pub")
        with open(host_key, "w") as f:
            f.write(HOST_KEY + "\n")
        machine_id = os.path.join(tmp, "machine-id")
        with open(machine_id, "w") as f:
            f.write(MACHINE_ID + "\n")
        super().__init__(tmp, sup_sock, outs=design_tv(), devmode_root=self.paths.root, devmode_helper=helper,
                         devmode_port=0, devmode_keys=self.keys, mdns_publish="true", devmode_groups=[],
                         devmode_host_key=host_key, machine_id=machine_id)

    def run(self, args, **kw):
        if args[:3] == ["systemctl", "is-active", "ssh.service"]:
            return subprocess.CompletedProcess(args, 0, self.ssh + "\n", "")
        if args[:3] == ["systemctl", "--no-ask-password", "start"]:
            self.gate.wait(10)
            verb = args[3].split("@")[1].split(".")[0]
            h = devhelper.Helper(self.paths, run=self.inner, user=self.svc.devmode.user, as_user=lambda fn: fn(),
                                 groups=[], out=lambda m: None)
            h.home = lambda: self.home
            getattr(h, verb)()
            self.ssh = "active" if verb == "on" else "inactive"
            return subprocess.CompletedProcess(args, 0, "", "")
        return System.run(args, **kw)


@unittest.skipIf(qt is None, "needs PySide6")
class DevModeScreens(Driver, unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="devmode-")
        self.sock = os.path.join(self.tmp, "sup.sock")

    def tearDown(self):
        self.assertEqual(self.qml_warnings(), [])

    def ready(self, **dev):
        import fake_bt
        import fake_library_supervisor as fls
        self.bt = fake_bt.FakeBt(os.path.join(self.tmp, "bt.sock"))
        self.addCleanup(self.bt.close)
        self.bt.paired[PRO] = {"name": "Pro Controller", "connected": True}
        self.fake = fls.Fake(types.SimpleNamespace(socket=self.sock, seed="design", play_seconds=600,
                                                   launch_seconds=0.2))
        self.fake.start()
        self.addCleanup(self.fake.close)
        for _ in range(100):
            if os.path.exists(self.sock):
                break
            time.sleep(0.02)
        self.dsys = DevSystem(self.tmp, self.sock, **dev)
        self.addCleanup(self.dsys.close)
        la = self.launcher(bt_socket=self.bt.path, system_socket=self.dsys.path)
        self.input({"event": "pads", "pads": [{"key": PRO.lower(), "slot": 0, "name": "Pro Controller",
                                               "battery": None, "has_home": True, "silent": False,
                                               "layout": "nintendo"}]})
        self.assertTrue(self.pump(lambda: la.has_library and la.look() == "content" and la.output()
                                  and la.dev.get("available") is not None and la.sys_info, timeout=10))
        self.backend.wrap(self.no_toasts)()
        return la

    def no_toasts(self):
        self.la.toast_queue.clear()
        self.la.toast = None

    def both(self, name, then=None):
        self.backend.wrap(self.no_toasts)()
        for mode in ("light", "dark"):
            self.look(mode)
            self.shot(f"{name}-{mode}")
            if then:
                then(mode)
        self.look("light")

    def checked(self, name):
        """The page fits below the top bar and its text stays readable."""
        def check(mode):
            self.draw()
            w, h = self.view.width(), self.view.height()
            bar = self.box(self.item("topBar"))

            for it, (left, top, right, bottom) in self.drawn(self.item("devPage")):
                where = f"{name} ({mode}): {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
                self.assertTrue(left >= 0 and top >= bar[3] and right <= w and bottom <= h, where)
            self.readable("devPage")
        self.both(name, check)

    def readable(self, name):
        """Every word holds 4.5:1 against what's under it: the ground, or
        a raised panel."""
        t = self.backend.views["theme"]
        seen = []

        def walk(it, fill):
            if it.objectName() == "devButton":
                fill = it.property("fill").name()
            elif it.objectName() in ("devCommandPanel", "devStatus", "devRows"):
                fill = t["raised"]
            elif it.objectName() == "dialogCode":
                fill = t["raised2"]
            elif it.objectName() in ("dialogYes", "dialogNo"):
                fill = it.property("fill").name()
            if not it.isVisible():
                return
            if it.inherits("QQuickText") and it.property("text"):
                c = it.property("color").name()
                seen.append(it.property("text"))
                self.assertGreaterEqual(theme.contrast(c, fill or t["ground"]), 4.5,
                                        f"{it.property('text')!r}: {c} on {fill or t['ground']}")
            for child in it.childItems():
                walk(child, fill)
        walk(self.item(name), None)
        self.assertTrue(seen, name)

    def to_about(self):
        la = self.la
        self.tap("up")
        self.tap("right", 5)
        self.tap("a")
        self.assertEqual(la.screen, "settings")
        self.tap("down", [s for s, _ in la.sections()].index("about"))
        self.assertEqual(la.section(), "about")
        return la

    def open_it(self):
        la = self.la
        self.tap("a")  # in, on Developer mode
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.screen == "devmode"))
        self.assertTrue(self.pump(lambda: self.backend.views["devmode"].get("title") == "Developer mode"))

    def ask(self, name="Test Mac", development=False):
        """couchmix pair from "the Mac", up to the prompt on the TV
        (messages 1-4): the session, and the code it works out."""
        self.assertTrue(self.pump(lambda: self.dsys.svc.devmode.pairer.listening, timeout=10))
        time.sleep(1.05)  # couchmix-system's TRY_GAP_S since the last
        nc = os.urandom(32)
        key = LAPTOP_KEY if development else ED
        msg = dict(pair=1, key=key, name=name, commit=hashlib.sha256(b"couchmix-pair-commit\0" + nc).hexdigest())
        if development:
            msg["access"] = "development"
        with socket.create_connection(("127.0.0.1", self.dsys.svc.devmode.pairer.port), timeout=10) as s:
            f = s.makefile("rb")
            s.sendall((json.dumps(msg) + "\n").encode())
            hello = json.loads(f.readline())
            self.assertTrue(hello.get("ok"), hello)
            self.assertEqual((hello["id"], hello["host_key"].split()[:2]), (CONSOLE_ID, HOST_KEY.split()[:2]))
            s.sendall((json.dumps({"reveal": nc.hex()}) + "\n").encode())
            r = json.loads(f.readline())
        self.assertEqual((r.get("ok"), r.get("pending")), (True, True), r)
        return r["session"], pair_code(hello["id"], nc, bytes.fromhex(hello["nonce"]), key, development=development)

    def wait(self, session):
        """pair_wait, sent: read its answer once the TV has one."""
        s = socket.create_connection(("127.0.0.1", self.dsys.svc.devmode.pairer.port), timeout=10)
        self.addCleanup(s.close)
        s.sendall((json.dumps({"pair_wait": session}) + "\n").encode())
        return s.makefile("rb")

    def prompt(self, code):
        """The prompt's up, with the code couchmix worked out."""
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("kind") == "devpair", timeout=10))
        d = self.backend.views["dialog"]
        self.assertEqual((d["title"], d["code"], d["who"], d["focus"]),
                         ("Allow this computer?", code[:3] + " " + code[3:], "Test Mac", "no"))
        self.assertEqual(self.item("dialogCodeDigits").property("text"), d["code"])
        return d

    def checked_prompt(self, name):
        def check(mode):
            self.draw()
            w, h = self.view.width(), self.view.height()
            for it, (left, top, right, bottom) in self.drawn(self.item("dialogBox")):
                where = f"{name} ({mode}): {it.objectName() or type(it).__name__} at {(left, top, right, bottom)}"
                self.assertTrue(left >= 0 and top >= 0 and right <= w and bottom <= h, where)
            self.readable("dialogBox")
        self.both(name, check)

    def test_from_off_to_paired_and_back_off(self):
        la = self.ready()
        self.to_about()
        self.both("settings-about-devmode-off", lambda m: self.assertTrue(self.item("setPane").isVisible()))
        facts = {r["label"]: r["detail"] for r in la.settings_view()["groups"][0]["rows"]}
        self.assertEqual(facts["Console ID"], CONSOLE_ID)
        self.open_it()
        self.assertEqual(self.backend.views["devmode"]["buttons"], ["Turn on", "Cancel"])
        self.checked("devmode-off")
        # Turn on, held a moment to see it turning.
        self.dsys.gate.clear()
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: la.dev.get("busy") == "on"))
        self.assertEqual(self.backend.views["devmode"]["status"], "Turning on...")
        self.assertTrue(self.pump(lambda: "devmode" in self.backend.anims), "the spinner turns")
        self.checked("devmode-turning-on")
        self.dsys.gate.set()
        self.assertTrue(self.pump(lambda: la.dev.get("on") and self.dsys.svc.devmode.pairer.listening,
                                  timeout=10))
        v = self.backend.views["devmode"]
        self.assertEqual((v["command"], v["buttons"]), ("couchmix pair", ["Done", "Turn off"]))
        self.assertFalse(os.path.exists(self.dsys.paths.sudoers), "developer mode alone: no sudo")
        self.assertEqual((v["rows"][-1]["label"], v["rows"][-1]["detail"]), ("System access", devmode.SYSTEM_OFF))
        self.checked("devmode-on")
        # Home, and "the Mac" asks: the prompt comes over it.
        self.tap("home")
        self.assertTrue(self.pump(lambda: la.screen == "home"))
        session, code = self.ask()
        self.prompt(code)
        self.tap("left")
        self.tap("a")  # Allow, too soon: not taken
        self.assertEqual((la.screen, self.backend.views["dialog"]["focus"]), ("home", "yes"))
        self.checked_prompt("devmode-pair-prompt")
        reply = self.wait(session)
        time.sleep(devmode.CONFIRM_SETTLE_S)
        self.tap("a")  # Allow
        r = json.loads(reply.readline())
        self.assertEqual((r["ok"], r["added"], r["id"]), (True, True, CONSOLE_ID))
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"] == {}))
        with open(self.dsys.keys) as f:
            self.assertEqual(f.read(), ED + "\n")
        # The Developer mode screen says so.
        self.to_about()
        self.open_it()
        rows = {r["label"]: r["detail"] for r in self.backend.views["devmode"]["rows"]}
        self.assertEqual((rows["Keys"], rows["Last pairing"]), ("1", "Allowed me@mac"))
        self.checked("devmode-on-paired")
        details = [it for it, _ in self.drawn(self.item("devRows")) if it.objectName() == "devRowDetail"]
        self.assertEqual(details[-1].property("text"), devmode.SYSTEM_OFF)
        self.assertFalse(details[-1].property("truncated"), "the command in full")
        # Turn off: asked first, on Cancel.
        self.tap("right")
        self.tap("a")
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"].get("title") == "Turn off developer mode?"))
        self.assertEqual(self.backend.views["dialog"]["focus"], "no")
        self.both("devmode-turn-off-dialog")
        self.tap("left")
        self.tap("a")
        self.assertTrue(self.pump(lambda: not la.dev.get("on") and not la.dev.get("busy"), timeout=10))
        self.assertFalse(os.path.exists(self.dsys.keys))
        self.assertFalse(os.path.exists(self.dsys.paths.sudoers))
        self.assertTrue(self.pump(lambda: not self.dsys.svc.devmode.pairer.listening))
        self.tap("b")
        self.assertTrue(self.pump(lambda: la.screen == "settings"))
        self.assertEqual(la.settings_view()["groups"][1]["rows"][0]["detail"], "Off")

    def test_dont_allow_over_the_screen(self):
        la = self.ready(locked=True)  # on already, and listening
        self.to_about()
        self.open_it()
        session, code = self.ask()
        self.prompt(code)
        self.tap("a")  # Don't allow, too soon: not taken
        self.assertEqual((la.screen, self.backend.views["dialog"]["kind"]), ("devmode", "devpair"),
                         "over the screen that was up")
        self.checked_prompt("devmode-pair-prompt-over-devmode")
        reply = self.wait(session)
        time.sleep(devmode.CONFIRM_SETTLE_S)
        self.tap("a")
        self.assertEqual(json.loads(reply.readline()), {"ok": False, "error": "declined"})
        self.assertTrue(self.pump(lambda: self.backend.views["dialog"] == {}))
        with open(self.dsys.keys) as f:
            self.assertEqual(f.read(), ED + "\n", "setup.sh's key, and nothing more")
        self.assertTrue(self.pump(lambda: (la.dev["pair"].get("last") or {}).get("result") == "declined"))
        rows = {r["label"]: r["detail"] for r in self.backend.views["devmode"]["rows"]}
        self.assertEqual(rows["Last pairing"], "Didn't allow me@mac")

    def test_development_pairing_project_access_and_revocation(self):
        """Real system and supervisor, temporary home, no running SSH service."""
        from game_fixture import Supervisor, fake_runner, stage_game

        def pin():
            self.assertTrue(self.la.pin)
            for key in ("rb", "up", "right", "down", "start"):
                self.tap(key)

        sup = Supervisor(os.path.join(self.tmp, "home", "couchmix"), runner=fake_runner(self.tmp),
                         env={"HTTPS_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""})
        self.addCleanup(sup.cleanup)
        self.assertTrue(sup.start().call("parental_setup", pin="0123")["ok"])
        self.sock = sup.sock
        self.dsys = DevSystem(self.tmp, self.sock, locked=True)
        self.addCleanup(self.dsys.close)
        la = self.launcher(system_socket=self.dsys.path)
        self.assertTrue(self.pump(lambda: la.restricted and la.has_library and la.look() == "content"))
        session, code = self.ask(development=True)
        self.assertTrue(self.pump(lambda: la.devpair_shown()))
        fp = devhelper.parse_key(LAPTOP_KEY).fingerprint()
        self.checked_prompt("development-warning")
        self.assertEqual(self.item("dialogFrom").property("text"), fp)
        self.assertEqual(self.item("dialogCodeDigits").property("text"), code[:3] + " " + code[3:])
        self.assertIn(devmode.DEVELOPMENT_WARNING, self.item("dialogBody").property("text"))
        for name in ("dialogTitle", "dialogFrom", "dialogBody"):
            self.assertFalse(self.item(name).property("truncated"), name)
        self.assertFalse(la.pin)
        self.tap("left")
        self.tap("a")
        self.assertFalse(devhelper.installed_keys(self.dsys.keys, development=True))
        pin()
        self.assertTrue(self.pump(lambda: la.dev["development_keys"] == 1), self.backend.errors_logged)
        self.assertEqual(json.loads(self.wait(session).readline())["access"], "development")
        self.assertTrue(la.restricted)

        # Simulate the installed agent publishing a project with that grant.
        with open(self.dsys.keys, "rb") as f:
            credential = f.read().split(devhelper.DEV_COMMAND)[1].split(b'"')[0].decode()
        agent = sup.client()
        self.assertTrue(agent.call("development", op="attach", credential=credential)["ok"])
        self.assertTrue(agent.call("development", op="begin", slug="orbit")["ok"])
        tree = stage_game(sup.dirs["dev"], "orbit", {"title": "Orbit", "internet": True})
        stage = tree.rename(tree.with_name(".orbit.stage-01234567"))
        published = agent.call("development", op="publish", slug="orbit", stage=stage.name, pinned=False)
        self.assertTrue(published["ok"], published)
        self.assertTrue(agent.call("development", op="finish")["ok"])
        self.assertTrue(self.pump(lambda: la.known("dev:orbit")))
        self.assertEqual([r[0] for r in la.collections()], ["Library", "Local Dev"])
        self.assertFalse(la.game_rec("dev:orbit")["internet"])
        self.tap("up")
        self.tap("right", 4)
        self.tap("a")
        self.tap("down", [s for s, _ in la.sections()].index("system"))
        self.tap("a")
        self.tap("down", len(la.setting_acts()) - 1)
        self.assertEqual(la.pane_key, ("development",))
        self.tap("a")
        self.tap("down")
        self.assertEqual(la.pane_key, ("parent", "projects"))
        self.shot("development-settings")
        self.tap("a")
        pin()
        self.assertTrue(self.pump(lambda: la.review and la.review["rows"]))
        self.assertIn("Internet off", la.parent_view()["rows"][0]["detail"])
        self.shot("development-projects")
        self.tap("a", 2)
        self.assertTrue(self.pump(lambda: la.game_rec("dev:orbit")["internet"]))
        self.tap("b")
        self.tap("up")
        self.tap("a")
        pin()
        self.assertTrue(self.pump(lambda: la.review and la.review["rows"]))
        self.assertEqual(la.parent_view()["rows"], [dict(name="Test Mac", detail=fp)])
        self.tap("a")
        self.shot("development-revoke")
        self.tap("a")
        self.assertTrue(self.pump(lambda: not la.development and not la.games and not la.review["busy"]),
                        (la.development, la.games, la.parent_view(), self.backend.errors_logged))
        self.assertFalse(la.parent_view()["rows"])
        self.assertEqual(devhelper.installed_keys(self.dsys.keys), {devhelper.parse_key(ED).fingerprint(): "me@mac"})
        self.assertFalse(self.backend.errors_logged)

    def test_set_up_by_setup_sh(self):
        la = self.ready(locked=True)
        self.to_about()
        self.assertEqual(la.settings_view()["groups"][1]["rows"][0]["detail"], "On")
        self.both("settings-about-devmode-on")
        self.open_it()
        v = self.backend.views["devmode"]
        self.assertEqual((v["rows"][0]["detail"], v["buttons"], v["command"]),
                         ("On, set up by setup.sh", ["Done"], "couchmix pair"))
        self.checked("devmode-setup-sh")

    def test_paired_from_the_card(self):
        """couchmix dev with a card couchmix prepare-card wrote: the secret
        proved both ways, and the TV says so in a toast."""
        la = self.ready(locked=True)
        secret = os.urandom(32)
        path = os.path.join(self.dsys.home, ".config", "couchmix", "dev-card-secret")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(secret.hex() + "\n")
        self.assertTrue(self.pump(lambda: self.dsys.svc.devmode.pairer.listening, timeout=10))
        nc = os.urandom(32).hex()
        with socket.create_connection(("127.0.0.1", self.dsys.svc.devmode.pairer.port), timeout=10) as s:
            f = s.makefile("rb")
            s.sendall((json.dumps({"card": 1, "card_id": hashlib.sha256(secret).hexdigest()[:16], "nonce": nc,
                                   "name": "Test Mac"}) + "\n").encode())
            r = json.loads(f.readline())
            self.assertTrue(r.get("ok"), r)
            msg = f"couchmix-card-v1\n{nc}\n{r['nonce']}\n{r['id']}\n{r['host_key']}\n{r['user']}".encode()
            self.assertEqual(r["mac"], hmac.new(secret, msg, hashlib.sha256).hexdigest())
            ack = hmac.new(secret, f"couchmix-card-ack-v1\n{r['nonce']}".encode(), hashlib.sha256).hexdigest()
            s.sendall((json.dumps({"card_ack": ack}) + "\n").encode())
            self.assertEqual(json.loads(f.readline()), {"ok": True})
        self.assertFalse(os.path.exists(path), "spent")
        self.assertTrue(self.pump(lambda: "Test Mac is paired, from the card." in la.toasts_said))
        self.assertEqual(self.backend.views["dialog"], {}, "nothing to answer")

    def test_a_console_without_it(self):
        self.ready(installed=False)
        self.to_about()
        self.open_it()
        self.assertEqual(self.backend.views["devmode"]["line"], devmode.NOT_INSTALLED)
        self.checked("devmode-unavailable")


if __name__ == "__main__":
    unittest.main()
