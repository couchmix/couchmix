"""The kit talks to the installed program and a real supervisor over pipes.

The SSH server only selects the credential and supplies stdin and stdout.
Use a disposable home and the normal kit client. The simulated game runner
supports lifecycle checks. A real Bubblewrap run also checks network isolation.
"""
import base64
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

from game_fixture import CONSOLE, Supervisor, fake_runner, fake_starts, set_fake_mode, stage_game
from library.registry import directory_record
from library.store import Store
from runner import jail
from supervisor import dev_credentials

sys.path.insert(0, str(Path(CONSOLE).parent / "dev/tests"))
from idle_timer import IdleTimer  # noqa: E402
sys.path.pop(0)  # some tests there are named like ours


def load_kit():
    path = Path(CONSOLE).parent / "dev/couchmix-dev"
    loader = importlib.machinery.SourceFileLoader("couchmix_dev", str(path))
    kit = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(kit)
    return kit


KIT = load_kit()
FIRST, SECOND = "1" * 64, "2" * 64
GIT = "github:studio/arcade/racer"
GAME = "dev:racer"


class DevelopmentFixture(unittest.TestCase):
    real_jail = False

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="development-")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.data = self.home / "couchmix"
        self.keys = self.home / ".ssh" / "authorized_keys"
        self.keys.parent.mkdir()
        self.grant(FIRST, SECOND)
        store = Store(self.data)
        source = stage_game(self.home / "github", "racer", {"title": "Unapproved title"})
        dest = store.github / "studio/arcade/racer/release-a"
        dest.parent.mkdir(parents=True)
        source.rename(dest)
        with store.db:
            store._upsert(directory_record(GIT, dest, tag="v1", asset_id="asset"))
        store.close()
        self.sup = Supervisor(str(self.data), runner="bwrap" if self.real_jail else fake_runner(self.data),
                              env={"WAYLAND_DISPLAY": ""},
                              extra=("--hardware-profile", '{"graphics":{}}'))
        self.addCleanup(self.sup.cleanup)
        self.c = self.sup.start()
        self.jo = self.c.call("add_profile", name="Jo")["id"]
        self.c.call("parental_setup", pin="0234")
        self.project = KIT.Project(stage_game(self.home / "projects", "racer",
                                              {"title": "Shared racer", "internet": True}))
        self.marker = self.project.root / "build.txt"
        self.marker.write_text("first build")

    def grant(self, *credentials):
        lines = []
        for key in credentials:
            public = base64.b64encode(dev_credentials.ED25519 + bytes.fromhex(key))
            lines.append(dev_credentials.COMMAND + key.encode() + b'" ssh-ed25519 ' + public + b' test\n')
        # Match the helper's atomic replace. Truncating a live key file
        # would momentarily revoke every laptop, including the second one.
        updated = self.keys.with_suffix(".new")
        updated.write_bytes(b"".join(lines))
        updated.replace(self.keys)

    def command(self, credential):
        return ["env", f"HOME={self.home}", f"COUCHMIX_SOCKET={self.sup.sock}",
                sys.executable, "-I", str(Path(CONSOLE) / "supervisor/dev_agent.py"), credential]

    def laptop(self, credential=FIRST):
        target = types.SimpleNamespace(access="development", development_command=lambda: self.command(credential))
        agent = KIT.Agent(target)
        self.addCleanup(agent.close)
        self.project.arch = agent.hello["arch"]
        self.assertEqual(agent.hello["access"], "development")
        return agent

    def library(self):
        return {g["id"]: g for g in self.c.call("library")["games"]}

    def wait_idle(self, since):
        self.assertIsNotNone(self.c.wait_event("state", since, state="idle"), self.sup.output())

    def quit(self):
        mark = self.c.mark()
        self.assertTrue(self.c.call("quit")["ok"])
        self.wait_idle(mark)

    def play(self, agent, online=False):
        KIT.play(agent, self.project)
        run = fake_starts(self.data)[-1]
        self.assertEqual("--block-fd" in run["flags"], online)
        return run


