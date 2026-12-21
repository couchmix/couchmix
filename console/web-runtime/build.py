#!/usr/bin/env python3
"""Stage a Linux web runtime in a new directory, without installing any libraries.

    python3 console/web-runtime/build.py arm64 /tmp/runtime --sdk podman --rootfs /path/to/arm64/rootfs --dist out

Without --sdk use installed Debian gcc and libsdl2-dev for the target. To
verify a foreign rootfs, put qemu-aarch64 or qemu-x86_64 on PATH.
"""
import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from runner import architecture, manifest

VERSION = "44.5.1"
ELECTRON = f"https://github.com/electron/electron/releases/download/v{VERSION}"
DEBIAN = "https://snapshot.debian.org/archive/debian/20261210T000000Z"
TRIPLE = {"amd64": "x86_64-linux-gnu", "arm64": "aarch64-linux-gnu"}
SDK = "ghcr.io/couchmix/sdk@sha256:dac65b624e895a198d61b55187dc175c59513de269bf4d9d04a806533c6c32f5"


def fetch(url, digest, cache):
    dest = cache / url.rsplit("/", 1)[1]

    def check(path):
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                raise SystemExit(f"SHA-256 mismatch for {path}")

    if dest.exists():
        check(dest)
        return dest
    with tempfile.TemporaryDirectory(dir=cache) as work:
        path = Path(work) / dest.name
        subprocess.run(["curl", "-fsSL", "--retry", "3", "--proto", "=https", url, "-o", path], check=True)
        check(path)
        path.replace(dest)
    return dest


def stage(arch, out, cache, work):
    # No bundled graphics stack, SwiftShader, sandbox helper or stock FFmpeg.
    # Electron's separate ffmpeg release is the non-proprietary codec build.
    cpu = "x64" if arch == "amd64" else arch
    lines = (HERE / "build-inputs.sha256").read_text().splitlines()
    pins = {path: sha for sha, path in map(str.split, lines)}
    for name in ("electron", "ffmpeg"):
        file = f"{name}-v{VERSION}-linux-{cpu}.zip"
        archive = fetch(f"{ELECTRON}/{file}", pins[file], cache)
        keep = ["libffmpeg.so"] if name == "ffmpeg" else [
            "electron", "chrome_crashpad_handler", "*.pak", "*.bin", "icudtl.dat", "version",
            "LICENSE", "LICENSES.chromium.html",
        ]
        subprocess.run(["unzip", "-q", archive, *keep, "-d", out], check=True)
    if (out / "version").read_text().strip() != VERSION:
        raise SystemExit("wrong Electron version")

    # Only the non-base packages are in the lock. Include NSS's dlopen
    # modules and their .chk data, even though ldd won't mention them.
    for file, digest in pins.items():
        if file.endswith(f"_{arch}.deb"):
            deb = fetch(f"{DEBIAN}/{file}", digest, cache)
            subprocess.run(["dpkg-deb", "-x", deb, work], check=True)
    lib = out / "lib"
    lib.mkdir()
    for file in (work / "usr/lib" / TRIPLE[arch]).iterdir():
        if file.suffix == ".chk":
            shutil.copyfile(file, lib / file.name)
        elif ".so" in file.name and file.is_file() and not file.is_symlink():
            info = subprocess.check_output(["readelf", "-dW", file], text=True, env={"LC_ALL": "C"})
            soname = re.search(r"\(SONAME\).*\[([^/]+)\]", info)[1]
            shutil.copyfile(file, lib / soname)

    with (out / "LICENSES.txt").open("wb") as notes:
        notes.write(b"See LICENSE and LICENSES.chromium.html for Electron and Chromium.\n")
        notes.write(b"\nCouchmix\n" + (HERE.parents[1] / "LICENSE").read_bytes())
        for notice in sorted(work.glob("usr/share/doc/*/copyright")):
            notes.write(f"\n{notice.parent.name}\n".encode() + notice.read_bytes())
    # Ship a packaged application. Electron's default app would interpret a
    # positional argument as a URL or path to open.
    shutil.copy(HERE / "couchmix-web", out)
    app = out / "resources/app"
    app.mkdir(parents=True)
    (app / "package.json").write_text('{"name":"couchmix-game","version":"1.0.0","main":"main.cjs"}\n')
    for file in ("main.cjs", "server.cjs", "preload.cjs", "pads.cjs", "session.cjs", "storage.cjs", "prepare.cjs", "hardware.cjs"):
        shutil.copy(HERE / file, app)


def build_pads(arch, out, sdk):
    flags = ["-O2", "-Wall", "-Wextra", f"-Wl,-z,max-page-size={architecture.PROFILES[arch].page_size}"]
    compiler = [TRIPLE[arch] + "-gcc", *flags, "-x", "c", "-", "-lSDL2"]
    source = (HERE / "pads.c").read_bytes()
    if sdk:
        # Send only the C source into the SDK. No bind mounts or network.
        cmd = [sdk, "run", "--rm", "-i", "--network=none", SDK,
               "sh", "-ec", '"$@" -o /tmp/pads && cat /tmp/pads', "sh", *compiler]
        out.write_bytes(subprocess.check_output(cmd, input=source))
        out.chmod(0o755)
    else:
        subprocess.run([*compiler, "-o", out], input=source, check=True)


