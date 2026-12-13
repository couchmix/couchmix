"""GitHub source shared by the kit builder and its installer templates."""
from pathlib import Path
import re
import shlex
import zipfile

DEFAULT_REPOSITORY = "couchmix/couchmix"
INSTALLERS = ("install.sh", "install.ps1")


def repository_name(value):
    if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+", value)
            or value.partition("/")[2] in (".", "..")):
        raise ValueError("release repository must be a GitHub OWNER/REPO")
    return value


def installer_bytes(name, tag, digest, repository):
    template = Path(__file__).with_name(name).read_text(encoding="utf-8")
    return (template.replace("@COUCHMIX_TAG@", tag)
            .replace("@COUCHMIX_SHA256@", digest)
            .replace("@COUCHMIX_REPOSITORY@", repository_name(repository))).encode("utf-8")


def installed_app(cli):
    """Resolve an installed CLI shim or wrapper to its underlying couchmix.pyz."""
    path = Path(cli).resolve()
    if path.suffix.lower() == ".cmd":
        return path.with_suffix(".pyz")
    if path.is_file() and not zipfile.is_zipfile(path):
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith("COUCHMIX_APP="):
                tokens = shlex.split(line)
                if tokens and tokens[0].startswith("COUCHMIX_APP="):
                    return Path(tokens[0].split("=", 1)[1])
    return path