class RealSandbox(DevelopmentFixture):
    real_jail = True

    def test_offline_even_while_unlocked_and_saves_follow_the_player(self):
        if (not shutil.which("bwrap") or jail.seccomp is None or
                subprocess.run(["bwrap", "--unshare-user", "--unshare-pid", "--unshare-net", "--ro-bind", "/", "/",
                                "--proc", "/proc", "--dev", "/dev", "true"], capture_output=True).returncode):
            self.skipTest("requires bwrap with user namespaces and seccomp")
        # A windowless game can report its own network without needing SDL,
        # a compositor or a GPU. The manifest requests internet.
        (self.project.root / "bin/game").write_text(
            "#!/bin/sh\nset -e\nreadlink /proc/self/ns/net > /save/net\ncat /proc/net/dev >> /save/net\n")
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=True)
        for profile in ("default", self.jo):
            if profile == self.jo:
                self.assertTrue(self.c.call("set_profile", id=profile)["ok"])
                agent.p.wait(timeout=4)
                self.assertTrue(self.c.call("parental_unlock", pin="0234")["ok"])
                agent = self.laptop()
            mark = self.c.mark()
            self.assertTrue(agent.sup("launch", id=GAME)["ok"])
            self.wait_idle(mark)
            path = Path(self.sup.save_path(GAME, profile)) / "net"
            self.assertTrue(path.exists(), self.sup.output())
            net, *lines = path.read_text().splitlines()
            self.assertNotEqual(net, os.readlink("/proc/self/ns/net"))
            interfaces = {line.split(":")[0].strip() for line in lines if ":" in line}
            self.assertIn("lo", interfaces)
            # Some kernels also create these inactive fallback tunnels.
            self.assertLessEqual(interfaces, {"lo", "tunl0", "gre0", "gretap0", "erspan0", "ip_vti0",
                                               "ip6_vti0", "sit0", "ip6tnl0", "ip6gre0"})


