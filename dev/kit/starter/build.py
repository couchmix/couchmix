#!/usr/bin/env python3
"""Build src/*.c for a Couchmix console with SDL3.

couchmix dev sets COUCHMIX_ARCH from the paired console. Use --arch arm64 or
--arch amd64 to select it yourself. The build tries a native Linux toolchain,
a matching cross compiler, then Docker or Podman with ghcr.io/couchmix/sdk:v1.
If the SDK is unavailable it can build a smaller Debian SDL3 image.

bin/game includes an ARM64 build. A matching source and architecture stamp
lets you play without installing a compiler. Use --force to rebuild it,
--with to select a toolchain, or --desktop to build and play on this computer.
"""
import argparse
import hashlib
import io
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
PROGRAM = ROOT / "bin" / "game"
STAMP = ROOT / ".build-stamp"
DESKTOP = ROOT / "build" / "desktop" / ("game.exe" if os.name == "nt" else "game")

# Debug information and frame pointers: a crash shows where in src/ it was.
# 16 KiB pages are what the Pi 5's kernel needs.
CFLAGS = ["-O2", "-g", "-Wall", "-Wextra",
          "-fno-omit-frame-pointer", "-mno-omit-leaf-frame-pointer", "-Isrc"]
TRIPLE = {"arm64": "aarch64-linux-gnu", "amd64": "x86_64-linux-gnu"}
ARCH_NAMES = {"arm64": "arm64", "aarch64": "arm64", "amd64": "amd64", "x86_64": "amd64", "x64": "amd64"}
ALIGN = {"arm64": 16384, "amd64": 4096}
MACHINE = {"arm64": 183, "amd64": 62}
LIBS = ["-lm"]

# The Couchmix SDK: the console's libraries and both toolchains, native
# for the host CPU, with a cross compiler for the other console CPU.
SDK_IMAGE = "ghcr.io/couchmix/sdk:v1"
PULL_TIMEOUT = 1800  # seconds: it's big, and a stalled pull mustn't hang a build
# A failed pull isn't tried again for a day while the small image is here.
PULL_RETRY = 24 * 3600
# The small image made when the SDK can't be pulled: the same choice of
# compiler, SDL3 only. The APT option lets it build in rootless containers too.
DOCKERFILE = """\
FROM docker.io/library/debian:trixie-slim
RUN set -eu; apt="apt-get -o APT::Sandbox::User=root"; \\
    pkgs="gcc libc6-dev libsdl3-dev pkgconf"; \\
    case "$(dpkg --print-architecture)" in \\
        amd64) cross=arm64; cc=gcc-aarch64-linux-gnu ;; \\
        arm64) cross=amd64; cc=gcc-x86-64-linux-gnu ;; \\
        *) exit 1 ;; \\
    esac; \\
    dpkg --add-architecture "$cross"; pkgs="$pkgs $cc libsdl3-dev:$cross"; \\
    $apt update; $apt install -y --no-install-recommends $pkgs; rm -rf /var/lib/apt/lists/*
"""
# In the container: the sources come in on stdin as a tar, the program goes
# out on stdout, and the compiler talks on stderr.
CONTAINER_SCRIPT = """\
set -e
mkdir /tmp/w && cd /tmp/w && tar xf -
if [ "$(dpkg --print-architecture)" = "$COUCHMIX_ARCH" ]; then
    cc=gcc
else
    case "$COUCHMIX_ARCH" in
        arm64) triple=aarch64-linux-gnu ;;
        amd64) triple=x86_64-linux-gnu ;;
        *) exit 1 ;;
    esac
    cc=$triple-gcc
    export PKG_CONFIG_LIBDIR=/usr/lib/$triple/pkgconfig:/usr/share/pkgconfig
fi
"$cc" "$@" $(pkg-config --cflags --libs sdl3) >&2
cat /tmp/game
"""


class Failed(Exception):
    pass


def sources():
    """The C sources and headers in src/, as paths relative to here."""
    return sorted(p.relative_to(ROOT).as_posix() for p in SRC.rglob("*")
                  if p.suffix in (".c", ".h") and p.is_file() and not p.name.startswith("."))


def ldflags(arch):
    return [f"-Wl,-z,max-page-size={ALIGN[arch]}"]


