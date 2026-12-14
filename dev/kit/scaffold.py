"""couchmix init: what kind of project this is, and the couchmix.json and
GitHub release workflow that publish it for Couchmix."""
from dataclasses import dataclass, field
from functools import partial
import errno
import json
import os
from pathlib import Path
import re
import secrets

from cli_common import Fail
from kit import catalog
from runner import manifest

try:
    import tomllib
except ImportError:  # Python 3.10
    tomllib = None

TEMPLATES = ("starter", "cmake", "make", "rust", "go", "zig", "godot", "defold", "dotnet", "web", "generic")
LABELS = {
    "starter": "the Couchmix starter (build.py)", "cmake": "CMake", "make": "Make", "rust": "Rust (Cargo)",
    "go": "Go", "zig": "Zig", "godot": "Godot 4", "defold": "Defold", "dotnet": ".NET",
    "web": "a web game", "generic": "a game folder",
}
WORKFLOW = Path(".github") / "workflows" / "release.yml"
MANIFEST_SCHEMA = "https://developer.couchmix.gg/schemas/couchmix.schema.json"
CONFIG_SCHEMA = "https://developer.couchmix.gg/schemas/couchmix-dev.schema.json"
ACTION = "couchmix/release-action@v1"
SDK = "ghcr.io/couchmix/sdk:v1"
PAGES = "-Wl,-z,max-page-size=${{ matrix.page_size }}"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,99}")
DEFAULT_GODOT = "4.4.1"
GODOT_PRESETS = {"arm64": "Linux ARM64", "amd64": "Linux x86_64"}
EXEC_NOTE = ('Set "exec" in couchmix.json to the program that starts the game, '
             'like ["bin/game"] (use a Linux executable for the target architecture or a #! script).')

HEADER = """\
# Publishes this game for Couchmix when you push a version tag:
#   couchmix release v0.1.0   (or: git tag {prefix}v0.1.0 && git push origin {prefix}v0.1.0)
# A version with a dash, like v0.2.0-beta.1, publishes a pre-release, which
# players get only when they opt in to pre-releases.
name: Release
on:
  push:
    tags: ['{prefix}v*']
permissions:
  contents: write
"""
CHECKOUT = """\
      - uses: actions/checkout@v4
        with:
          persist-credentials: false
"""


@dataclass
class Plan:
    template: str
    workflow: str
    exec: list | None
    notes: list = field(default_factory=list)
    title: str | None = None  # the engine project's own name for the game
    entry: str | None = None  # relative HTML path for a web game

    @property
    def label(self):
        return LABELS[self.template]


def _read(path, limit=1 << 20):
    try:
        with open(path, "rb") as stream:
            return stream.read(limit).decode("utf-8", "replace")
    except OSError:
        return ""


def safe_name(value, fallback):
    """A program name that's safe in a path, YAML and a shell word."""
    return value if isinstance(value, str) and NAME.fullmatch(value) else fallback


def _object(path):
    try:
        data = json.loads(_read(path))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def yaml_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def detect(root, entry=None):
    """The project's kind, by the first build file found."""
    root = Path(root)
    if entry and "entry" in entry:
        return "web"
    checks = (
        ("starter", ("build.py",)),
        ("cmake", ("CMakeLists.txt",)),
        ("make", ("Makefile", "GNUmakefile", "makefile")),
        ("rust", ("Cargo.toml",)),
        ("go", ("go.mod",)),
        ("zig", ("build.zig",)),
        ("godot", ("project.godot",)),
        ("defold", ("game.project",)),
    )
    for template, names in checks:
        if any((root / name).is_file() for name in names):
            return template
    if any(root.glob("*.csproj")):
        return "dotnet"
    if not entry and any((root / name).is_file() for name in ("index.html", "package.json")):
        return "web"
    return "generic"


# ── names ──

def cmake_name(root):
    text = re.sub(r"#[^\n]*", "", _read(root / "CMakeLists.txt"))
    for match in re.finditer(r"add_executable\s*\(\s*([^\s)]+)", text, re.I):
        if "$" not in match[1] and match[1].upper() not in ("IMPORTED", "ALIAS"):
            return match[1]
    return None