def verify(arch, out, root):
    # Chromium's canPlayType reports its compile-time capabilities, even
    # after replacing libffmpeg. Check the decoders in the actual library.
    if arch == architecture.host_arch():
        decoder = ctypes.CDLL(out / "libffmpeg.so").avcodec_find_decoder_by_name
        decoder.argtypes = [ctypes.c_char_p]
        decoder.restype = ctypes.c_void_p
        if decoder(b"h264") or decoder(b"aac") or not decoder(b"libopus"):
            raise SystemExit("unexpected FFmpeg decoder set")
    # The target loader's --list is the same dependency resolution ldd uses.
    # Reject accidental fallback to the builder's /usr/lib if a DSO is absent.
    if root:
        base = root / "usr/lib" / TRIPLE[arch]
        loader = base / Path(architecture.PROFILES[arch].interp).name
        prefix = [] if arch == architecture.host_arch() else ["qemu-" + TRIPLE[arch].split("-")[0]]
    for file in sorted(out.rglob("*")):
        if not file.is_file():
            continue
        with file.open("rb") as f:
            if f.read(4) != b"\x7fELF":
                continue
            manifest.elf_info(lambda pos, n: os.pread(f.fileno(), n, pos), file.stat().st_size,
                              file.name, arch=arch)
        if root:
            if (base / file.name).exists():
                raise SystemExit(f"bundle overrides base library {file.name}")
            # libpulse has an absolute RUNPATH. Resolve it in the extracted image.
            libs = subprocess.check_output([*prefix, loader, "--inhibit-cache", "--library-path",
                                            f"{out}/lib:{base}:{base}/pulseaudio", "--list", file], text=True,
                                           env={"PATH": os.environ["PATH"], "LC_ALL": "C"})
            for line in libs.splitlines():
                if "=>" not in line:
                    continue
                name = line.partition("=>")[2].rpartition(" (0x")[0].strip()
                if not name or not Path(name).is_absolute():
                    raise SystemExit(f"{file} has an unresolved dependency: {line.strip()}")
                path = Path(name).resolve(strict=True)
                if not (path.is_relative_to(out) or path.is_relative_to(root)):
                    raise SystemExit(f"{file} loads {path} from outside the target image")


def package(arch, runtime, dist):
    """Emit only regular files, with fixed ownership, order, modes and time."""
    dist.mkdir(parents=True, exist_ok=True)
    archive = dist / f"couchmix-web-runtime-{arch}.tar.zst"
    total = 0
    with tempfile.TemporaryDirectory(dir=dist) as tmp:
        tar = Path(tmp) / "runtime.tar"
        with tarfile.open(tar, "w", format=tarfile.USTAR_FORMAT) as output:
            for path in sorted(runtime.rglob("*")):
                if path.is_symlink():
                    raise ValueError(f"Unexpected link in bundle: {path}")
                if path.is_dir():
                    continue
                entry = tarfile.TarInfo(path.relative_to(runtime).as_posix())
                entry.size = path.stat().st_size
                entry.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                total += entry.size
                with path.open("rb") as f:
                    output.addfile(entry, f)
        packed = Path(tmp) / archive.name
        subprocess.run(["zstd", "--single-thread", "-10", "-q", tar, "-o", packed], check=True)
        packed.replace(archive)
    with archive.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return {"asset": archive.name, "sha256": digest, "size": archive.stat().st_size, "unpacked_size": total}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arch", choices=TRIPLE)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/couchmix/web-runtime")
    parser.add_argument("--sdk", choices=("podman", "docker"))
    parser.add_argument("--rootfs", type=Path, help="also verify dependency closure against this extracted base")
    parser.add_argument("--dist", type=Path, help="directory for a verified .tar.zst (requires --rootfs)")
    args = parser.parse_args()
    if args.dist and not args.rootfs:
        parser.error("--dist requires --rootfs")
    args.cache.mkdir(parents=True, exist_ok=True)
    out = args.output.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        parser.error(f"{out} already exists")
    with tempfile.TemporaryDirectory(dir=out.parent) as work:
        runtime = Path(work) / "runtime"
        stage(args.arch, runtime, args.cache, Path(work) / "packages")
        build_pads(args.arch, runtime / "resources/app/pads", args.sdk)
        for path in [runtime, *runtime.rglob("*")]:
            executable = path.name in {"electron", "chrome_crashpad_handler", "couchmix-web", "pads"}
            path.chmod(0o755 if executable or path.is_dir() else 0o644)
        verify(args.arch, runtime, args.rootfs.resolve() if args.rootfs else None)
        runtime.rename(out)
    print(f"Staged {args.arch} Electron {VERSION} in {out}")
    if args.dist:
        print(json.dumps({args.arch: package(args.arch, out, args.dist)}))


if __name__ == "__main__":
    main()
