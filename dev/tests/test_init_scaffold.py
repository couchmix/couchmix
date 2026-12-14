"""couchmix init: detect the project's kind, and write couchmix.json and a
release workflow without replacing what's there."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from test_pack import elf, run, write
from kit import scaffold  # noqa: E402
from runner import manifest  # noqa: E402

try:
    import yaml
except ImportError:  # CI's Python has no PyYAML; the text checks still run
    yaml = None

PAGES = "-Wl,-z,max-page-size=${{ matrix.page_size }}"
SDK_JOB = "runs-on: ${{ matrix.runner }}\n    container: ghcr.io/couchmix/sdk:v1\n"
GODOT_PRESETS = '''[preset.0]

name="Pi build"
platform="Linux"
runnable=true

[preset.0.options]

binary_format/architecture="arm64"
[preset.1]
name="PC build"
platform="Linux"
[preset.1.options]
binary_format/architecture="x86_64"
'''

# Each kind: its files, then what its workflow and couchmix.json must have.
PROJECTS = {
    "starter": ({"build.py": "WAYS = {'native': 1}  # --with\n", "src/main.c": ""},
                [SDK_JOB, "python3 build.py --force --with native", "release-action@v1\n"], ["bin/game"]),
    "cmake": ({"CMakeLists.txt": "project(x C)\n# add_executable(${NAME} a.c)\nadd_executable(moon-race main.c)\n"},
              [SDK_JOB, "CMAKE_EXE_LINKER_FLAGS=\"" + PAGES, "name 'moon-race'", "dir: dist"],
              ["bin/moon-race"]),
    "make": ({"Makefile": "TARGET := racer\nall:\n\tcc -o $(TARGET) main.c $(LDFLAGS)\n"},
             [SDK_JOB, f'export LDFLAGS="{PAGES}', "name 'racer'", "dir: dist"], ["bin/racer"]),
    "rust": ({"Cargo.toml": '[package]\nname = "moon_race"\nversion = "0.1.0"\n', "Cargo.lock": ""},
             ["runs-on: ${{ matrix.runner }}", "container: ghcr.io/couchmix/sdk:v1", f"-C link-arg={PAGES}",
              "cargo build --release --locked", "target/release/moon_race", "release-action@v1"],
             ["bin/moon_race"]),
    "go": ({"go.mod": "module github.com/studio/moon-race/v2\n\ngo 1.22\n", "cmd/racer/main.go": "package main\n"},
           ["actions/setup-go@v5", f"CGO_LDFLAGS: '{PAGES}'", f"-extldflags={PAGES}", "./cmd/racer",
            "dist/bin/racer", "release-action@v1"], ["bin/racer"]),
    "zig": ({"build.zig": 'const exe = b.addExecutable(.{ .name = "zigrace", .root_source_file = x });\n'},
            ["mlugg/setup-zig@v2", '-Dtarget="$(uname -m)-linux-gnu"', "--prefix dist", "release-action@v1"],
            ["bin/zigrace"]),
    "godot": ({"project.godot": '[application]\n\nconfig/name="Moon Base"\n'
                                'config/features=PackedStringArray("4.3", "Forward Plus")\n',
               "export_presets.cfg": GODOT_PRESETS},
              ["GODOT_VERSION: '4.3'", "PRESET_ARM64: 'Pi build'", "PRESET_AMD64: 'PC build'", "Godot_v${GODOT_VERSION}-stable_export_templates.tpz",
               "--export-release \"$EXPORT_PRESET\" dist/bin/moon-base", "release-action@v1"], ["bin/moon-base"]),
    "defold": ({"game.project": "[project]\ntitle = Moon Dash\n"},
               ['--platform "$machine-linux"', "import json, sys", "bob.jar", "release-action@v1", "dir: dist"],
               ["game"]),
    "dotnet": ({"Tools.csproj": "<Project><PropertyGroup><OutputType>Library</OutputType></PropertyGroup></Project>",
                "MoonRace.csproj": "<Project><PropertyGroup><OutputType>WinExe</OutputType>"
                                   "<TargetFramework>net9.0</TargetFramework><AssemblyName>Moon.Race</AssemblyName>"
                                   "</PropertyGroup></Project>"},
               ["actions/setup-dotnet@v4", "dotnet-version: '9.0.x'", "dotnet publish MoonRace.csproj",
                '-r "$rid" --self-contained true', "rid=linux-x64", "test -x dist/bin/Moon.Race"], ["bin/Moon.Race"]),
    "generic": ({"main.lua": "-- a game\n"}, ["runs-on: ${{ matrix.runner }}\n", "release-action@v1\n"], ["bin/game"]),
}


class Init(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.temp = Path(temp.name)
        self.cwd = os.getcwd()
        self.addCleanup(os.chdir, self.cwd)
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.temp / "config")})
        env.start()
        self.addCleanup(env.stop)

    def project(self, files, name="moon-race"):
        root = self.temp / name
        root.mkdir(exist_ok=True)
        for rel, text in files.items():
            write(root / rel, text)
        return root

    def init(self, root, *args):
        rc, out, err = run("init", *args, cwd=root)
        self.assertEqual(rc, 0, out + err)
        return out + err

    def check_workflow(self, text):
        self.assertIn("tags: ['v*']", text)
        self.assertIn("contents: write", text)
        self.assertIn("arch: arm64, runner: ubuntu-24.04-arm", text)
        self.assertIn("arch: amd64, runner: ubuntu-24.04,", text)
        self.assertIn("arch: ${{ matrix.arch }}", text)
        if yaml is None:
            return
        doc = yaml.safe_load(text)
        on = doc.get("on", doc.get(True))  # YAML 1.1 reads a bare "on" as true
        self.assertEqual(on, {"push": {"tags": ["v*"]}})
        self.assertEqual(doc["permissions"], {"contents": "write"})
        release = doc["jobs"]["release"]
        self.assertEqual(release["runs-on"], "${{ matrix.runner }}")
        rows = release["strategy"]["matrix"]["include"]
        self.assertEqual([(row["arch"], row["runner"], row["page_size"]) for row in rows],
                         [("arm64", "ubuntu-24.04-arm", 16384), ("amd64", "ubuntu-24.04", 4096)])
        self.assertEqual(release["env"]["COUCHMIX_ARCH"], "${{ matrix.arch }}")
        steps = release["steps"]
        self.assertEqual(steps[-1]["with"]["arch"], "${{ matrix.arch }}")
        self.assertEqual(steps[0]["uses"], "actions/checkout@v4")
        self.assertEqual(steps[-1]["uses"], "couchmix/release-action@v1")
        for step in steps:
            self.assertTrue(("uses" in step) != ("run" in step), step)

    def test_each_kind_of_project(self):
        for kind, (files, needles, program) in PROJECTS.items():
            with self.subTest(kind=kind):
                root = self.project(files, kind)
                self.assertEqual(scaffold.detect(root), kind)
                said = self.init(root)
                self.assertIn(f"This looks like {scaffold.LABELS[kind]}.", said)
                workflow = (root / ".github/workflows/release.yml").read_text()
                self.check_workflow(workflow)
                for needle in needles:
                    self.assertIn(needle, workflow)
                data = json.loads((root / "couchmix.json").read_text())["games"][kind]
                self.assertEqual(data.get("exec"), program)
                self.assertEqual(data["players"], 1)
                game = manifest.Manifest(data, title="x")
                self.assertTrue(game.name)
                self.assertIn("release v0.1.0", said)

    def test_titles_come_from_the_engine_project(self):
        godot = self.project(PROJECTS["godot"][0], "godot-game")
        self.init(godot)
        self.assertEqual(json.loads((godot / "couchmix.json").read_text())["games"]["godot-game"]["title"], "Moon Base")
        defold = self.project(PROJECTS["defold"][0], "defold-game")
        self.init(defold)
        self.assertEqual(json.loads((defold / "couchmix.json").read_text())["games"]["defold-game"]["title"], "Moon Dash")
        named = self.project({"main.lua": ""}, "plain")
        self.init(named, "--name", "Star Hop")
        self.assertEqual(json.loads((named / "couchmix.json").read_text())["games"]["plain"]["title"], "Star Hop")

    def test_web_game_uses_a_single_runner_and_a_portable_asset(self):
        for name, files in (
            ("static", {"index.html": "<canvas>"}),
            ("explicit", {"couchmix.json": '{"games":{"explicit":{"entry":"game.html"}}}', "game.html": ""}),
            ("npm", {"package.json": '{"scripts":{"build":"vite build"}}', "package-lock.json": "{}"}),
        ):
            with self.subTest(name=name):
                root = self.project(files, name)
                said = self.init(root)
                self.assertIn("This looks like a web game.", said)
                self.assertNotIn('Set "exec"', said)
                entry = manifest.games((root / "couchmix.json").read_bytes())[name]
                self.assertEqual(entry["entry"], "game.html" if name == "explicit" else "index.html")
                self.assertNotIn("exec", entry)
                text = (root / scaffold.WORKFLOW).read_text()
                self.assertIn("tags: ['v*']", text)
                self.assertNotIn("matrix", text)
                self.assertIn("arch: web", text)
                self.assertIn("runs-on: ubuntu-24.04\n", text)
                self.assertIn("uses: couchmix/release-action@v1", text)
                if yaml:
                    job = yaml.safe_load(text)["jobs"]["release"]
                    self.assertEqual(job["steps"][-1]["with"]["arch"], "web")
                if name == "npm":
                    self.assertIn("npm ci", text)
                    self.assertIn("npm run build", text)
                    self.assertIn("dir: dist", text)
                else:
                    self.assertNotIn("npm", text)
                    self.assertNotIn("dir: dist", text)
                    self.assertEqual(manifest.load_tree(root).arch, "web")

    def test_web_template_is_selectable_and_does_not_override_native_exec(self):
        root = self.project({"couchmix.json": '{"games":{"moon-race":{"exec":["game"]}}}', "index.html": ""})
        self.assertIn("This looks like a game folder.", self.init(root))
        self.init(root, "--template", "web", "--force")
        self.assertEqual(manifest.load_tree(root).arch, "web")

    def test_web_subfolders_use_scoped_workflows_and_the_root_catalog(self):
        root = self.project({"couchmix.json": json.dumps({"games": {
            "native": {"exec": ["bin/game"]},
            "paddle": {"entry": "play.html", "path": "arcade games/bat"},
        }})})
        subprocess.run(["git", "init", "-q", root], check=True)
        static = root / "arcade games/bat"
        npm = root / "arcade games/runner"
        write(static / "play.html", "<canvas>")
        write(static / "couchmix.json", "stale")
        write(npm / "package.json", '{"scripts":{"build":"vite build"}}')
        self.init(static, "--force")
        self.init(npm)
        games = manifest.games((root / "couchmix.json").read_bytes())
        self.assertEqual(games["native"], {"exec": ["bin/game"]})
        self.assertEqual(games["paddle"]["entry"], "play.html")
        self.assertEqual(games["runner"]["entry"], "index.html")
        for name, folder in (("paddle", static), ("runner", npm)):
            subdir = folder.relative_to(root).as_posix()
            self.assertEqual(games[name]["path"], subdir)
            workflow = (root / f".github/workflows/release-{name}.yml").read_text()
            self.assertIn(f"tags: ['{name}/v*']", workflow)
            self.assertIn(f"working-directory: '{subdir}'", workflow)
            self.assertIn(f"game: '{name}'", workflow)
            self.assertIn("arch: web", workflow)
            self.assertNotIn("matrix", workflow)
            if name == "runner":
                self.assertIn("npm install", workflow)
                self.assertIn("npm run build", workflow)
                self.assertIn(f"dir: '{subdir}/dist'", workflow)
            else:
                self.assertIn(f"dir: '{subdir}'", workflow)

    def test_godot_without_an_arm64_preset_says_how_to_add_one(self):
        root = self.project({"project.godot": '[application]\nconfig/name="Moon"\n'})
        said = self.init(root)
        self.assertIn('name it "Linux ARM64"', said)
        workflow = (root / ".github/workflows/release.yml").read_text()
        self.assertIn(f"GODOT_VERSION: '{scaffold.DEFAULT_GODOT}'", workflow)
        self.assertIn("PRESET_ARM64: 'Linux ARM64'", workflow)
        self.assertIn("PRESET_AMD64: 'Linux x86_64'", workflow)
        self.assertIn('name it "Linux x86_64"', said)

    def test_go_skips_command_folders_whose_names_would_break_the_shell(self):
        root = self.project({"go.mod": "module example.com/moon\n",
                             "cmd/a;touch pwned/main.go": "package main\n",
                             "cmd/racer/main.go": "package main\n"})
        self.assertEqual(scaffold.go_target(root), ("./cmd/racer", "racer"))
        bad = self.project({"go.mod": "module example.com/moon\n",
                            "cmd/$(id)/main.go": "package main\n"}, "bad")
        target, name = scaffold.go_target(bad)
        self.assertEqual((target, name), (".", "moon"))
        self.init(bad)
        self.assertNotIn("$(id)", (bad / ".github/workflows/release.yml").read_text())

    def test_a_prebuilt_program_gets_an_explicit_exec(self):
        root = self.project({})
        write(root / "bin/game", elf(), 0o755)
        self.init(root)
        data = json.loads((root / "couchmix.json").read_text())
        self.assertEqual(data["games"]["moon-race"], {"title": "Moon Race", "description": "",
                                                      "players": 1, "exec": ["bin/game"]})
        self.assertNotIn("Set \"exec\"", self.init(root, "--force"))
        unknown = self.project({"main.lua": ""}, "lua-game")
        self.assertIn('Set "exec" in couchmix.json', self.init(unknown))

    def test_a_build_command_uses_the_sdk_workflow(self):
        root = self.project({"main.lua": ""})
        self.init(root, "--build", "make console")
        workflow = (root / ".github/workflows/release.yml").read_text()
        self.check_workflow(workflow)
        self.assertIn(SDK_JOB, workflow)
        self.assertIn("run: |\n          make console\n", workflow)
        self.assertEqual(json.loads((root / "couchmix-dev.json").read_text()),
                         {"$schema": scaffold.CONFIG_SCHEMA, "build": "make console"})

    def test_existing_files_are_kept_unless_forced(self):
        root = self.project(PROJECTS["cmake"][0])
        write(root / "couchmix.json", '{"games": {"moon-race": {"title": "Mine", "exec": ["bin/game"]}}}\n')
        write(root / ".github/workflows/release.yml", "# mine\n")
        said = self.init(root)
        self.assertIn("Kept couchmix.json", said)
        self.assertIn("Kept .github/workflows/release.yml", said)
        self.assertEqual((root / "couchmix.json").read_text(), '{"games": {"moon-race": {"title": "Mine", "exec": ["bin/game"]}}}\n')
        self.assertEqual((root / ".github/workflows/release.yml").read_text(), "# mine\n")
        # couchmix-dev.json is there now: init again keeps it and still works.
        said = self.init(root)
        self.assertIn("Kept couchmix-dev.json", said)
        rc, out, err = run("init", "--name", "Other", cwd=root)
        self.assertEqual(rc, 1)
        self.assertIn("--force", err)
        self.init(root, "--force", "--name", "Other")
        self.assertEqual(json.loads((root / "couchmix.json").read_text())["games"]["moon-race"]["title"], "Other")
        self.assertIn("add_executable", (root / "CMakeLists.txt").read_text())
        self.assertIn("cmake --build", (root / ".github/workflows/release.yml").read_text())
        self.assertEqual(json.loads((root / "couchmix-dev.json").read_text()),
                         {"$schema": scaffold.CONFIG_SCHEMA, "name": "Other"})

    def test_editing_a_catalog_keeps_custom_schema_and_metadata(self):
        original = {"$schema": "./custom.json", "extension": {"example": 1},
                    "games": {"one": {"entry": "index.html"}}}
        root = self.project({"couchmix.json": json.dumps(original)})
        subprocess.run(["git", "init", "-q", root], check=True)
        write(root / "two/index.html", "<canvas>")
        self.init(root / "two")
        edited = json.loads((root / "couchmix.json").read_text())
        self.assertEqual(edited["games"].pop("two")["entry"], "index.html")
        self.assertEqual(edited, original)

    def test_force_can_replace_a_flat_object_but_never_a_damaged_catalog(self):
        root = self.project({"bin/game": elf()})
        path = write(root / "couchmix.json", '{"title":"Old","exec":["old"]}')
        original = path.read_bytes()
        self.assertEqual(run("init", cwd=root)[0], 1)
        self.assertEqual(path.read_bytes(), original)
        self.init(root, "--force", "--name", "New")
        game = manifest.games(path.read_bytes())[root.name]
        self.assertEqual((game["title"], game["exec"]), ("New", ["bin/game"]))
        for bad in (b'{"games":{"existing":{},"sibling":{"exec":["play"]}}}', b'{"games":', b'[]'):
            path.write_bytes(bad)
            self.assertEqual(run("init", "--force", cwd=root)[0], 1)
            self.assertEqual(path.read_bytes(), bad)

    def test_template_choice_and_opting_out(self):
        root = self.project(PROJECTS["cmake"][0])
        self.init(root, "--template", "rust")
        self.assertTrue((root / "couchmix.json").exists())
        self.assertIn("cargo build", (root / ".github/workflows/release.yml").read_text())
        other = self.project(PROJECTS["cmake"][0], "other")
        said = self.init(other, "--no-workflow")
        self.assertFalse((other / ".github").exists())
        self.assertTrue((other / "couchmix.json").is_file())
        self.assertIn("This looks like CMake", said)
        rc, out, err = run("init", "--template", "unity", cwd=other)
        self.assertEqual(rc, 2)

    def test_monorepo_init_merges_root_entries_and_writes_scoped_workflows(self):
        root = self.project({})
        subprocess.run(["git", "init", "-q", root], check=True)
        first = root / "games/pong-one"
        second = root / "games/two"
        write(first / "bin/pong", elf(), 0o755)
        write(second / "Makefile", "TARGET := paddle\n")
        for folder in (first, second):
            self.init(folder)
            self.assertTrue((folder / "couchmix-dev.json").is_file())
            self.assertFalse((folder / "couchmix.json").exists())
            self.assertFalse((folder / ".github").exists())
        games = manifest.games((root / "couchmix.json").read_bytes())
        self.assertEqual(set(games), {"pong-one", "two"})
        self.assertEqual(games["pong-one"]["exec"], ["bin/pong"])
        self.assertEqual(games["pong-one"]["path"], "games/pong-one")
        for name in games:
            workflow = (root / f".github/workflows/release-{name}.yml").read_text()
            self.assertIn(f"tags: ['{name}/v*']", workflow)
            self.assertIn(f"working-directory: 'games/{name}'", workflow)
            self.assertIn(f"game: '{name}'", workflow)
            if name == "two":
                self.assertIn("dir: 'games/two/dist'", workflow)
            else:
                self.assertIn("dir: 'games/pong-one'", workflow)
        self.init(first, "--force", "--name", "Better Pong")
        updated = manifest.games((root / "couchmix.json").read_bytes())
        self.assertEqual(updated["two"], games["two"])
        self.assertEqual(updated["pong-one"]["title"], "Better Pong")
        other = root / "another/two"
        other.mkdir(parents=True)
        rc, _, err = run("init", "--force", cwd=other)
        self.assertEqual(rc, 1)
        self.assertIn("different folder", err)
        self.assertEqual(manifest.games((root / "couchmix.json").read_bytes()), updated)

    def test_generated_game_keys_can_be_used_as_tag_prefixes(self):
        root = self.project({})
        subprocess.run(["git", "init", "-q", root], check=True)
        for name, expected in (("abc..abc", "abc-abc"), ("my.lock", "my-lock")):
            folder = root / name
            folder.mkdir()
            self.init(folder)
            workflow = (root / f".github/workflows/release-{expected}.yml").read_text()
            self.assertIn(f"tags: ['{expected}/v*']", workflow)

    def test_new_in_existing_worktree_uses_root_manifest(self):
        root = self.project({})
        subprocess.run(["git", "init", "-q", root], check=True)
        for slug in ("platformer", "racer_2"):
            rc, out, err = run("new", f"games/{slug}", cwd=root)
            self.assertEqual(rc, 0, out + err)
            self.assertFalse((root / f"games/{slug}/couchmix.json").exists())
            self.assertTrue((root / f".github/workflows/release-{slug}.yml").is_file())
        games = manifest.games((root / "couchmix.json").read_bytes())
        self.assertEqual(set(games), {"platformer", "racer_2"})
        self.assertEqual(games["racer_2"]["path"], "games/racer_2")

    def test_agents_alone_on_an_existing_project_only_updates_agents(self):
        root = self.project({"main.lua": ""})
        write(root / "couchmix-dev.json", "{}\n")
        said = self.init(root, "--agents")
        self.assertTrue((root / "AGENTS.md").is_file())
        self.assertFalse((root / "couchmix.json").exists())
        self.assertNotIn("Next:", said)

    def test_names_that_arent_safe_fall_back_to_the_folder(self):
        root = self.project({"CMakeLists.txt": "add_executable(${PROJECT_NAME} main.c)\n"})
        self.init(root)
        self.assertEqual(json.loads((root / "couchmix.json").read_text())["games"]["moon-race"]["exec"], ["bin/moon-race"])
        self.assertEqual(scaffold.safe_name("a b; rm -rf /", "fallback"), "fallback")
        self.assertEqual(scaffold.yaml_quote("it's"), "'it''s'")

    def test_make_with_an_unknown_program_says_to_check_it(self):
        root = self.project({"Makefile": "all:\n\tcc main.c\n"})
        said = self.init(root)
        self.assertIn("Check the program name (moon-race)", said)
        self.assertIn("Couchmix guessed", (root / ".github/workflows/release.yml").read_text())


if __name__ == "__main__":
    unittest.main()