def fingerprint(arch):
    """What the program is built from: the sources and the flags. Line
    endings don't count, so a checkout that changes them needn't rebuild."""
    h = hashlib.sha256(repr((arch, CFLAGS, ldflags(arch), LIBS)).encode())
    for name in sources():
        data = (ROOT / name).read_bytes().replace(b"\r\n", b"\n")
        h.update(f"{name}\0{len(data)}\0".encode())
        h.update(data)
    return h.hexdigest()


def compile_args(output, ldflags):
    c_files = [name for name in sources() if name.endswith(".c")]
    return [*CFLAGS, *ldflags, "-o", output, *c_files]


def run(command, **options):
    try:
        return subprocess.run(command, cwd=ROOT, **options)
    except OSError as e:
        raise Failed(f"can't run {command[0]}: {e}") from None


def pkg_config(command, env=None):
    """SDL3's flags from this pkg-config, or None if it has no SDL3."""
    if not shutil.which(command[0]):
        return None
    r = run([*command, "--cflags", "--libs", "sdl3"], env=env, capture_output=True, text=True)
    return shlex.split(r.stdout) if r.returncode == 0 else None


def host_arch():
    return ARCH_NAMES.get(platform.machine().lower())


def native(arch):
    if platform.system() != "Linux" or host_arch() != arch:
        return None
    cc = os.environ.get("CC") or "cc"
    sdl = pkg_config(["pkg-config"])
    return compiler([cc], sdl, ldflags(arch)) if shutil.which(cc) and sdl is not None else None


def cross(arch):
    triple = TRIPLE[arch]
    cc = f"{triple}-gcc"
    if not shutil.which(cc):
        return None
    sdl = pkg_config([f"{triple}-pkg-config"])
    if sdl is None:
        libdir = os.environ.get("PKG_CONFIG_LIBDIR")
        if not libdir and platform.system() == "Linux":
            libdir = f"/usr/lib/{triple}/pkgconfig:/usr/share/pkgconfig"
        if libdir:
            sdl = pkg_config(["pkg-config"], dict(os.environ, PKG_CONFIG_LIBDIR=libdir))
    return compiler([cc], sdl, ldflags(arch)) if sdl is not None else None


def compiler(cc, sdl, ldflags):
    def build(out):
        command = [*cc, *compile_args(str(out), ldflags), *sdl, *LIBS]
        print(" ".join(command), flush=True)
        if run(command).returncode != 0:
            raise Failed("the compiler stopped")
    return build


def engine():
    """Podman or Docker, whichever is installed and running (a Mac's
    Podman needs its machine started, Docker its daemon)."""
    installed = [name for name in ("podman", "docker") if shutil.which(name)]
    for name in installed:
        try:
            if run([name, "version"], capture_output=True, timeout=30).returncode == 0:
                return name
        except subprocess.TimeoutExpired:
            pass
    return installed[0] if installed else None


def have_image(tool, image, arch, *, cross_amd64=False):
    fmt = "{{.Architecture}}"
    expected = arch
    if cross_amd64:
        # Older arm64 SDKs cached under the same v1 tag lack this compiler.
        fmt += ' {{index .Config.Labels "io.couchmix.sdk.cross-target"}}'
        expected += " amd64"
    result = run([tool, "image", "inspect", image, "--format", fmt],
                 capture_output=True, text=True)
    return result.returncode == 0 and result.stdout.strip() == expected


def pull_sdk(tool, arch, fallback, *, cross_amd64=False):
    """Pull the SDK image; False when it can't be had now (offline, say)."""
    marker = ROOT / "build" / f".sdk-pull-failed-{arch}"
    try:
        if time.time() - marker.stat().st_mtime < PULL_RETRY and have_image(tool, fallback, arch):
            return False
    except OSError:
        pass
    print(f"Pulling {SDK_IMAGE} with {tool} (just once)", flush=True)
    try:
        pulled = run([tool, "pull", "--platform", f"linux/{arch}", SDK_IMAGE], timeout=PULL_TIMEOUT).returncode == 0
    except subprocess.TimeoutExpired:
        pulled = False
    if pulled and (not cross_amd64 or have_image(tool, SDK_IMAGE, arch, cross_amd64=True)):
        marker.unlink(missing_ok=True)
        return True
    print(f"Using the local SDL3 build image because {SDK_IMAGE} lacks a matching toolchain or is unavailable", flush=True)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch()
    except OSError:
        pass
    return False