def make_name(root):
    for name in ("GNUmakefile", "Makefile", "makefile"):
        text = _read(root / name)
        if text:
            break
    for var in ("TARGET", "PROGRAM", "PROG", "BIN", "BINARY", "EXE", "EXECUTABLE", "NAME", "OUT", "APP"):
        match = re.search(rf"^\s*{var}\s*[:?+]?=\s*([^\s#$()]+)\s*(?:#.*)?$", text, re.M)
        if match:
            return match[1].rsplit("/", 1)[-1]
    return None


def cargo_name(root):
    if tomllib is None:
        match = re.search(r'^\s*name\s*=\s*"([^"]+)"', _read(root / "Cargo.toml"), re.M)
        return match[1] if match else None
    try:
        data = tomllib.loads(_read(root / "Cargo.toml"))
    except (tomllib.TOMLDecodeError, ValueError):
        return None
    bins = data.get("bin")
    if isinstance(bins, list) and bins and isinstance(bins[0], dict) and isinstance(bins[0].get("name"), str):
        return bins[0]["name"]
    package = data.get("package")
    return package.get("name") if isinstance(package, dict) and isinstance(package.get("name"), str) else None


def go_target(root):
    """(main package path, program name)."""
    def main_package(folder):
        return any(re.search(r"^package\s+main\b", _read(path, 64 << 10), re.M)
                   for path in folder.glob("*.go") if not path.name.endswith("_test.go"))

    match = re.search(r"^\s*module\s+(\S+)", _read(root / "go.mod"), re.M)
    module = match[1].strip('"') if match else ""
    parts = [p for p in module.split("/") if p]
    if len(parts) > 1 and re.fullmatch(r"v[0-9]+", parts[-1]):
        parts.pop()
    if main_package(root):
        return ".", parts[-1] if parts else None
    cmd = root / "cmd"
    if cmd.is_dir():
        # The folder name goes into a shell command line unquoted.
        for folder in sorted(p for p in cmd.iterdir() if p.is_dir() and NAME.fullmatch(p.name)):
            if main_package(folder):
                return f"./cmd/{folder.name}", folder.name
    return ".", parts[-1] if parts else None


def zig_name(root):
    match = re.search(r'\.name\s*=\s*"([^"]+)"', _read(root / "build.zig"))
    return match[1] if match else None


def godot_project(root):
    """(config/name, the x.y version from config/features), each or None."""
    text = _read(root / "project.godot")
    name = re.search(r'^\s*config/name\s*=\s*"((?:[^"\\]|\\.)*)"', text, re.M)
    features = re.search(r'^\s*config/features\s*=\s*PackedStringArray\(([^)]*)\)', text, re.M)
    version = None
    if features:
        version = next((v for v in re.findall(r'"([0-9]+\.[0-9]+(?:\.[0-9]+)?)"', features[1])), None)
    return (name[1].strip() or None) if name else None, version


def godot_presets(root):
    """Map each Linux target to its first matching export preset."""
    text = _read(root / "export_presets.cfg")
    sections, current = {}, None
    for line in text.splitlines():
        header = re.fullmatch(r"\s*\[(preset\.[0-9]+)(\.options)?\]\s*", line)
        if header:
            current = sections.setdefault(header[1], {})
            continue
        pair = re.fullmatch(r'\s*([A-Za-z0-9_/.]+)\s*=\s*"((?:[^"\\]|\\.)*)"\s*', line)
        if pair and current is not None:
            current[pair[1]] = pair[2]
    found = {}
    for preset in sections.values():
        if not preset.get("platform", "").startswith("Linux") or not preset.get("name"):
            continue
        arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}.get(
            preset.get("binary_format/architecture", "x86_64"))
        if arch:
            found.setdefault(arch, preset["name"])
    return found


def godot_version(version):
    """The Godot release to download: x.y from config/features means its
    first release, x.y.0, which Godot names x.y."""
    if not version:
        return DEFAULT_GODOT
    return version[:-2] if version.endswith(".0") and version.count(".") == 2 else version


def defold_title(root):
    match = re.search(r"^\s*title\s*=\s*(.+?)\s*$", _read(root / "game.project"), re.M)
    return match[1] if match else None


