"""couchmix pack: verified, reproducible native and web release archives."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from test_tool import REPO, TOOL, load_tool

cmdev = load_tool()
from kit import pack  # noqa: E402  (dev/ is on sys.path once the tool is loaded)

sys.path.insert(0, os.path.join(REPO, "console"))
from library import archives  # noqa: E402
from runner import architecture, manifest, oars  # noqa: E402

EM_X86_64 = 62


def elf(machine=manifest.EM_AARCH64, align=0x10000, interp=True):
    """A minimal ELF64 executable: one PT_LOAD over the file and a PT_INTERP."""
    loader = architecture.PROFILES["amd64" if machine == EM_X86_64 else "arm64"].interp.encode() + b"\0"
    phnum = 2 if interp else 1
    data = 64 + phnum * 56
    size = data + len(loader)
    head = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8)
    head += struct.pack("<HHIQQQIHHHHHH", 3, machine, 1, 0, 64, 0, 0, 64, 56, phnum, 64, 0, 0)
    ph = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, size, size, align)
    if interp:
        ph += struct.pack("<IIQQQQQQ", 3, 4, data, data, data, len(loader), len(loader), 1)
    return head + ph + (loader if interp else b"")


def run(*args, cwd):
    """(exit status, stdout, stderr) of the CLI run in-process."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            rc = cmdev.main(["-C", str(cwd), *args])
        except SystemExit as e:
            rc = e.code
    return rc or 0, out.getvalue(), err.getvalue()


def members(path):
    with tarfile.open(path) as tar:
        return {m.name: m for m in tar.getmembers()}


