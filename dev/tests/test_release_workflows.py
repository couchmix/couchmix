"""The kit's release trigger, the starter's release workflow, the SDK image
and the starter's build."""
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

try:
    import yaml
except ImportError:  # CI's Debian image runs without PyYAML.
    yaml = None

ROOT = Path(__file__).resolve().parents[2]
KIT_WORKFLOW = ROOT / ".github/workflows/release.yml"
IMAGES_WORKFLOW = ROOT / ".github/workflows/images.yml"
FLASH_TOOLS_WORKFLOW = ROOT / ".github/workflows/flash-tools.yml"
SDK_WORKFLOW = ROOT / ".github/workflows/sdk-image.yml"
STARTER_WORKFLOW = ROOT / "dev/kit/starter/.github/workflows/release.yml"
DOCKERFILE = ROOT / "dev/sdk/Dockerfile"
PACKAGES = ROOT / "console/setup/steps/packages.sh"


def github_filter(pattern):
    """A regex for a GitHub Actions branch/tag filter pattern: * is any run
    without /, ** any run at all, ? and + make the character or [class]
    before them optional or repeated, and \\ escapes."""
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            out.append(re.escape(pattern[i + 1]))
            i += 2
            continue
        if pattern.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        if c == "*":
            out.append("[^/]*")
        elif c == "[":
            end = pattern.index("]", i)
            out.append(pattern[i:end + 1])
            i = end + 1
            continue
        elif c in "?+":
            out.append(c)
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z")


def matches(patterns, ref):
    """GitHub's rule: the last pattern that matches decides; ! excludes."""
    result = False
    for pattern in patterns:
        negate = pattern.startswith("!")
        if github_filter(pattern[1:] if negate else pattern).match(ref):
            result = not negate
    return result