def dotnet_project(root):
    """(csproj file name, program name, SDK version like 8.0.x)."""
    projects = sorted(root.glob("*.csproj"))
    chosen = next((p for p in projects if re.search(r"<OutputType>\s*(?:Win)?Exe\s*</OutputType>",
                                                     _read(p), re.I)), projects[0] if projects else None)
    if chosen is None:
        return None, None, "8.0.x"
    text = _read(chosen)
    assembly = re.search(r"<AssemblyName>\s*([^<\s]+)\s*</AssemblyName>", text)
    framework = re.search(r"<TargetFrameworks?>\s*net([0-9]+)\.([0-9]+)", text)
    sdk = f"{framework[1]}.{framework[2]}.x" if framework and int(framework[1]) >= 5 else "8.0.x"
    return chosen.name, assembly[1] if assembly else chosen.stem, sdk


# ── workflows ──

def block(text, indent):
    pad = " " * indent
    return "".join(pad + line if line.strip() else "\n" for line in text.strip("\n").splitlines(True)) + "\n"


def render_job(steps, *, slug, subdir, container=None, env=None, directory="dist", comment=None, web=False):
    header = HEADER.format(prefix=f"{slug}/" if subdir else "")
    out = header + "jobs:\n  release:\n"
    if subdir:
        out += f"    defaults:\n      run:\n        working-directory: {yaml_quote(subdir)}\n"
    if comment:
        out += block(comment, 4)
    if web:
        arch = "web"
        out += "    runs-on: ubuntu-24.04\n"
    else:
        arch = "${{ matrix.arch }}"
        out += """    strategy:
      fail-fast: false
      matrix:
        include:
          - {arch: arm64, runner: ubuntu-24.04-arm, page_size: 16384}
          - {arch: amd64, runner: ubuntu-24.04, page_size: 4096}
    runs-on: ${{ matrix.runner }}
"""

        if container:
            out += f"    container: {container}\n"
        out += "    env:\n      COUCHMIX_ARCH: ${{ matrix.arch }}\n"
        out += "".join(f"      {k}: {yaml_quote(v)}\n" for k, v in (env or {}).items())
    out += "    steps:\n" + CHECKOUT + steps
    out += f"      - uses: {ACTION}\n"
    out += f"        with:\n          arch: {arch}\n"
    if subdir:
        out += f"          game: {yaml_quote(slug)}\n"
        # An action resolves its input from the checkout, regardless of defaults.run.
        directory = yaml_quote((Path(subdir) / directory).as_posix())
    if directory != ".":
        out += f"          dir: {directory}\n"
    return out


def run_step(name, script, env=None):
    out = f"      - name: {name}\n"
    if env:
        out += "        env:\n" + "".join(f"          {k}: {yaml_quote(v)}\n" for k, v in env.items())
    return out + "        run: |\n" + block(script, 10)


def stage(program, where, name):
    """Shell that copies the built program to dist/bin/name, and assets/."""
    prune = " -path ./dist -prune -o" if where == "." else ""
    return f"""\
program=$(find {where}{prune} -type f -name '{program}' -perm -u+x -print -quit)
if [ -z "$program" ]; then echo "::error::The build made no program called {program}"; exit 1; fi
install -D -m 755 "$program" dist/bin/{name}
if [ -d assets ]; then cp -R assets dist/; fi
"""


def prebuilt_program(root):
    """Seed exec during init from a single prebuilt program, if present."""
    programs = []
    for folder in (root, root / "bin"):
        if not folder.is_dir() or folder.is_symlink():
            continue
        for path in folder.iterdir():
            if (path.is_symlink() or not path.is_file() or path.name.startswith(".")
                    or path.name.endswith(".so") or ".so." in path.name):
                continue
            with path.open("rb") as stream:
                magic = stream.read(4)
            if magic == b"\x7fELF" or magic.startswith(b"#!"):
                programs.append(path.relative_to(root).as_posix())
    return programs[0] if len(programs) == 1 else None