def write(path, data=b"", mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    path.chmod(mode)
    return path


class Pack(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)
        self.root = Path(self.temp.name) / "moon-race"
        self.root.mkdir()
        write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": {"exec": ["bin/game"]}}}))
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(self.temp.name) / "config")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("SOURCE_DATE_EPOCH", None)

    def game(self, root=None):
        root = root or self.root
        write(root / "bin/game", elf(), 0o755)
        write(root / "couchmix.json", json.dumps({"games": {"moon-race": {"title": "Moon Race", "exec": ["bin/game"]}}}))
        write(root / "cover.png", b"\x89PNG\r\n\x1a\ncover")
        return root

    def pack_json(self, *args, cwd=None):
        rc, out, err = run("pack", "--no-build", "--json", *args, cwd=cwd or self.root)
        report = json.loads(out)  # stdout is the JSON alone
        return rc, report, err

    def test_native_and_web_ratings_survive_sync_and_pack(self):
        self.game()
        write(self.root / "index.html", "<p>Test</p>")
        rating = {"oars-1.1": {"violence-cartoon": "unknown", "money-advertising": "moderate"}}
        for target, launch in (("arm64", {"exec": ["bin/game"]}), ("web", {"entry": "index.html"})):
            if target == "web":
                (self.root / "bin/game").unlink()
            document = {"games": {"moon-race": {**launch, "content_rating": rating}}}
            write(self.root / "couchmix.json", json.dumps(document))
            rc, output, error = run("check", "--json", cwd=self.root)
            self.assertEqual(rc, 0, (output, error))
            project = cmdev.Project(self.root)
            self.assertEqual(json.loads(project.game_files()["couchmix.json"]), document)
            rc, report, err = self.pack_json("--arch", target)
            self.assertEqual(rc, 0, (report, err))
            tree = Path(self.temp.name) / target
            tree.mkdir()
            archives.unpack(report["path"], tree, report["asset"])
            self.assertEqual(manifest.load_tree(tree, arch=target).content_rating, rating)

    def test_multi_profile_round_trip_and_web_console_assets(self):
        self.game()
        write(self.root / "index.html", "<canvas>")
        for target, launch in (("arm64", {"exec": ["bin/game"]}), ("web", {"entry": "index.html"})):
            if target == "web":
                (self.root / "bin/game").unlink()
            entry = {**launch, "multi_profile": True, "players": 2}
            write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": entry}}))
            rc, output, err = run("check", "--json", cwd=self.root)
            self.assertEqual(rc, 0, (output, err))
            rc, report, err = self.pack_json("--arch", target)
            self.assertEqual(rc, 0, (report, err))
            tree = Path(self.temp.name) / target
            tree.mkdir()
            archives.unpack(report["path"], tree, report["asset"])
            self.assertTrue(manifest.load_tree(tree, arch=target).multi_profile)

        def rejected(field):
            for args in (("check",), ("pack", "--no-build")):
                rc, output, err = run(*args, "--json", cwd=self.root)
                self.assertEqual(rc, 1, (output, err))
                self.assertIn(field, json.loads(output)["error"])

        for bad in ({"players": 1}, {"multi_profile": 1}):
            write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": {**entry, **bad}}}))
            rejected("games.moon-race.multi_profile")
        write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": entry}}))
        (self.root / "__couchmix").mkdir()
        rejected("__couchmix")
        write(self.root / "__couchmix/avatars/fox.png")
        rejected("__couchmix")

    def test_check_points_to_invalid_content_fields(self):
        for rating, field in (
            (None, ""), ([], ""), ({}, ""), ({"oars-2.0": {}}, ".oars-2.0"),
            ({"oars-1.1": None}, ".oars-1.1"), ({"oars-1.1": {"bogus": "mild"}}, ".oars-1.1.bogus"),
            ({"oars-1.1": {"money-advertising": "high"}}, ".oars-1.1.money-advertising"),
            ({"oars-1.1": {"money-advertising": []}}, ".oars-1.1.money-advertising"),
        ):
            with self.subTest(rating=rating):
                entry = {"entry": "index.html", "content_rating": rating}
                write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": entry}}))
                rc, output, error = run("check", "--json", cwd=self.root)
                self.assertEqual(rc, 1, error)
                self.assertIn("games.moon-race.content_rating" + field, json.loads(output)["error"])

    def test_rate_one_game_and_check_all_attributes(self):
        sibling = {"entry": "index.html", "content_rating": {"oars-2.0": {}}}
        game = {"entry": "index.html", "custom": True,
                "content_rating": {"oars-1.1": {"money-gambling": "unknown"}}}
        doc = {"metadata": [1], "games": {"other": sibling, "Moon-Race": game}}
        path = write(self.root / "couchmix.json", json.dumps(doc))
        write(self.root / "index.html", "<p>Test</p>")
        self.assertEqual(len(oars.LABELS), 23)
        answers = {key: "mild" for key in oars.LABELS}
        answers.update({"social-chat": "intense", "money-advertising": "moderate", "money-gambling": ""})
        with mock.patch("builtins.input", side_effect=["typo", *answers.values(), "yes"]):
            rc, output, err = run("rate", "--game", "moon-race", cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertIn("Advertising — Moderate", output)
        self.assertIn("Gambling — Unknown", output)
        game["content_rating"] = {"oars-1.1": {**answers, "money-gambling": "unknown"}}
        self.assertEqual(json.loads(path.read_bytes()), doc)
        rc, output, err = run("check", "--game", "moon-race", cwd=self.root)
        self.assertEqual(rc, 0, (output, err))

    def test_rate_can_replace_invalid_information_only_after_confirmation(self):
        path = self.root / "couchmix.json"
        doc = json.loads(path.read_bytes())
        game = doc["games"]["moon-race"]
        game["content_rating"] = {"oars-1.1": {"social-chat": "sometimes"}}
        original = json.dumps(doc).encode()
        path.write_bytes(original)
        with mock.patch("builtins.input", side_effect=["q"]):
            rc, output, err = run("rate", cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertIn("social-chat", output)
        self.assertEqual(path.read_bytes(), original)
        answers = ["mild" if key == "social-chat" else "" for key in oars.LABELS]
        with mock.patch("builtins.input", side_effect=[*answers, "yes"]):
            rc, _, err = run("rate", cwd=self.root)
        self.assertEqual(rc, 0, err)
        game["content_rating"] = {"oars-1.1": {"social-chat": "mild"}}
        self.assertEqual(json.loads(path.read_bytes()), doc)

    def test_rate_requires_confirmation_even_for_all_none(self):
        path = self.root / "couchmix.json"
        original = path.read_bytes()
        blank = [""] * len(oars.LABELS)
        for answers in (["q"], [EOFError()], [KeyboardInterrupt()], [*blank, ""], [*blank, "n"]):
            with mock.patch("builtins.input", side_effect=answers):
                run("rate", cwd=self.root)
            self.assertEqual(path.read_bytes(), original)
        with mock.patch("builtins.input", side_effect=[*blank, "y"]):
            rc, out, err = run("rate", cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertIn("no content categories apply", out)
        self.assertEqual(json.loads(path.read_bytes())["games"]["moon-race"]["content_rating"], {"oars-1.1": {}})

    def test_rate_does_not_overwrite_concurrent_edits(self):
        path = self.root / "couchmix.json"
        edited = path.read_bytes() + b"\n"

        def confirm(prompt):
            if "[y/N]" in prompt:
                path.write_bytes(edited)
                return "y"
            return ""

        with mock.patch("builtins.input", side_effect=confirm):
            rc, _, err = run("rate", cwd=self.root)
        self.assertEqual(rc, 1)
        self.assertIn("couchmix.json changed", err)
        self.assertEqual(path.read_bytes(), edited)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_portable_web_game_round_trip_and_repack(self):
        write(self.root / "couchmix.json", '{"games":{"moon-race":{"entry":"index.html"}}}')
        write(self.root / "index.html", "<script src='main.js'></script>")
        write(self.root / "main.js", "navigator.getGamepads()")
        write(self.root / "engine.wasm", b"\0asm")
        for arch in ("auto", "web"):
            rc, out, err = run("check", "--json", "--arch", arch, cwd=self.root)
            self.assertEqual(rc, 0, err)
            checked = json.loads(out)
            self.assertEqual((checked["runtime"], checked["arch"], checked["path"]), ("web", "web", "index.html"))
            rc, report, err = self.pack_json("--arch", arch, "-o", str(self.root))
            self.assertEqual(rc, 0, (report, err))
            self.assertEqual((report["asset"], report["arch"], report["entry"], report["exec"]),
                             ("moon-race-web.tar.gz", "web", "index.html", []))
            self.assertEqual(sorted(members(report["path"])), ["couchmix.json", "engine.wasm", "index.html", "main.js"])
        tree = Path(self.temp.name) / "installed"
        tree.mkdir()
        archives.unpack(report["path"], tree, report["asset"])
        self.assertEqual(manifest.load_tree(tree).entry, "index.html")
        rc, out, err = run("pack", "--no-build", cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertIn("opens index.html", out)

    def test_web_canonical_asset_name_and_explicit_build_entry(self):
        write(self.root / "build/play.html", "<canvas>")
        write(self.root / "couchmix.json", '{"games":{"moon-race":{"entry":"build/play.html"}}}')
        rc, report, err = self.pack_json()
        self.assertEqual(rc, 0, (report, err))
        self.assertEqual(report["entry"], "build/play.html")
        self.assertEqual(sorted(members(report["path"])), ["build/play.html", "couchmix.json"])
        for args in (("-o", "game-linux-amd64.tar.gz"), ("--arch", "arm64")):
            rc, report, err = self.pack_json(*args)
            self.assertEqual(rc, 1, (report, err))
            self.assertIn("web", report["error"])
        rc, out, err = run("check", "--arch", "amd64", cwd=self.root)
        self.assertEqual(rc, 1, out)
        self.assertIn("--arch web", err)

    def test_prepare_shaders_check_and_pack_include_build_helper(self):
        write(self.root / "bin/game", elf(), 0o755)
        write(self.root / "build/prep", elf(), 0o755)
        write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": {
            "exec": ["bin/game"],
            "prepare_shaders": ["build/prep", "--warmup"],
        }}}))
        rc, out, err = run("check", "--json", cwd=self.root)
        self.assertEqual(rc, 0, (out, err))
        checked = json.loads(out)
        self.assertEqual(checked["prepare_shaders"], ["build/prep", "--warmup"])

        rc, report, err = self.pack_json()
        self.assertEqual(rc, 0, (report, err))
        packed = members(report["path"])
        self.assertIn("build/prep", packed)
        self.assertEqual(packed["build/prep"].mode, 0o755)

        # Missing prepare helper fails check.
        (self.root / "build/prep").unlink()
        rc, out, err = run("check", "--json", cwd=self.root)
        self.assertEqual(rc, 1)
        self.assertIn("missing", json.loads(out)["error"])

    def test_web_rejects_native_files_and_ambiguous_entries(self):
        write(self.root / "bin/game", elf())
        rc, report, _ = self.pack_json("--arch", "web")
        self.assertEqual(rc, 1)
        self.assertIn("entry", report["error"])
        write(self.root / "index.html")
        write(self.root / "couchmix.json", '{"games":{"moon-race":{"exec":["bin/game"],"entry":"index.html"}}}')
        rc, report, _ = self.pack_json()
        self.assertEqual(rc, 1)
        self.assertIn("exec", report["error"])
        write(self.root / "couchmix.json", '{"games":{"moon-race":{"entry":"index.html"}}}')
        rc, report, _ = self.pack_json("--arch", "web")
        self.assertEqual(rc, 1)
        self.assertIn("ELF", report["error"])
        self.assertFalse(list(self.root.glob("build/*.tar.gz")))

    def test_web_dist_entry_cannot_be_a_link(self):
        dist = self.root / "dist"
        write(dist / "pages/index.html")
        (dist / "alias").symlink_to("pages", target_is_directory=True)
        write(self.root / "couchmix.json", '{"games":{"moon-race":{"entry":"alias/index.html"}}}')
        rc, report, _ = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 1)
        self.assertIn("link", report["error"])

    def test_project_root_release_leaves_out_metadata_and_round_trips_on_the_console(self):
        self.game()
        write(self.root / "README.md", "# Moon Race\n")
        write(self.root / ".gitignore", "/build/\n/secret.txt\n")
        write(self.root / ".github/workflows/release.yml", "name: Release\n")
        write(self.root / ".build-stamp", "x\n")
        write(self.root / "build/desktop/game", elf(), 0o755)
        write(self.root / "secret.txt", "not for players\n")
        write(self.root / "couchmix-dev.json", "{}\n")
        write(self.root / "assets/level.txt", "level 1\n")
        rc, report, err = self.pack_json()
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["asset"], "moon-race-linux-arm64.tar.gz")
        self.assertEqual(report["exec"], ["bin/game"])
        path = Path(report["path"])
        self.assertEqual(path, self.root / "build" / report["asset"])
        found = members(path)
        self.assertEqual(sorted(found), ["README.md", "assets/level.txt", "bin/game", "couchmix.json", "cover.png"])
        self.assertEqual(found["bin/game"].mode, 0o755)
        self.assertEqual(found["README.md"].mode, 0o644)
        self.assertTrue(all(m.uid == 0 and m.gid == 0 and m.uname == "" for m in found.values()))
        self.assertEqual(report["files"], 5)
        self.assertEqual(report["size"], path.stat().st_size)
        # The console's own unpacker and validator accept it.
        tree = Path(self.temp.name) / "installed"
        tree.mkdir()
        archives.unpack(path, tree, report["asset"])
        game = manifest.load_tree(tree, title="moon-race", arch="arm64")
        self.assertEqual((game.name, game.exec, game.cover), ("Moon Race", ["bin/game"], "cover.png"))
        # A second pack never packs the first archive (it's under build/).
        rc, again, err = self.pack_json()
        self.assertEqual((rc, again["sha256"], again["files"]), (0, report["sha256"], 5), err)

    def test_archives_are_identical_from_run_to_run(self):
        self.game()
        first = Path(self.temp.name) / "moon-race-linux-arm64.tar.gz"
        second = Path(self.temp.name) / "two" / "moon-race-linux-arm64.tar.gz"
        second.parent.mkdir()
        rc, a, err = self.pack_json("-o", str(first))
        self.assertEqual(rc, 0, err)
        os.utime(self.root / "bin/game", (1, 1))  # a rebuild's new mtime changes nothing
        rc, b, err = self.pack_json("-o", str(second.parent))
        self.assertEqual(rc, 0, err)
        self.assertEqual(Path(b["path"]), second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(a["sha256"], b["sha256"])
        with open(first, "rb") as f:
            self.assertEqual(f.read(8)[4:8], b"\0\0\0\0")  # gzip mtime 0
        self.assertEqual({m.mtime for m in members(first).values()}, {pack.DEFAULT_EPOCH})

    def test_build_folder_gets_store_metadata_from_the_repository_root(self):
        write(self.root / ".gitignore", "/dist/\n")
        write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": {"title": "Moon Race", "players": 2, "exec": ["bin/game"]}}}))
        write(self.root / "cover.png", b"\x89PNG\r\n\x1a\ncover")
        write(self.root / "src/main.c", "int main(void) { return 0; }\n")
        dist = self.root / "dist"
        write(dist / "bin/game", elf(), 0o755)
        write(dist / "assets/a.txt", "a\n")
        write(dist / "__pycache__/x.pyc", b"\0")
        write(dist / ".DS_Store", b"\0")
        before = sorted(p.relative_to(dist).as_posix() for p in dist.rglob("*"))
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 0, err)
        found = members(report["path"])
        self.assertEqual(sorted(found), ["assets/a.txt", "bin/game", "couchmix.json", "cover.png"])
        self.assertEqual(sorted(p.relative_to(dist).as_posix() for p in dist.rglob("*")), before)
        with tarfile.open(report["path"]) as tar:
            self.assertEqual(json.load(tar.extractfile("couchmix.json"))["games"]["moon-race"]["players"], 2)

    def test_root_metadata_links_out_of_the_project_are_refused(self):
        dist = self.root / "dist"
        write(dist / "bin/game", elf(), 0o755)
        secret = write(Path(self.temp.name) / "secret.png", b"\x89PNG\r\n\x1a\nsecret")
        (self.root / "cover.png").symlink_to(secret)
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 1)
        self.assertIn("cover.png", report["error"])
        (self.root / "cover.png").unlink()
        outside = write(Path(self.temp.name) / "other.json", json.dumps({"title": "Other"}))
        (self.root / "couchmix.json").unlink()
        (self.root / "couchmix.json").symlink_to(outside)
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 1)
        self.assertIn("couchmix.json", report["error"])

    def test_folder_keeps_its_own_cover_but_repo_metadata_wins(self):
        write(self.root / "couchmix.json", json.dumps({"games": {"moon-race": {"title": "Root", "exec": ["bin/game"]}}}))
        write(self.root / "cover.png", b"\x89PNG\r\n\x1a\nroot")
        dist = self.root / "dist"
        write(dist / "bin/game", elf(), 0o755)
        write(dist / "couchmix.json", json.dumps({"title": "Built"}))
        write(dist / "cover.jpg", b"\xff\xd8\xffbuilt")
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 0, err)
        self.assertEqual(sorted(members(report["path"])), ["bin/game", "couchmix.json", "cover.jpg"])
        self.assertEqual(report["title"], "Root")

    def test_amd64_elf_is_named_by_its_machine_and_accepts_4k_pages(self):
        self.game()
        write(self.root / "bin/game", elf(machine=EM_X86_64, align=0x1000), 0o755)
        with mock.patch.dict(os.environ, {"COUCHMIX_ARCH": "arm64"}):
            rc, report, err = self.pack_json()
        self.assertEqual((rc, report.get("asset")), (0, "moon-race-linux-amd64.tar.gz"), err)
        rc, report, _ = self.pack_json("--arch", "arm64")
        self.assertEqual(rc, 1)
        self.assertFalse(report["ok"])

    def test_pure_script_honors_explicit_arch_then_environment(self):
        write(self.root / "bin/game", "#!/bin/sh\nexit 0\n", 0o755)
        with mock.patch.dict(os.environ, {"COUCHMIX_ARCH": "amd64"}):
            for args, arch in (((), "amd64"), (("--arch", "arm64"), "arm64")):
                rc, report, err = self.pack_json(*args)
                self.assertEqual((rc, report.get("arch")), (0, arch), err)
                self.assertEqual(report["asset"], f"moon-race-linux-{arch}.tar.gz")

    def test_wrong_machine_and_4k_pages_are_refused(self):
        for data, words in ((elf(machine=EM_X86_64), "another machine"), (elf(align=0x1000), "16 KiB pages")):
            with self.subTest(words=words):
                write(self.root / "bin/game", data, 0o755)
                rc, report, err = self.pack_json("--arch", "arm64")
                self.assertEqual(rc, 1)
                self.assertFalse(report["ok"])
                self.assertIn(words, report["error"])
                self.assertFalse(list(self.root.glob("build/*.tar.gz")))
                rc, out, err = run("pack", "--arch", "arm64", "--no-build", cwd=self.root)
                self.assertEqual(rc, 1)
                self.assertIn(words, err)

    def test_links_inside_become_files_and_links_out_are_refused(self):
        dist = self.root / "dist"
        write(dist / "bin/game", elf(), 0o755)
        write(dist / "data/real.txt", "real\n")
        (dist / "data/alias.txt").symlink_to("real.txt")
        (dist / "more").symlink_to("data", target_is_directory=True)
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 0, err)
        found = members(report["path"])
        for name in ("data/alias.txt", "more/real.txt", "more/alias.txt"):
            self.assertTrue(found[name].isreg(), name)
        with tarfile.open(report["path"]) as tar:
            self.assertEqual(tar.extractfile("data/alias.txt").read(), b"real\n")
        outside = write(Path(self.temp.name) / "outside.txt", "x\n")
        (dist / "escape.txt").symlink_to(outside)
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 1)
        self.assertIn("escape.txt", report["error"])
        (dist / "escape.txt").unlink()
        (dist / "broken").symlink_to("missing")
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 1)
        self.assertIn("broken", report["error"])

    def test_programs_without_execute_bits_are_still_executable(self):
        # A Windows checkout or a ZIP loses the bits; the console needs them.
        dist = self.root / "dist"
        write(dist / "bin/game", elf(), 0o644)
        write(dist / "tools/run.sh", "#!/bin/sh\nexit 0\n", 0o644)
        write(dist / "data.bin", b"\0\1", 0o644)
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 0, err)
        self.assertEqual(report["exec"], ["bin/game"])
        found = members(report["path"])
        self.assertEqual((found["bin/game"].mode, found["tools/run.sh"].mode, found["data.bin"].mode),
                         (0o755, 0o755, 0o644))

    def test_missing_exec_and_missing_manifest_are_refused(self):
        write(self.root / "bin/game", elf(), 0o755)
        write(self.root / "bin/editor", elf(), 0o755)
        path = self.root / "couchmix.json"
        write(path, json.dumps({"games": {"moon-race": {"title": "Moon Race"}}}))
        rc, report, _ = self.pack_json()
        self.assertEqual(rc, 1)
        self.assertIn("exec", report["error"])
        path.unlink()
        rc, report, _ = self.pack_json()
        self.assertEqual(rc, 1)
        self.assertIn("couchmix init", report["error"])
        self.game()
        rc, report, err = self.pack_json()
        self.assertEqual((rc, report["exec"]), (0, ["bin/game"]), err)

    def test_nested_manifest_cannot_replace_missing_git_root_manifest(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        (self.root / "couchmix.json").unlink()
        nested = self.game(self.root / "games/one")
        for command in ("pack", "check", "dev", "push", "run"):
            rc, out, err = run(command, cwd=nested)
            self.assertEqual(rc, 1, (out, err))
            self.assertIn(str(self.root / "couchmix.json"), err)

    def test_monorepo_selection_and_contents(self):
        subprocess.run(["git", "init", "-q", self.root], check=True)
        standalone = {"title": "Pong", "exec": ["bin/game", "-f"], "players": 2}
        first = {**standalone, "path": "games/one"}
        other = {"path": "games/two", "exec": ["bin/game"]}
        original = {"games": {"Pong": first, "pong-2": other}}
        write(self.root / "couchmix.json", json.dumps(original))
        write(self.root / "cover.png", "unrelated")
        one = self.root / "games/one"
        write(one / "cover.jpeg", "pong cover")
        write(one / "bin/game", elf())
        write(one / "couchmix.json", "stale")
        write(self.root / "games/two/bin/game", elf(machine=EM_X86_64))
        write(self.root / "games/two/secret", "sibling")
        for options in ((), ("--game", "missing")):
            rc, report, _ = self.pack_json(*options)
            self.assertEqual(rc, 1)
            self.assertIn("pong, pong-2", report["error"])
        rc, report, _ = self.pack_json("--game", "pong", "--dir", ".")
        self.assertEqual(rc, 1)
        self.assertIn("parent", report["error"])
        for cwd, args in ((self.root, ["--game", "PONG"]), (one, [])):
            rc, report, err = self.pack_json(*args, cwd=cwd)
            self.assertEqual(rc, 0, (report, err))
            self.assertEqual(report["asset"], "pong-linux-arm64.tar.gz")
            with tarfile.open(report["path"]) as tar:
                self.assertEqual(tar.getnames(), ["bin/game", "couchmix.json", "cover.jpeg"])
                self.assertEqual(json.load(tar.extractfile("couchmix.json")), {"games": {"pong": standalone}})
                self.assertEqual(tar.extractfile("cover.jpeg").read(), b"pong cover")
        rc, report, _ = self.pack_json("--game", "pong-2", cwd=one)
        self.assertEqual((rc, report["asset"]), (0, "pong-2-linux-amd64.tar.gz"))
        self.assertNotIn("cover.png", members(report["path"]))
        write(one / "dist/bin/game", elf())
        write(one / "dist/couchmix.json", "stale build")
        rc, report, err = self.pack_json("--game", "pong", "--dir", "games/one/dist")
        self.assertEqual(rc, 0, (report, err))
        with tarfile.open(report["path"]) as tar:
            self.assertEqual(tar.getnames(), ["bin/game", "couchmix.json", "cover.jpeg"])
            self.assertEqual(json.load(tar.extractfile("couchmix.json")), {"games": {"pong": standalone}})
        unpacked = Path(self.temp.name) / "unpacked"
        unpacked.mkdir()
        archives.unpack(report["path"], unpacked, report["asset"])
        rc, out, err = run("check", "--json", cwd=unpacked)
        self.assertEqual((rc, json.loads(out).get("game")), (0, "dev:pong"), (out, err))
        self.assertEqual(json.loads((self.root / "couchmix.json").read_text()), original)
        self.assertEqual((one / "dist/couchmix.json").read_text(), "stale build")

    def test_deepest_containing_folder_wins_unless_selected_or_ambiguous(self):
        games = {"hub": {"exec": ["start"]}, "pong": {"path": "games/pong", "exec": ["play"]},
                 "demo": {"path": "games/pong/demo", "exec": ["try"]}}
        write(self.root / "couchmix.json", json.dumps({"games": games}))
        folder = self.root / "games/pong/demo/src"
        folder.mkdir(parents=True)
        self.assertEqual(cmdev.Project(folder).game, "dev:demo")
        self.assertEqual(cmdev.Project(folder, "PONG").game, "dev:pong")
        self.assertEqual(cmdev.Project(folder, "hub").game, "dev:hub")
        self.assertEqual(cmdev.Project(self.root / "games").game, "dev:hub")
        games["twin"] = games["demo"]
        write(self.root / "couchmix.json", json.dumps({"games": games}))
        with self.assertRaisesRegex(cmdev.Fail, "demo, twin.*--game"):
            cmdev.Project(folder)
        self.assertEqual(cmdev.Project(folder, "twin").game, "dev:twin")

    def test_root_game_excludes_nested_games_from_sync_watch_check_and_pack(self):
        games = {"hub": {"exec": ["start"]}, "pong": {"path": "games/pong", "exec": ["bin/game"]}}
        write(self.root / "couchmix.json", json.dumps({"games": games}))
        write(self.root / "start", "#!/bin/sh\nexit 0\n")
        write(self.root / "games/readme", "shared")
        sibling = self.root / "games/pong"
        write(sibling / "bin/game", elf(machine=EM_X86_64))
        write(sibling / "couchmix-dev.json", "{}")
        project = cmdev.Project(self.root, "hub")
        self.assertEqual(set(project.game_files()), {"start", "games/readme", "couchmix.json"})
        for patterns in (["**/*"], ["games/**/*", "start"]):
            project.watch = patterns
            before = project.scan()
            self.assertIn("games/readme", before)
            write(sibling / "extra.dat", str(patterns))
            self.assertEqual(project.scan(), before)
        rc, out, err = run("check", "--game", "hub", "--arch", "arm64", cwd=self.root)
        self.assertEqual(rc, 0, out + err)
        rc, report, err = self.pack_json("--game", "hub", "--arch", "arm64")
        self.assertEqual(rc, 0, (report, err))
        self.assertEqual(set(members(report["path"])), {"start", "games/readme", "couchmix.json"})

    def test_shared_folder_uses_per_game_title_fallback(self):
        games = {"pong": {"exec": ["game"]}, "star-racer": {"exec": ["game"]}}
        write(self.root / "couchmix.json", json.dumps({"games": games}))
        write(self.root / "game", elf())
        for slug, title in (("pong", "Pong"), ("star-racer", "Star Racer")):
            rc, report, err = self.pack_json("--game", slug)
            self.assertEqual((rc, report.get("title")), (0, title), err)
            self.assertEqual(cmdev.resolve_game(cmdev.Project(self.root, slug)).name, title)

    def test_current_directory_matches_internal_symlink_but_not_broken_sibling(self):
        games = {"pong": {"path": "games/pong", "exec": ["game"]},
                 "other": {"path": "loop", "exec": ["game"]}}
        write(self.root / "couchmix.json", json.dumps({"games": games}))
        folder = self.root / "packages/pong"
        write(folder / "game", elf())
        (self.root / "games").mkdir()
        (self.root / "games/pong").symlink_to(folder, target_is_directory=True)
        (self.root / "loop").symlink_to("loop", target_is_directory=True)
        rc, report, err = self.pack_json(cwd=folder)
        self.assertEqual((rc, report.get("asset")), (0, "pong-linux-arm64.tar.gz"), (report, err))

    def test_symlinked_home_dotfiles_repo_is_not_a_game_repo(self):
        home = self.root.parent
        (home / ".git").mkdir()
        alias = home / "home-link"
        alias.symlink_to(home, target_is_directory=True)
        with mock.patch.object(Path, "home", return_value=alias):
            self.assertEqual(cmdev.Project(self.root).repo, self.root.resolve())
            rc, out, err = run("init", cwd=self.root)
            self.assertEqual(rc, 0, out + err)
        self.assertFalse((home / "couchmix.json").exists())
        self.assertTrue((self.root / ".github/workflows/release.yml").exists())

    def test_sole_game_uses_its_own_build_directory_and_slug(self):
        entry = {"path": "games/one", "exec": ["bin/game"]}
        write(self.root / "couchmix.json", json.dumps({"games": {"paddle": entry}}))
        write(self.root / "couchmix-dev.json", '{"build": "false"}')
        write(self.root / "games/one/couchmix-dev.json", '{"build": "python3 build.py"}')
        write(self.root / "games/one/build.py",
              "from pathlib import Path\nPath('bin').mkdir()\n"
              "Path('bin/game').write_text('#!/bin/sh\\nexit 0\\n')\n")
        rc, out, err = run("check", "--json", cwd=self.root)
        self.assertEqual((rc, json.loads(out).get("game")), (0, "dev:paddle"), (out, err))
        self.assertTrue((self.root / "games/one/bin/game").is_file())
        rc, report, _ = self.pack_json()
        self.assertEqual((rc, report["exec"]), (0, ["bin/game"]))

    def test_game_subdirectory_cannot_link_outside_repo(self):
        entry = {"path": "outside", "exec": ["bin/game"]}
        write(self.root / "couchmix.json", json.dumps({"games": {"paddle": entry}}))
        (self.root / "outside").symlink_to(self.root.parent, target_is_directory=True)
        rc, report, _ = self.pack_json()
        self.assertEqual(rc, 1)
        self.assertIn("leaves the repository", report["error"])

    def test_a_single_wrapper_folder_is_refused(self):
        dist = self.root / "dist"
        write(dist / "moon/bin/game", elf(), 0o755)
        rc, report, err = self.pack_json("--dir", "dist")
        self.assertEqual(rc, 1)
        self.assertIn("bin/game", report["error"])

    def test_runs_the_projects_build_first(self):
        script = "import os, pathlib; p = pathlib.Path('bin/game'); p.parent.mkdir(exist_ok=True); " \
                 "p.write_text('#!/bin/sh\\nexit 0\\n'); os.chmod(p, 0o755)"
        write(self.root / "couchmix-dev.json", json.dumps({"build": f"{sys.executable} -c \"{script}\""}))
        rc, out, err = run("pack", "--json", cwd=self.root)
        self.assertEqual(rc, 0, err)
        self.assertEqual(json.loads(out)["exec"], ["bin/game"])
        write(self.root / "couchmix-dev.json", json.dumps({"build": f"{sys.executable} -c \"raise SystemExit(3)\""}))
        rc, out, err = run("pack", "--json", cwd=self.root)
        self.assertEqual(rc, 1)
        self.assertFalse(json.loads(out)["ok"])

    def test_asset_name_matches_slug_exactly(self):
        self.game()
        rc, report, _ = self.pack_json("-o", "other-linux-arm64.tar.gz")
        self.assertEqual(rc, 1)
        self.assertIn("moon-race-linux-arm64.tar.gz", report["error"])
        for slug in ("moon-race", "moon-race-windows", "win32_port.macos", "ios", "freebsd-pong"):
            self.assertEqual(pack.asset_name(slug, "arm64"), f"{slug}-linux-arm64.tar.gz")

    def test_limits_match_the_console(self):
        self.assertEqual(pack.MAX_FILES, archives.MAX_FILES)
        self.assertEqual(pack.COVERS, manifest.COVERS)

    def test_size_and_count_limits(self):
        self.game()
        with mock.patch.object(pack, "MAX_FILES", 3):
            rc, report, err = self.pack_json()
        self.assertEqual(rc, 1)
        self.assertIn("at most 3", report["error"])
        with mock.patch.object(pack, "MAX_ASSET", 10):
            rc, report, err = self.pack_json()
        self.assertEqual(rc, 1)
        self.assertIn("under 2 GiB", report["error"])


class Zipapp(unittest.TestCase):
    def test_standalone_cli_inits_packs_and_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            app = temp / "couchmix.pyz"
            subprocess.run([sys.executable, os.path.join(REPO, "dev", "build-zipapp.py"), "-o", app], check=True)
            self.assertEqual(app.stat().st_mode & 0o777, 0o755)  # the SDK image runs it as any user
            env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "GH_"))}
            env["XDG_CONFIG_HOME"] = str(temp / "config")
            # A gh that can't reach GitHub: the dry run must not need it.
            fake = write(temp / "fakebin/gh", "#!/bin/sh\necho 'gh: offline' >&2\nexit 1\n", 0o755)
            env["PATH"] = str(fake.parent) + os.pathsep + env.get("PATH", "")

            def cli(*args, cwd=temp, check=True, answers=None):
                return subprocess.run([sys.executable, "-I", app, *args], cwd=cwd, env=env, check=check,
                                      capture_output=True, text=True, input=answers)

            for command in ("pack", "release", "init"):
                self.assertIn("usage:", cli(command, "--help").stdout)
            project = temp / "space game"
            write(project / "bin/game", elf(), 0o755)
            cli("init", cwd=project)
            self.assertTrue((project / ".github/workflows/release.yml").is_file())
            self.assertEqual(json.loads((project / "couchmix.json").read_text())["games"]["space-game"]["title"], "Space Game")
            self.assertTrue(json.loads(cli("check", "--json", cwd=project).stdout)["ok"])
            self.assertNotIn("content_rating", (project / "couchmix.json").read_text())
            answers = ["moderate" if key == "money-advertising" else "" for key in oars.LABELS]
            rated = cli("rate", cwd=project, answers="\n".join([*answers, "yes", ""]))
            self.assertIn("Advertising", rated.stdout)
            game = json.loads((project / "couchmix.json").read_text())["games"]["space-game"]
            self.assertEqual(game["content_rating"], {"oars-1.1": {"money-advertising": "moderate"}})
            report = json.loads(cli("pack", "--no-build", "--json", cwd=project).stdout)
            self.assertEqual(sorted(members(report["path"])), ["bin/game", "couchmix.json"])
            dry = cli("release", "v0.1.0", "--upload", "--dry-run", "--allow-dirty", "--repo", "studio/space",
                      "--yes", "--json", "--no-build", cwd=project)
            self.assertTrue(json.loads(dry.stdout)["dry_run"])
            new = temp / "starter"
            cli("new", str(new))
            report = json.loads(cli("pack", "--no-build", "--json", cwd=new).stdout)
            self.assertEqual(report["exec"], ["bin/game"])
            self.assertNotIn(".github/workflows/release.yml", members(report["path"]))


if __name__ == "__main__":
    unittest.main()