def build_image(tool, arch, *, cross_amd64=False):
    """The image to compile in: the SDK when it's here or can be pulled,
    else the small one, made from DOCKERFILE the first time."""
    sdk = f"couchmix-sdk:v1-{arch}"
    fallback = f"couchmix-sdl3-build:3-{arch}"
    if have_image(tool, sdk, arch, cross_amd64=cross_amd64):
        return sdk
    if (have_image(tool, SDK_IMAGE, arch, cross_amd64=cross_amd64)
            or pull_sdk(tool, arch, fallback, cross_amd64=cross_amd64)):
        if run([tool, "tag", SDK_IMAGE, sdk]).returncode != 0:
            raise Failed(f"{tool} could not tag the SDK image for {arch}")
        return sdk
    if not have_image(tool, fallback, arch):
        print(f"Making the {fallback} build image with {tool} (just once: a minute or two)", flush=True)
        with tempfile.TemporaryDirectory() as empty:
            r = run([tool, "build", "-t", fallback, "--platform", f"linux/{arch}", "-f", "-", empty], input=DOCKERFILE.encode())
        if r.returncode != 0:
            raise Failed(f"{tool} couldn't make the build image (is {tool} running?)")
    return fallback


def container(arch):
    tool = engine()
    if not tool:
        return None

    def build(out):
        image_arch = host_arch() or arch
        image = build_image(tool, image_arch, cross_amd64=(arch == "amd64" and image_arch == "arm64"))
        tar = io.BytesIO()
        with tarfile.open(fileobj=tar, mode="w") as archive:
            for name in sources():
                archive.add(ROOT / name, name, recursive=False)
        args = compile_args("/tmp/game", ldflags(arch))
        print(f"{tool} run {image}: {arch} {' '.join(args)}", flush=True)
        r = run([tool, "run", "--rm", "-i", "--platform", f"linux/{image_arch}", "-e", f"COUCHMIX_ARCH={arch}",
                 image, "sh", "-c", CONTAINER_SCRIPT, "sh", *args, *LIBS], input=tar.getvalue(), stdout=subprocess.PIPE)
        if r.returncode != 0 or not r.stdout.startswith(b"\x7fELF"):
            raise Failed(f"the build in {tool} failed (exit {r.returncode})")
        Path(out).write_bytes(r.stdout)
    return build


WAYS = {"native": native, "cross": cross, "container": container}


def desktop():
    """Build src/ for this computer and play it: what the game is like
    before it goes to the TV. Its exit status."""
    cc = os.environ.get("CC") or next((c for c in ("cc", "gcc", "clang") if shutil.which(c)), "cc")
    sdl = pkg_config(["pkg-config"])
    missing = []
    if not shutil.which(cc):
        missing.append("a C compiler (cc, or name one in CC)")
    if sdl is None:
        missing.append("SDL3's development files and pkg-config")
    if missing:
        raise Failed(f"Can't build for this computer: --desktop needs {' and '.join(missing)}.\n"
                     "  macOS: brew install sdl3 pkgconf (and xcode-select --install for the compiler)\n"
                     "  Debian or Ubuntu: sudo apt install gcc libsdl3-dev pkgconf\n"
                     "  Fedora: sudo dnf install gcc SDL3-devel pkgconf\n"
                     "  Windows: MSYS2's UCRT64 shell, then pacman -S mingw-w64-ucrt-x86_64-gcc\n"
                     "    mingw-w64-ucrt-x86_64-sdl3 mingw-w64-ucrt-x86_64-pkgconf\n"
                     "The game's console build (python3 build.py) doesn't need these.")
    # No 16 KiB page alignment: that's for the console's linker, and not
    # every computer's takes it.
    DESKTOP.parent.mkdir(parents=True, exist_ok=True)
    out = DESKTOP.relative_to(ROOT).as_posix()
    compiler([cc], sdl, ldflags=[])(out)
    print(f"Playing {out} (close its window to stop)", flush=True)
    return run([str(DESKTOP)]).returncode