def plan(root, template, *, slug, subdir=None, build=None, entry=None):
    """The release workflow and explicit launch target for this project."""
    root = Path(root)
    notes = []
    job = partial(render_job, slug=slug, subdir=subdir)

    def sdk_job(script, directory="dist", comment=None):
        return job(run_step("Build", script), container=SDK, directory=directory, comment=comment)

    if template == "web":
        html = (entry or {}).get("entry", "index.html")
        scripts = _object(root / "package.json").get("scripts")
        npm_build = isinstance(scripts, dict) and scripts.get("build")
        steps = ""
        if npm_build:
            install = "npm ci" if (root / "package-lock.json").is_file() else "npm install"
            steps += run_step("Install dependencies", install)
        if build or npm_build:
            steps += run_step("Build", build or "npm run build")
        if npm_build:
            notes.append(f"Check that the web build writes dist/{html}. If needed, change dir in the release workflow.")
        elif not (root / html).is_file():
            notes.append(f'Add {html} or set "entry" in couchmix.json to the HTML file that starts the game.')
        workflow = job(steps, web=True, directory="dist" if npm_build else ".")
        return Plan(template, workflow, None, notes, entry=html)
    if template == "starter":
        starter = "--with" in _read(root / "build.py") and "native" in _read(root / "build.py")
        command = "python3 build.py --force --with native" if starter else "python3 build.py"
        if not starter:
            notes.append(EXEC_NOTE)
        return Plan(template, sdk_job(command, "."), ["bin/game"], notes)
    if template == "cmake":
        name = safe_name(cmake_name(root), slug)
        script = f"""\
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release \\
  -DCMAKE_EXE_LINKER_FLAGS="{PAGES}" \\
  -DCMAKE_SHARED_LINKER_FLAGS="{PAGES}"
cmake --build build --parallel
""" + stage(name, "build", name)
        return Plan(template, sdk_job(script), [f"bin/{name}"], notes)
    if template == "make":
        found = make_name(root)
        name = safe_name(found, slug)
        script = f"""\
# The ARM64 release supports 16 KiB pages. A Makefile that resets LDFLAGS
# can drop this flag; couchmix release checks every load segment.
export LDFLAGS="{PAGES} ${{LDFLAGS:-}}"
make -j"$(nproc)"
""" + stage(name, ".", name)
        comment = None
        if found != name or not found:
            comment = (f"# Couchmix guessed the Makefile builds a program called {name}.\n"
                       f"# If it's called something else, change {name} below and in couchmix.json.")
            notes.append(f"Check the program name ({name}) in the release workflow and couchmix.json.")
        return Plan(template, sdk_job(script, comment=comment), [f"bin/{name}"], notes)
    if template == "rust":
        name = safe_name(cargo_name(root), slug)
        locked = " --locked" if (root / "Cargo.lock").is_file() else ""
        steps = run_step("Install Rust", """\
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal
echo "$HOME/.cargo/bin" >> "$GITHUB_PATH"
""") + run_step("Build", f"""\
cargo build --release{locked}
install -D -m 755 target/release/{name} dist/bin/{name}
if [ -d assets ]; then cp -R assets dist/; fi
""", {"RUSTFLAGS": f"-C link-arg={PAGES}"})
        return Plan(template, job(steps, container=SDK), [f"bin/{name}"], notes)
    if template == "go":
        target, found = go_target(root)
        name = safe_name(found, slug)
        mod = yaml_quote(f"{subdir}/go.mod") if subdir else "go.mod"
        steps = (f"      - uses: actions/setup-go@v5\n        with:\n          go-version-file: {mod}\n"
                 + run_step("Build", f"""\
mkdir -p dist/bin
go build -trimpath -ldflags='-extldflags={PAGES}' -o dist/bin/{name} {target}
if [ -d assets ]; then cp -R assets dist/; fi
""", {"CGO_ENABLED": "1", "CGO_LDFLAGS": PAGES}))
        return Plan(template, job(steps, container=SDK), [f"bin/{name}"], notes)
    if template == "zig":
        found = zig_name(root)
        name = safe_name(found, None)
        steps = "      - uses: mlugg/setup-zig@v2\n" + run_step("Build", """\
# Specify a generic CPU for each native Linux runner.
zig build -Dtarget="$(uname -m)-linux-gnu" -Doptimize=ReleaseFast --prefix dist
if [ -d assets ] && [ ! -e dist/assets ]; then cp -R assets dist/; fi
""")
        if not name:
            notes.append(EXEC_NOTE)
        return Plan(template, job(steps, container=SDK), [f"bin/{name or slug}"], notes)
    if template == "godot":
        from kit.new import slug as to_slug
        game, version = godot_project(root)
        name = safe_name(to_slug(game) if game else slug, slug)
        presets = godot_presets(root)
        for arch, default in GODOT_PRESETS.items():
            if arch not in presets:
                name_hint = "arm64" if arch == "arm64" else "x86_64"
                notes.append(f'In Godot, add a Linux export preset with Architecture {name_hint}, '
                             f'name it "{default}", and commit export_presets.cfg.')
                presets[arch] = default
        release = godot_version(version)
        steps = run_step("Install Godot and its export templates", """\
base="https://github.com/godotengine/godot/releases/download/${GODOT_VERSION}-stable"
machine=$COUCHMIX_ARCH
if [ "$machine" = amd64 ]; then machine=x86_64; fi
editor="Godot_v${GODOT_VERSION}-stable_linux.$machine"
curl -fsSLo "$RUNNER_TEMP/godot.zip" "$base/$editor.zip"
curl -fsSLo "$RUNNER_TEMP/templates.tpz" "$base/Godot_v${GODOT_VERSION}-stable_export_templates.tpz"
unzip -q "$RUNNER_TEMP/godot.zip" -d "$RUNNER_TEMP/godot"
unzip -q "$RUNNER_TEMP/templates.tpz" -d "$RUNNER_TEMP/templates"
dest="$HOME/.local/share/godot/export_templates/${GODOT_VERSION}.stable"
mkdir -p "$dest"
mv "$RUNNER_TEMP"/templates/templates/* "$dest"/
echo "GODOT=$RUNNER_TEMP/godot/$editor" >> "$GITHUB_ENV"
""") + run_step("Export for the console", f"""\
# Imports the project's resources first, as the editor does on opening it.
timeout 600 "$GODOT" --headless --path . --editor --quit || true
mkdir -p dist/bin
EXPORT_PRESET=$PRESET_ARM64
if [ "$COUCHMIX_ARCH" = amd64 ]; then EXPORT_PRESET=$PRESET_AMD64; fi
"$GODOT" --headless --path . --export-release "$EXPORT_PRESET" dist/bin/{name}
test -x dist/bin/{name}
""")
        env = {"GODOT_VERSION": release, "PRESET_ARM64": presets["arm64"], "PRESET_AMD64": presets["amd64"]}
        workflow = job(steps, env=env)
        return Plan(template, workflow, [f"bin/{name}"], notes, game)
    if template == "defold":
        steps = """\
      - uses: actions/setup-java@v4
        with:
          distribution: temurin
          java-version: '21'
""" + run_step("Bundle for the console", """\
sha1=$(curl -fsSL https://d.defold.com/stable/info.json | python3 -c 'import json, sys; print(json.load(sys.stdin)["sha1"])')
curl -fsSLo "$RUNNER_TEMP/bob.jar" "https://d.defold.com/archive/stable/$sha1/bob/bob.jar"
machine=$COUCHMIX_ARCH
if [ "$machine" = amd64 ]; then machine=x86_64; fi
java -jar "$RUNNER_TEMP/bob.jar" --platform "$machine-linux" --variant release --archive \\
  --bundle-output "$RUNNER_TEMP/bundle" resolve distclean build bundle
game=$(find "$RUNNER_TEMP/bundle" -name game.projectc -print -quit)
if [ -z "$game" ]; then echo "::error::Defold made no $machine-linux bundle"; exit 1; fi
mkdir -p dist
cp -R "$(dirname "$game")"/. dist/
program=$(find dist -maxdepth 1 -type f -perm -u+x ! -name '*.so*' -print -quit)
test -n "$program"
if [ "$program" != dist/game ]; then mv "$program" dist/game; fi
""")
        return Plan(template, job(steps), ["game"], notes, defold_title(root))
    if template == "dotnet":
        project, found, sdk = dotnet_project(root)
        name = safe_name(found, slug)
        # With no project named, dotnet publishes the folder's only project.
        what = f" {project}" if project and NAME.fullmatch(project) else ""
        steps = f"""\
      - uses: actions/setup-dotnet@v4
        with:
          dotnet-version: '{sdk}'
""" + run_step("Publish for the console", f"""\
rid=linux-arm64
if [ "$COUCHMIX_ARCH" = amd64 ]; then rid=linux-x64; fi
dotnet publish{what} -c Release -r "$rid" --self-contained true -o dist/bin
test -x dist/bin/{name}
""")
        return Plan(template, job(steps), [f"bin/{name}"], notes)
    # generic
    if build:
        workflow = sdk_job(build, ".", comment="# Runs couchmix-dev.json's build in the Couchmix SDK container, then "
                                               "releases the project folder\n# as couchmix dev syncs it "
                                               "(files your .gitignore lists are left out).")
    else:
        workflow = job("", directory=".")
    program = prebuilt_program(root)
    if not program:
        notes.append(EXEC_NOTE)
    return Plan(template, workflow, [program or "bin/game"], notes)