def load_yaml(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    # YAML 1.1 reads a bare `on` as true.
    if True in data:
        data["on"] = data.pop(True)
    return data


def kit_tag_patterns():
    text = KIT_WORKFLOW.read_text(encoding="utf-8")
    line = re.search(r"^\s+tags:\s*\[(.*)\]\s*$", text, re.M)
    return [p.strip().strip("'\"") for p in line.group(1).split(",")]


class Triggers(unittest.TestCase):
    def test_filter_semantics(self):
        self.assertTrue(matches(["v*"], "v1"))
        self.assertFalse(matches(["v*"], "v1/x"))
        self.assertTrue(matches(["v**"], "v1/x"))
        self.assertTrue(matches(["v[12].[0-9]+.[0-9]+"], "v2.10.3"))
        self.assertFalse(matches(["v[12].[0-9]+.[0-9]+"], "v3.1.0"))
        self.assertFalse(matches(["v[12].[0-9]+.[0-9]+"], "v1x2.3"))
        self.assertFalse(matches(["*", "!v1"], "v1"))

    def test_kit_release_takes_versions_not_moving_major_tags(self):
        patterns = kit_tag_patterns()
        for tag in ("v0.1.0", "v1.2.3", "v0.2.0-beta.1", "v10.20.30-rc.1"):
            self.assertTrue(matches(patterns, tag), tag)
        for tag in ("v1", "v2", "v1.2", "latest", "release-1.0.0"):
            self.assertFalse(matches(patterns, tag), tag)

    def test_starter_releases_on_any_v_tag(self):
        text = STARTER_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("tags: ['v*']", text)
        self.assertIn("uses: couchmix/release-action@v1", text)
        self.assertIn("python3 build.py --force --with native", text)


@unittest.skipIf(yaml is None, "PyYAML is not installed")
class WorkflowShapes(unittest.TestCase):
    def test_starter_workflow_builds_in_the_sdk_and_releases_with_the_action(self):
        workflow = load_yaml(STARTER_WORKFLOW)
        self.assertEqual(workflow["on"], {"push": {"tags": ["v*"]}})
        self.assertEqual(workflow["permissions"], {"contents": "write"})
        job = workflow["jobs"]["release"]
        self.assertEqual((job["runs-on"], job["container"]), ("${{ matrix.runner }}", "ghcr.io/couchmix/sdk:v1"))
        steps = job["steps"]
        self.assertEqual(steps[0]["uses"], "actions/checkout@v4")
        self.assertEqual(steps[1]["run"].strip(), "python3 build.py --force --with native")
        self.assertEqual(steps[-1], {"uses": "couchmix/release-action@v1",
                                    "with": {"arch": "${{ matrix.arch }}"}})

    def test_sdk_image_workflow(self):
        workflow = load_yaml(SDK_WORKFLOW)
        for event in ("push", "pull_request"):
            paths = workflow["on"][event]["paths"]
            for path in ("console/setup/steps/packages.sh", "dev/sdk/**", "dev/couchmix-dev", "dev/kit/**",
                         "console/library/__init__.py", "console/library/catalog.py",
                         "console/library/registry.py", "console/library/release_assets.py",
                         "console/runner/manifest.py", "console/runner/architecture.py",
                         "console/runner/oars.py", "console/supervisor/guest_agent.py",
                         ".github/workflows/sdk-image.yml"):
                self.assertIn(path, paths)
        self.assertEqual(workflow["on"]["push"]["branches"], ["main"])
        builds = workflow["jobs"]["build"]["strategy"]["matrix"]["include"]
        self.assertEqual({(b["platform"], b["runner"]) for b in builds},
                         {("linux/arm64", "ubuntu-24.04-arm"), ("linux/amd64", "ubuntu-24.04")})
        smoke = [s for s in workflow["jobs"]["build"]["steps"] if "smoke.sh" in s.get("run", "")]
        self.assertTrue(any(s["run"].endswith(" native") and "if" not in s for s in smoke))
        self.assertTrue(any(s["run"].endswith(" cross") and "if" not in s for s in smoke))
        publish = workflow["jobs"]["publish"]
        self.assertIn("github.ref == 'refs/heads/main'", publish["if"])
        self.assertIn("github.event_name != 'pull_request'", publish["if"])
        self.assertEqual(publish["permissions"]["packages"], "write")

    def test_images_workflow_triggers_verify_and_pruning(self):
        workflow = load_yaml(IMAGES_WORKFLOW)
        on = workflow["on"]
        self.assertEqual(on["push"]["branches"], ["main"])
        paths = on["push"]["paths"]
        for expected in ("image/**", "console/**", "launcher/**", "system/**", ".github/workflows/images.yml"):
            self.assertIn(expected, paths)
        self.assertTrue(matches(paths, "console/runner/jail.py"))
        self.assertTrue(matches(paths, "image/boards/pi5/board.conf"))
        self.assertFalse(matches(paths, "README.md"))
        self.assertFalse(matches(paths, "console/tests/test_github.py"))
        self.assertTrue(on["schedule"])
        self.assertIn("workflow_call", on)
        self.assertIn("workflow_dispatch", on)
        dispatch_boards = set(on["workflow_dispatch"]["inputs"]["board"]["options"])
        for conf in (ROOT / "image/boards").glob("*/board.conf"):
            self.assertIn(conf.parent.name, dispatch_boards)
        publish = workflow["jobs"]["publish"]
        self.assertIn("github.event_name == 'schedule'", publish["if"])
        self.assertIn("github.event_name == 'workflow_dispatch'", publish["if"])
        self.assertIn("github.ref == 'refs/heads/main'", publish["if"])
        self.assertNotIn("github.event_name == 'push'", publish["if"])
        self.assertIn("--keep 3", publish["steps"][-1]["run"])

    def test_kit_release_workflow_builds_and_publishes_board_images_on_tags(self):
        workflow = load_yaml(KIT_WORKFLOW)
        jobs = workflow["jobs"]
        images = jobs["board-images"]
        self.assertEqual(images["uses"], "./.github/workflows/images.yml")
        self.assertEqual(images["with"], {"board": "all", "run_firstboot": True})
        self.assertIn("github.ref_type == 'tag'", images["if"])
        publish = jobs["publish"]
        self.assertIn("board-images", publish["needs"])
        self.assertIn("needs.board-images.result == 'success'", publish["if"])
        self.assertIn("--images-dir images", publish["steps"][-1]["run"])
        self.assertIn('--sha "$GITHUB_SHA"', publish["steps"][-1]["run"])

    def test_flash_tools_workflow_separates_source_and_release_tokens(self):
        workflow = load_yaml(FLASH_TOOLS_WORKFLOW)
        step = workflow["jobs"]["publish"]["steps"][-1]
        self.assertEqual(step["env"]["COUCHMIX_SOURCE_GH_TOKEN"], "${{ github.token }}")
        self.assertIn("COUCHMIX_FLASH_TOOLS_TOKEN", step["env"]["GH_TOKEN"])


class SdkImage(unittest.TestCase):
    # Each couchmix-1 runtime library and the -dev package a game builds
    # against (None: a driver or a loader's backend, with nothing to link).
    DEV_PACKAGES = {
        "libsdl2-2.0-0": "libsdl2-dev", "libsdl2-image-2.0-0": "libsdl2-image-dev",
        "libsdl2-mixer-2.0-0": "libsdl2-mixer-dev", "libsdl2-ttf-2.0-0": "libsdl2-ttf-dev",
        "libsdl2-net-2.0-0": "libsdl2-net-dev", "libsdl3-0": "libsdl3-dev", "libsdl3-image0": "libsdl3-image-dev",
        "libsdl3-ttf0": "libsdl3-ttf-dev", "libegl1": "libegl-dev", "libgles2": "libgles-dev",
        "libegl-mesa0": None, "libgl1-mesa-dri": None, "libgbm1": "libgbm-dev", "libvulkan1": "libvulkan-dev",
        "mesa-vulkan-drivers": None, "libgl1": "libgl-dev", "libopengl0": "libopengl-dev",
        "libglu1-mesa": "libglu1-mesa-dev", "libopenal1": "libopenal-dev",
        "libpipewire-0.3-0t64": "libpipewire-0.3-dev", "libdecor-0-0": "libdecor-0-dev",
        "libwayland-egl1": "libwayland-dev", "libasound2t64": "libasound2-dev", "libpulse0": "libpulse-dev",
        "libxkbcommon0": "libxkbcommon-dev", "libx11-6": "libx11-dev", "libxext6": "libxext-dev",
        "libxi6": "libxi-dev", "libgles1": "libgles-dev",
    }

    def test_development_files_follow_the_console_runtime(self):
        text = PACKAGES.read_text(encoding="utf-8")
        block = re.search(r"^PKGS_RUNTIME=\((.*?)^\)", text, re.S | re.M).group(1)
        runtime = {word for line in block.splitlines() for word in line.split("#", 1)[0].split()}
        self.assertEqual(runtime, set(self.DEV_PACKAGES),
                         "PKGS_RUNTIME changed: add its -dev package to dev/sdk/Dockerfile and to this table")
        docker = DOCKERFILE.read_text(encoding="utf-8")
        dev = set(re.search(r'dev="([^"]*)"', docker).group(1).replace("\\", " ").split())
        self.assertLessEqual({p for p in self.DEV_PACKAGES.values() if p}, dev)

    def test_image_ships_the_cli_from_this_checkout_without_an_entrypoint(self):
        docker = DOCKERFILE.read_text(encoding="utf-8")
        self.assertIn("python3 dev/build-zipapp.py", docker)
        self.assertIn("console/runner/oars.py", docker)
        self.assertIn("COPY console/supervisor/guest_agent.py console/supervisor/", docker)
        self.assertIn("COPY --from=cli /couchmix /usr/local/bin/couchmix", docker)
        self.assertNotRegex(docker, r"(?m)^\s*(ENTRYPOINT|USER)\b")
        self.assertIn("APT::Sandbox::User=root", docker)
        self.assertIn("max-page-size=16384", docker)


class StarterContainerImage(unittest.TestCase):
    """build.py compiles in the SDK image, pulled once, else in its own small one."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("starter_build", ROOT / "dev/kit/starter/build.py")
        self.build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.build)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.marker = Path(tmp.name) / "build/.sdk-pull-failed-amd64"
        patcher = patch.object(self.build, "ROOT", Path(tmp.name))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.images = {}
        self.pull = 1
        self.commands = []

    def run_fake(self, command, **options):
        self.commands.append(command)
        if command[1:3] == ["image", "inspect"]:
            return SimpleNamespace(returncode=0 if command[3] in self.images else 1, stdout=self.images.get(command[3], ""))
        if command[1] == "pull":
            if self.pull == "timeout":
                raise subprocess.TimeoutExpired(command, options["timeout"])
            if self.pull == 0:
                self.images[command[-1]] = command[3].split("/")[-1]
            return SimpleNamespace(returncode=self.pull)
        if command[1] == "tag":
            self.images[command[3]] = self.images[command[2]]
            return SimpleNamespace(returncode=0)
        if command[1] == "build":
            self.assertEqual(options["input"], self.build.DOCKERFILE.encode())
            self.images[command[3]] = command[5].split("/")[-1]
            return SimpleNamespace(returncode=0)
        raise AssertionError(command)

    def image(self, arch="amd64"):
        self.commands.clear()
        with patch.object(self.build, "run", self.run_fake), patch("builtins.print"):
            return self.build.build_image("podman", arch)

    def verbs(self):
        return [c[1] for c in self.commands if c[1] != "image"]

    def test_prebuilt_stamp_matches_only_its_arm64_binary(self):
        self.build.ROOT = self.build.SRC.parent
        self.assertEqual(self.build.fingerprint("arm64"), self.build.STAMP.read_text().strip())
        self.assertNotEqual(self.build.fingerprint("amd64"), self.build.fingerprint("arm64"))
        self.assertTrue(self.build.matches_arch(self.build.PROGRAM, "arm64"))
        self.assertFalse(self.build.matches_arch(self.build.PROGRAM, "amd64"))

    def test_starter_uses_paired_architecture_aliases_and_auto_default(self):
        for alias, arch in (("aarch64", "arm64"), ("x86_64", "amd64"), ("x64", "amd64"), ("auto", "arm64")):
            with self.subTest(alias=alias), patch.dict(os.environ, {"COUCHMIX_ARCH": alias}), \
                    patch("sys.argv", ["build.py"]), patch.object(self.build, "fingerprint") as fingerprint, \
                    patch.object(self.build, "toolchain", return_value=(None, None)), patch("builtins.print"):
                self.build.main()
                fingerprint.assert_called_once_with(arch)

    def test_uses_the_sdk_when_it_is_here(self):
        self.images[self.build.SDK_IMAGE] = "amd64"
        self.assertEqual(self.image(), "couchmix-sdk:v1-amd64")
        self.assertEqual(self.verbs(), ["tag"])

    def test_pulls_the_sdk_once(self):
        self.pull = 0
        self.assertEqual(self.image(), "couchmix-sdk:v1-amd64")
        self.assertEqual(self.verbs(), ["pull", "tag"])
        self.assertEqual(self.image(), "couchmix-sdk:v1-amd64")
        self.assertEqual(self.verbs(), [])

    def test_offline_falls_back_to_the_small_image_and_waits_a_day_to_pull_again(self):
        self.assertEqual(self.image(), "couchmix-sdl3-build:3-amd64")
        self.assertEqual(self.verbs(), ["pull", "build"])
        self.assertTrue(self.marker.exists())
        self.assertEqual(self.image(), "couchmix-sdl3-build:3-amd64")
        self.assertEqual(self.verbs(), [])
        day_ago = time.time() - self.build.PULL_RETRY - 60
        os.utime(self.marker, (day_ago, day_ago))
        self.pull = 0
        self.assertEqual(self.image(), "couchmix-sdk:v1-amd64")
        self.assertFalse(self.marker.exists())

    def test_switching_platforms_reuses_both_fallback_images(self):
        for arch in ("amd64", "arm64", "amd64", "arm64"):
            self.assertEqual(self.image(arch), f"couchmix-sdl3-build:3-{arch}")
        self.assertEqual(self.verbs(), [])
        self.assertEqual(len(self.images), 2)

    def test_arm_host_builds_an_amd64_game_in_native_container(self):
        self.build.ROOT = self.build.SRC.parent
        with (patch.object(self.build, "engine", return_value="docker"),
              patch.object(self.build, "host_arch", return_value="arm64"),
              patch.object(self.build, "build_image", return_value="host-sdk") as choose,
              patch.object(self.build, "run", return_value=SimpleNamespace(returncode=0, stdout=b"\x7fELF")) as run,
              patch("builtins.print")):
            self.build.container("amd64")(self.marker.parent.parent / "game")
        choose.assert_called_once_with("docker", "arm64", cross_amd64=True)
        command, = run.call_args.args
        self.assertEqual(command[command.index("--platform") + 1], "linux/arm64")
        self.assertIn("COUCHMIX_ARCH=amd64", command)

    def test_non_linux_cross_toolchain_uses_target_sdl_flags(self):
        with (patch.object(self.build.platform, "system", return_value="Darwin"),
              patch.object(self.build.shutil, "which", side_effect=lambda command: command),
              patch.object(self.build, "pkg_config", side_effect=[None, ["-L/target", "-lSDL3"]]) as pkg,
              patch.dict(os.environ, {"PKG_CONFIG_LIBDIR": "/target/pkgconfig"}),
              patch.object(self.build, "compiler") as compiler):
            self.build.cross("amd64")
        self.assertEqual(pkg.call_args_list[0].args, (["x86_64-linux-gnu-pkg-config"],))
        self.assertEqual(pkg.call_args.args[1]["PKG_CONFIG_LIBDIR"], "/target/pkgconfig")
        compiler.assert_called_once_with(["x86_64-linux-gnu-gcc"], ["-L/target", "-lSDL3"], self.build.ldflags("amd64"))

    def test_arm64_sdk_cached_before_amd64_cross_compiler_uses_fallback(self):
        self.images["couchmix-sdk:v1-arm64"] = "arm64"
        self.images[self.build.SDK_IMAGE] = "arm64"
        self.pull = 0
        with patch.object(self.build, "run", side_effect=self.run_fake):
            image = self.build.build_image("docker", "arm64", cross_amd64=True)
        self.assertEqual(image, "couchmix-sdl3-build:3-arm64")
        self.assertEqual(self.verbs(), ["pull", "build"])

    def test_a_stalled_pull_is_given_up(self):
        self.pull = "timeout"
        self.assertEqual(self.image(), "couchmix-sdl3-build:3-amd64")
        self.assertEqual(self.verbs(), ["pull", "build"])
        pull = next(c for c in self.commands if c[1] == "pull")
        self.assertEqual(pull[2:], ["--platform", "linux/amd64", "ghcr.io/couchmix/sdk:v1"])


if __name__ == "__main__":
    unittest.main()