def toolchain(arch, way=None):
    """(its name, a function that builds the program at a path), or
    (None, None) when there's no way to build here."""
    for name in [way] if way else WAYS:
        build = WAYS[name](arch)
        if build is not None:
            return name, build
    return None, None


def matches_arch(path, arch):
    try:
        with path.open("rb") as f:
            header = f.read(20)
    except OSError:
        return False
    return header.startswith(b"\x7fELF\x02\x01") and int.from_bytes(header[18:20], "little") == MACHINE[arch]


def export_itch(arch):
    """Export runtime files only. A demo needs its own build and assets."""
    edition = os.environ.get("COUCHMIX_EDITION")
    if not edition:
        return
    if edition != "full":
        raise Failed("Provide a separate demo exporter before enabling a demo.")
    folder = ROOT / "dist" / arch
    dest = folder / "full"
    if dest.resolve() != dest or PROGRAM.is_symlink():
        raise Failed("Refusing a linked export directory or executable.")
    folder.mkdir(parents=True, exist_ok=True)
    # Never clear a pre-existing creator-owned folder. Refuse stale assets
    # after a removal, so they cannot leak into a subsequent release.
    files = {"bin/game": PROGRAM}
    assets = ROOT / "assets"
    if assets.is_symlink():
        raise Failed("Use a regular assets directory.")
    if assets.exists():
        for path in assets.rglob("*"):
            if path.is_symlink():
                raise Failed("Use regular files in assets.")
            if path.is_file():
                files[path.relative_to(ROOT).as_posix()] = path
    for path in dest.rglob("*"):
        if (path.is_symlink() or (not path.is_dir() and
                (path.relative_to(dest).as_posix() not in files or path.stat().st_nlink != 1))):
            raise Failed(f"Clean unexpected or linked files from {dest} first.")
    for name, source in files.items():
        out = dest / name
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, out)
    print(f"Exported {len(files)} runtime files to dist/{arch}/full")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arch", type=str.lower, choices=(*ARCH_NAMES, "auto"), help="target architecture (default: COUCHMIX_ARCH or arm64)")
    parser.add_argument("--force", action="store_true", help="build even if src/ hasn't changed")
    parser.add_argument("--with", dest="way", choices=list(WAYS),
                        help="build this way, not the first that works")
    parser.add_argument("--desktop", action="store_true",
                        help="build for this computer into build/desktop/ and play it there")
    args = parser.parse_args()
    if args.desktop:
        try:
            return desktop()
        except Failed as e:
            print(e, file=sys.stderr)
            return 1
    target = (args.arch or "auto").lower()
    if target == "auto":
        target = os.environ.get("COUCHMIX_ARCH", "auto").lower()
    arch = "arm64" if target in ("auto", "") else ARCH_NAMES.get(target)
    if arch is None:
        parser.error(f"Unsupported COUCHMIX_ARCH: {target}")
    want = fingerprint(arch)
    try:
        have = STAMP.read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        have = None
    if not args.force and have == want and matches_arch(PROGRAM, arch):
        print(f"bin/game is up to date for {arch}")
        export_itch(arch)
        return 0
    temporary = PROGRAM.with_name(f".game.{os.getpid()}.new")
    try:
        name, build = toolchain(arch, args.way)
        if build is None:
            raise Failed(f"Can't build for {arch} here: this needs Docker or Podman, or a matching\n"
                         "Linux compiler with SDL3 (README.md says how). bin/game stays as it\n"
                         "was last built; changes in src/ need one of those to reach the TV.")
        print(f"Building bin/game for {arch} ({name})", flush=True)
        PROGRAM.parent.mkdir(parents=True, exist_ok=True)
        build(temporary)
        if not matches_arch(temporary, arch):
            raise Failed(f"The compiler did not produce a 64-bit Linux {arch} executable")
        os.chmod(temporary, 0o755)
        os.replace(temporary, PROGRAM)
    except Failed as e:
        print(e, file=sys.stderr)
        return 1
    finally:
        temporary.unlink(missing_ok=True)
    STAMP.write_text(want + "\n", encoding="ascii")
    print("Built bin/game")
    export_itch(arch)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, Failed) as error:
        sys.exit(str(error))