class Development(DevelopmentFixture):
    def multi_profile(self):
        manifest = self.project.root / "couchmix.json"
        data = json.loads(manifest.read_text())
        data["games"]["racer"].update(players=2, multi_profile=True)
        manifest.write_text(json.dumps(data))

    def test_profile_playtest_resolves_names_on_console(self):
        agent = self.laptop()
        self.multi_profile()
        KIT.sync_game(agent, self.project, pinned=False)
        KIT.play(agent, self.project, players=KIT.player_spec("1:jo,2:guest"))
        self.assertEqual(fake_starts(self.data)[-1]["binds"]["/save"], self.sup.save_path(GAME, self.jo))
        self.assertNotIn("profiles", agent.sup("status"))
        with self.assertRaisesRegex(KIT.Fail, "full console access"):
            KIT.play(agent, self.project, reset_shared=True)
        self.quit()

    def test_a_console_set_to_guest_says_the_save_goes(self):
        self.multi_profile()
        for pid, players, said in ((None, None, True), (None, "1:jo", False), (self.jo, None, False)):
            with self.subTest(profile=pid, players=players):
                self.assertTrue(self.c.call("set_profile", id=pid)["ok"])
                agent = self.laptop()  # a new profile ends every session
                KIT.sync_game(agent, self.project, pinned=False)
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    KIT.play(agent, self.project, players=players and KIT.player_spec(players))
                self.assertEqual("The console is set to Guest" in out.getvalue(), said, out.getvalue())
                self.quit()

    def test_expiring_session_allows_game_to_save_during_quit(self):
        set_fake_mode(self.data, "save_on_quit")
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=False)
        self.play(agent)
        mark = self.c.mark()
        self.c.call("parental_lock", reason="screen_off")
        self.assertIn(GAME, self.library())
        ack = self.c.call("parental_lock", reason="sleep", sleep_request=9)
        self.assertEqual(ack["sleep_request"], 9)
        self.assertTrue(ack["wait_for_idle"])
        self.assertFalse(self.c.call("home")["ok"])
        self.wait_idle(mark)
        self.assertFalse(self.c.events("state", mark, state="paused"))
        self.assertEqual(self.c.events("terminated", mark)[0]["reason"], "quit")
        self.assertEqual(Path(self.sup.save_path(GAME), "save.bin").read_bytes(), b"quitsave")
        ended = [event for event in self.sup.events() if event["kind"] == "terminated"]
        self.assertEqual(ended[-1]["consecutive_failures"], 0)

    def legacy_install(self):
        self.assertTrue(self.c.call("parental_disable", pin="0234")["ok"])
        stage_game(self.data / "dev", "racer", {"internet": True})
        self.assertTrue(self.c.call("dev_register", slug="racer")["ok"])
        self.assertTrue(self.c.call("game", id=GAME)["game"]["internet"])

    def test_legacy_project_stays_offline_during_temporary_access(self):
        self.legacy_install()
        self.assertEqual(self.c.call("parental_projects")["games"], [])
        self.assertFalse(self.c.call("parental_project_internet", id=GAME, internet=False)["ok"])
        self.assertTrue(self.c.call("game", id=GAME)["game"]["internet"])
        self.assertTrue(self.c.call("parental_setup", pin="0234")["ok"])
        self.assertTrue(self.c.call("parental_unlock", pin="0234")["ok"])
        self.assertFalse(self.c.call("parental_projects")["games"][0]["child_internet"])
        game = self.c.call("game", id=GAME)["game"]
        self.assertFalse(game["internet"])
        self.assertTrue(game["shared_dev"])
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", id=GAME)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.assertNotIn("--block-fd", fake_starts(self.data)[-1]["flags"])
        self.quit()

    def test_launch_without_sync_remembers_project_and_canonical_watch_id(self):
        self.legacy_install()
        agent = self.laptop()
        mark = self.c.mark()
        self.assertTrue(agent.sup("launch", id="dev:Racer")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.quit()
        self.c.call("parental_lock", reason="sleep")
        agent.p.wait(timeout=4)
        self.assertFalse(self.c.call("game", id=GAME)["game"]["internet"])
        self.assertEqual(self.c.call("parental_projects")["games"][0]["id"], GAME)
        result = self.c.call("set_internet", id=GAME, enabled=True)
        self.assertTrue(result["internet"])
        self.assertEqual(result["id"], GAME)
        self.assertTrue(self.c.call("parental_projects")["games"][0]["child_internet"])
        agent = self.laptop()
        mark = self.c.mark()
        self.assertTrue(agent.sup("launch", id="dev:RACER")["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        self.quit()
        self.assertGreater(KIT.sync_game(agent, self.project, pinned=False), 0)

    def test_an_unattended_playtest_holds_off_the_idle_timer(self):
        timer = IdleTimer(Path(self.sup.sock).parent)
        self.addCleanup(timer.close)
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=False)
        self.play(agent)
        timer.wait("hold playtest")
        self.assertTrue(self.c.call("home")["ok"])
        timer.wait("hold playtest", "release playtest")
        self.assertTrue(self.c.call("resume")["ok"])
        timer.wait("hold playtest", "release playtest", "hold playtest")
        self.quit()  # this session is told the game ended, never that the console is idle
        timer.wait("hold playtest", "release playtest", "hold playtest", "release playtest")
        self.assertTrue(self.c.call("launch", id=GAME)["ok"])  # from the TV, with the laptop still there
        timer.wait("hold playtest", "release playtest", "hold playtest", "release playtest", "hold playtest")
        agent.close()
        timer.wait("hold playtest", "release playtest", "hold playtest", "release playtest", "hold playtest",
                   "release playtest")

    def test_push_run_watch_and_parent_network_override(self):
        agent = self.laptop()
        self.assertEqual(self.library(), {})
        self.assertGreater(KIT.sync_game(agent, self.project, pinned=True), 0)
        self.assertEqual(list(self.library()), [GAME])
        self.assertTrue(self.library()[GAME]["shared_dev"])
        self.assertFalse(self.c.call("game", id=GAME)["game"]["internet"])
        self.assertFalse(self.c.call("launch", id=GIT)["ok"])
        self.assertFalse(self.c.call("parental_project_internet", id=GAME, internet=True)["ok"])
        first = self.play(agent)
        self.assertIn("default", first["binds"]["/save"])
        for i in range(2):
            self.marker.write_text(f"edit {i}")
            self.assertEqual(KIT.sync_game(agent, self.project, pinned=False), 1)
            self.play(agent)
        self.c.call("parental_unlock", pin="0234")
        self.assertFalse(self.library()[GAME]["internet"])
        with self.assertRaisesRegex(KIT.Fail, "only Local Dev"):
            agent.sup("launch", id=GIT)
        self.assertEqual(self.c.call("parental_projects")["games"][0]["id"], GAME)
        self.c.call("home")
        self.assertTrue(self.c.call("parental_project_internet", id=GAME, internet=True)["ok"])
        self.assertFalse(self.c.call("resume")["ok"])
        self.marker.write_text("new version")
        KIT.sync_game(agent, self.project, pinned=False)
        self.play(agent, online=True)
        self.c.call("parental_lock")
        self.assertTrue(self.library()[GAME]["child_internet"])
        self.assertNotIn(GIT, self.library())
        self.assertTrue(self.c.call("home")["ok"])
        self.assertTrue(self.c.call("resume")["ok"])
        self.quit()

    def test_pairing_still_needs_one_matching_grant_while_unlocked(self):
        system = self.sup.client()
        target = "development:SHA256:example:3"
        args = dict(action="devmode_pair", target=target)
        self.assertTrue(self.c.call("parental_unlock", pin="0234")["ok"])
        self.assertFalse(system.call("parental_authorize_system", **args)["ok"])
        token = self.c.call("parental_verify", pin="0234", **args)["token"]
        self.assertFalse(system.call("parental_authorize_system", token=token,
                                     action="devmode_pair", target=target[:-1] + "4")["ok"])
        self.assertTrue(system.call("parental_authorize_system", token=token, **args)["ok"])
        self.assertFalse(system.call("parental_authorize_system", token=token, **args)["ok"])
        args["target"] = "SHA256:full"
        self.assertFalse(system.call("parental_authorize_system", **args)["ok"])
        token = self.c.call("parental_verify", pin="0234", **args)["token"]
        self.assertTrue(system.call("parental_authorize_system", token=token, **args)["ok"])
        self.assertFalse(system.call("parental_authorize_system", token=token, **args)["ok"])

    def test_development_grant_remains_limited_when_controls_are_off(self):
        self.assertTrue(self.c.call("parental_disable", pin="0234")["ok"])
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=False)
        self.play(agent)
        with self.assertRaisesRegex(KIT.Fail, "only Local Dev"):
            agent.sup("launch", id=GIT)
        self.quit()
        self.assertTrue(self.c.call("parental_project_internet", id=GAME, internet=True)["ok"])
        self.c.call("parental_lock", reason="sleep")
        agent.p.wait(timeout=4)
        self.assertFalse(self.c.call("status")["parental"]["development"])
        self.play(self.laptop(), online=True)
        self.quit()

    def test_expiry_disables_old_watch_and_preserves_shared_projects(self):
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=False)
        self.play(agent)
        self.quit()
        self.assertTrue(self.c.call("set_profile", id=self.jo)["ok"])
        agent.p.wait(timeout=4)
        self.assertEqual(self.library(), {})
        self.assertFalse(self.c.call("launch", id=GAME)["ok"])
        with self.assertRaises(KIT.Fail):
            agent.reader.join(timeout=2)
            agent.ensure()
        other = self.laptop()
        self.assertEqual(self.library(), {})
        self.assertIn(self.jo, self.play(other)["binds"]["/save"])
        mark = self.c.mark()
        self.c.call("parental_lock", reason="sleep")
        self.wait_idle(mark)
        other.p.wait(timeout=4)
        self.assertFalse(self.c.call("resume")["ok"])
        self.assertEqual(self.library(), {})
        new = self.laptop(SECOND)
        self.play(new)
        self.quit()
        self.sup.kill()
        self.c = self.sup.start()
        new.p.wait(timeout=4)
        self.assertEqual(self.library(), {})
        self.play(self.laptop(SECOND))
        self.quit()

    def test_revoke_during_controller_preparation_prevents_spawn(self):
        author = self.laptop()
        KIT.sync_game(author, self.project, pinned=True)
        self.assertTrue(self.c.call("status", makes_pads=True)["ok"])
        self.assertTrue(self.c.call("set_pads", pads={"0": "pad-a"})["ok"])
        mark = self.c.mark()
        self.assertTrue(author.sup("launch", id=GAME)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="launching"))
        # Removal on disk can precede the notification from couchmix-system.
        self.grant(SECOND)
        self.c.call("pads_ready", pads=[])
        self.wait_idle(mark)
        author.p.wait(timeout=4)
        self.assertEqual(fake_starts(self.data), [])
        self.assertEqual(self.library(), {})

    def test_invalid_inventory_cannot_publish_a_partial_version(self):
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=True)
        dest = self.data / "dev/racer"
        files = {}
        for name in ("couchmix.json", "bin/game", "../bad"):
            path = dest / name
            files[name] = ((hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mode & 0o777)
                           if name != "../bad" else ("a" * 64, 0o644))
        with self.assertRaisesRegex(KIT.Fail, "Invalid relative filename"):
            agent.op("begin", slug="racer", files=files)
        with self.assertRaisesRegex(KIT.Fail, "Incomplete deployment"):
            agent.op("publish", title="Broken", pinned=True)
        self.assertTrue((dest / "build.txt").exists())
        self.assertEqual(KIT.sync_game(agent, self.project, pinned=False), 0)

    def test_revoke_mid_transfer_and_while_playing(self):
        author, sibling = self.laptop(), self.laptop(SECOND)
        KIT.sync_game(author, self.project, pinned=False)
        self.play(author)
        self.assertFalse(sibling.sup("quit")["ok"])
        self.assertFalse(sibling.sup("home")["ok"])
        data = b"pending"
        spec = {"build.txt": (hashlib.sha256(data).hexdigest(), 0o644)}
        author.op("begin", slug="racer", files=spec)
        author.p.stdin.write(b'{"op":"put","id":888,"path":"build.txt","size":7}\npen')
        author.p.stdin.flush()
        mark = self.c.mark()
        self.grant(SECOND)
        self.c.call("development_revoked")
        self.wait_idle(mark)
        author.p.wait(timeout=4)
        self.assertEqual((self.data / "dev/racer/build.txt").read_text(), "first build")
        self.assertFalse(self.c.call("resume")["ok"])
        self.assertEqual(self.library(), {})
        with self.assertRaises(KIT.Fail):
            self.laptop()
        self.play(sibling)
        self.quit()

    def test_private_diagnostics_and_no_raw_supervisor_commands(self):
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=False)
        self.play(agent)
        observer = self.laptop(SECOND)
        status = observer.sup("status")
        self.assertEqual(status["game"], GAME)
        self.assertNotIn("pid", status)
        self.assertNotIn("profile", status)
        stats = observer.op("stats")
        self.assertIsNotNone(stats["memory"])
        self.assertNotIn("screen", stats)
        run_dir = self.data / "results/runs"
        path = next(run_dir.glob("*-dev-racer.log"))
        with path.open("a") as f:
            print("hello from dev", file=f)
        self.assertIn("hello from dev", observer.op("logs", lines=10)["lines"])
        self.quit()
        self.c.call("parental_unlock", pin="0234")
        mark = self.c.mark()
        self.assertTrue(self.c.call("launch", id=GIT)["ok"])
        self.assertIsNotNone(self.c.wait_event("state", mark, state="running"))
        next(run_dir.glob("*-github-*.log")).write_text("private output")
        self.assertEqual(observer.sup("status")["state"], "idle")
        self.assertIsNone(observer.op("stats")["memory"])
        self.assertFalse(observer.op("logs", lines=20)["lines"])
        self.assertFalse(observer.sup("quit")["ok"])
        self.assertNotIn(GIT, json.dumps(observer.sup_msgs))
        self.assertNotIn("Unapproved title", json.dumps(observer.sup_msgs))
        self.quit()
        # Bypass the kit's own checks, as a different client might.
        calls = [{"op": "sup", "msg": {"cmd": cmd}} for cmd in
                 ("parental_disable", "parental_unlock", "set_internet", "clear_save", "library", "update_apply")]
        calls.extend([{"op": "put_runtime"}, {"op": "shell"}, {"op": "begin", "slug": "../etc", "files": {}}])
        payload = b"".join((json.dumps(dict(call, id=i)) + "\n").encode() for i, call in enumerate(calls))
        proc = subprocess.run(self.command(SECOND), input=payload, capture_output=True, timeout=5)
        replies = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual(len(replies), len(calls), proc.stderr)
        self.assertFalse(any(reply["ok"] for reply in replies))
        request = {"op": "sup", "msg": {"cmd": "launch", "id": GIT}, "id": 19}
        proc = subprocess.run(self.command(SECOND), input=json.dumps(request) + "\n", text=True,
                              capture_output=True, timeout=5)
        reply = json.loads(proc.stdout.splitlines()[0])["sup"]
        self.assertEqual(reply["reply_to"], "launch")
        self.assertFalse(reply["ok"])
        self.assertTrue(self.c.call("status")["parental"]["enabled"])

    def test_restricted_dev_hardware_overrides_and_playtest_summary(self):
        agent = self.laptop()
        KIT.sync_game(agent, self.project, pinned=False)
        status = agent.sup("status")
        self.assertTrue(status.get("dev_hardware_overrides"))
        # Invalid override surfaces the descriptive detail (not bare "bad_request") over restricted SSH.
        bad_reply = agent.sup("launch", id=GAME, dev_hardware={"gpu_tier": 99})
        self.assertFalse(bad_reply["ok"])
        self.assertIn("gpu_tier", bad_reply["error"])
        mark = KIT.play(agent, self.project, hardware_overrides={"gpu_tier": 1, "cpu_tier": 2, "memory_max": 512 << 20})
        run = fake_starts(self.data)[-1]
        self.assertEqual(run["env"]["COUCHMIX_GPU_TIER"], "1")
        self.assertEqual(run["env"]["COUCHMIX_CPU_TIER"], "2")
        self.assertEqual(run["env"]["COUCHMIX_MEMORY_MAX"], str(512 << 20))
        self.quit()
        term = agent.wait(lambda e: e.get("event") == "terminated" and e.get("game") == GAME, mark, 5.0)
        self.assertIsNotNone(term)
        self.assertIsInstance(term.get("playtest_summary"), dict)
        self.assertEqual(term["playtest_summary"]["overrides"],
                         {"gpu_tier": 1, "cpu_tier": 2, "memory_max": 512 << 20})
