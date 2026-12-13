"""Cache the web runtime requested by the paired console for Local Dev."""
import hashlib
import http.client
import os
import re
import tempfile
from pathlib import Path

from cli_common import Fail, say
from .artifacts import _release_stream, cache_root


def bundle(pin, arch, tick=None):
    # Pin data comes across SSH. Restrict all URL components and local names.
    tag, digest, size = pin.get("release"), pin.get("sha256"), pin.get("size")
    asset = f"couchmix-web-runtime-{arch}.tar.zst"
    if (arch not in ("arm64", "amd64") or pin.get("asset") != asset
            or not isinstance(tag, str) or not re.fullmatch(r"web-runtime-v[0-9]+", tag)
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or type(size) is not int or not 0 < size <= 512 << 20):
        raise Fail("The console didn't provide a valid web runtime pin. Update Couchmix and retry.")
    dest = cache_root() / "runtimes" / "web" / digest / asset
    url = f"https://github.com/couchmix/couchmix/releases/download/{tag}/{asset}"
    try:
        if dest.is_file() and not dest.is_symlink() and dest.stat().st_size == size:
            with dest.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() == digest:
                    return dest
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        say(f"Downloading the console's web runtime ({tag}, {arch})…")
        with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
            path = Path(tmp) / asset
            sha = hashlib.sha256()
            with path.open("xb") as out, _release_stream(url) as src:
                while chunk := src.read(1 << 20):
                    if out.tell() + len(chunk) > size:
                        raise Fail("The web runtime exceeds the console's pinned size.")
                    out.write(chunk)
                    sha.update(chunk)
                    if tick:
                        tick()
                if out.tell() != size or sha.hexdigest() != digest:
                    raise Fail("The web runtime doesn't match the console's pinned SHA-256 and size.")
                out.flush()
                os.fsync(out.fileno())
            os.replace(path, dest)
        return dest
    except (OSError, http.client.HTTPException) as exc:
        raise Fail(f"Couldn't cache {tag} for {arch}. Connect this computer to the internet and retry. {exc}") from exc
