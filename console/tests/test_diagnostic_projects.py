"""Native diagnostic projects and the game's sandbox command line."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from runner import jail, manifest  # noqa: E402


DIAGNOSTICS = Path(__file__).resolve().parents[1] / "carts"
GAMES = ("probe", "hello-gl", "hello-sdl3", "time-trial")


def man(**over):
    return manifest.Manifest({"exec": ["bin/game"], **over})


class DiagnosticProjects(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc") and shutil.which("pkg-config") and
                         subprocess.run(["pkg-config", "--exists", "sdl3", "sdl3-image", "sdl3-ttf"]).returncode == 0,
                         "needs SDL3, SDL3_image and SDL3_ttf development packages")
    def test_time_trial_mid_lap_join_and_solo_return(self):
        with tempfile.TemporaryDirectory() as root:
            out = Path(root)
            flags = subprocess.check_output(["pkg-config", "--cflags", "--libs", "sdl3", "sdl3-image", "sdl3-ttf"],
                                            text=True).split()
            source = Path(__file__).with_name("time_trial_pads.c")
            subprocess.run(["cc", "-Wall", "-Wextra", source, "-o", out / "test", *flags], check=True)
            env = dict(os.environ, SDL_VIDEODRIVER="dummy", SDL_RENDER_DRIVER="software",
                       COUCHMIX_SESSION_FILE="session.json", COUCHMIX_SHARED_SAVE_DIR=".")
            for pid in ("a", "b"):
                (out / pid).mkdir()
            a = dict(id="a", slot=0, name="Chris", save_dir="a")
            b = dict(id="b", slot=1, name='Lo"ïc', save_dir="b")
            guest = dict(id=None, slot=2, name="Guest", save_dir=None)

            def snapshot(filename, generation, players):
                players = [dict(p, device=f"/dev/input/event{p['slot']}") for p in players]
                data = dict(version=1, generation=generation, players=players, primary_profile=players[0]["id"])
                (out / filename).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

            def saved(name):
                return json.loads((out / name).read_bytes())

            snapshot("session.json", 1, [a, guest])
            snapshot("joined.json", 2, [a, b, guest])
            (out / "records.json").write_text('[{"id":"a","ms":null},{"id":"invalid","ms":"0"}]')
            (out / "b/prefs.json").write_text('{"paint":null}')
            subprocess.run(["./test"], cwd=out, env=dict(env, TEST_TEAM="1"), check=True, timeout=15)
            self.assertEqual(saved("a/prefs.json"), {"paint": 1})
            self.assertEqual(saved("b/prefs.json"), {"paint": 2})
            self.assertFalse((out / "prefs.json").exists())
            snapshot("session.json", 1, [dict(b, slot=0)])
            subprocess.run(["./test"], cwd=out, env=env, check=True, timeout=15)
            self.assertEqual(saved("b/prefs.json"), {"paint": 3})
            self.assertEqual({p["id"]: p["name"] for p in saved("records.json")}, {"a": "Chris", "b": 'Lo"ïc'})

    @unittest.skipUnless(shutil.which("make"), "needs make")
    def test_metadata_and_build_command(self):
        for name in GAMES:
            with self.subTest(project=name):
                project = DIAGNOSTICS / name
                games = manifest.games((project / "couchmix.json").read_bytes())
                self.assertEqual(list(games), [name])
                m = manifest.Manifest(games[name])
                self.assertEqual(m.program, "bin/game")
                self.assertTrue((project / "main.c").is_file())
                plan = subprocess.check_output(["make", "-nB", name], cwd=DIAGNOSTICS, text=True)
                self.assertIn(f"out/{name}/{m.program}", plan)
                self.assertIn(f"out/{name}/couchmix.json", plan)

    @unittest.skipUnless(shutil.which("make") and shutil.which("pkg-config") and
                         subprocess.run(["pkg-config", "--exists", "sdl2", "sdl3", "sdl3-image", "sdl3-ttf", "glesv2"]).returncode == 0,
                         "needs the sim's SDL2, SDL3 and GLES development packages")
    def test_build_and_open_each_folder(self):
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(["make", "-C", str(DIAGNOSTICS), "-j3", f"OUT={out}"], check=True)
            for name in GAMES:
                with self.subTest(project=name):
                    root = Path(out, name)
                    self.assertEqual((root / "couchmix.json").read_bytes(),
                                     (DIAGNOSTICS / name / "couchmix.json").read_bytes())
                    self.assertTrue(os.access(root / "bin/game", os.X_OK))
                    game = manifest.load_tree(root)
                    self.assertEqual((game.slug, game.program), (name, "bin/game"))


class Jail(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "root")
        os.makedirs(self.root)
        self.save = os.path.join(self.tmp.name, "save")
        os.makedirs(self.save)

    def jail(self, m, **kw):
        return jail.Jail(self.root, self.save, m, dri=[], shim="/opt/shim.so", environ={}, **kw)

    def test_the_command_runs_the_directory_game(self):
        j = self.jail(man(exec=["bin/game", "--level", "1"]))
        a = j.argv(10, 11, 12, 13)
        self.assertEqual(a[a.index("--") + 1:], ["/app/bin/game", "--level", "1"])
        self.assertIn(f"--ro-bind {self.root} /app", " ".join(a))
        self.assertIn("--unshare-net", a)

    def test_environment(self):
        env = self.jail(man(env={"GAME_DATA": "/app/assets"})).env()
        self.assertEqual(env["LD_LIBRARY_PATH"], "/app/lib")
        self.assertEqual(env["GAME_DATA"], "/app/assets")
        self.assertEqual(env["HOME"], "/save")
        self.assertNotIn("LD_PRELOAD", env)

    def test_build_passes_its_fds(self):
        j = self.jail(man())
        try:
            argv, fds = j.build()
        except RuntimeError:  # no seccomp in this interpreter
            self.skipTest("needs python3-seccomp")
        try:
            fd_options = {"--seccomp", "--file", "--info-fd", "--ro-bind-data", "--block-fd", "--sync-fd"}
            self.assertEqual(set(fds), {int(argv[i + 1]) for i, arg in enumerate(argv) if arg in fd_options})
            for fd in fds:
                os.fstat(fd)
        finally:
            j.release()


if __name__ == "__main__":
    unittest.main()