@dataclass
class Layout:
    repo: Path
    subdir: str | None
    slug: str
    games: dict
    metadata: dict

    @property
    def workflow(self):
        return WORKFLOW.with_name(f"release-{self.slug}.yml") if self.subdir else WORKFLOW

    def merged(self, entry):
        if self.subdir:
            entry["path"] = self.subdir
        games = {**self.games, self.slug: entry}
        data = catalog.encode(games, metadata=self.metadata, pretty=True)
        if len(data) > manifest.MANIFEST_MAX:
            data = catalog.encode(games, metadata=self.metadata)
        try:
            manifest.games(data)
        except manifest.Refused as error:
            raise Fail(f"Can't write couchmix.json: {error}") from error
        return data.decode("utf-8")


def layout(root, *, force=False):
    from kit.new import slug
    repo = catalog.git_root(root) or root
    subdir = root.relative_to(repo).as_posix() if root != repo else None
    if subdir and ("${{" in subdir or not subdir.isprintable() or not manifest.path_inside(subdir)):
        raise Fail("Choose a portable game folder name without GitHub Actions expressions.")
    metadata = {"$schema": MANIFEST_SCHEMA}
    games = {}
    if (repo / "couchmix.json").exists():
        games = catalog.read(repo, replace_flat=force, metadata=metadata)
    matches = [name for name, entry in games.items() if entry.get("path", ".") == (subdir or ".")]
    name = matches[0] if len(matches) == 1 else slug(root.name)
    if subdir and (".." in name or name.endswith(".lock")):
        if name in games:
            raise Fail(f"Game key {name!r} cannot be a Git tag prefix. Use a shared v… release or rename the key.")
        name = re.sub(r"\.{2,}", "-", name)
        if name.endswith(".lock"):
            name = name[:-5] + "-lock"
    if name in games and name not in matches:
        raise Fail(f"Game {name!r} already names a different folder in couchmix.json.")
    if len(matches) > 1 and name not in matches:
        raise Fail(f"Multiple games use this folder ({', '.join(matches)}). Edit couchmix.json directly.")
    return Layout(repo, subdir, name, games, metadata)


def write(path, text, force):
    """Write text at path unless it's there (or force): whether it was written."""
    path = Path(path)
    if path.exists() and not force:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{secrets.token_hex(12)}.tmp")
    try:
        with temp.open("x", encoding="utf-8", newline="\n") as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())
        if force:
            os.replace(temp, path)
        else:
            # A creator may have added a workflow since the preview. Link
            # the complete file into place only if the name is still free.
            try:
                os.link(temp, path)
            except FileExistsError:
                return False
            except OSError as error:
                if error.errno not in (errno.EPERM, errno.ENOTSUP, errno.ENOSYS, errno.EACCES):
                    raise
                # FAT and some shared filesystems have no hard links.
                # Preserve the exclusive create even on these volumes.
                try:
                    with path.open("xb") as out:
                        out.write(temp.read_bytes())
                        out.flush()
                        os.fsync(out.fileno())
                except FileExistsError:
                    return False
    finally:
        temp.unlink(missing_ok=True)
    return True
