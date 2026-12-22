"""Signed board manifests shared by the console, repair kit and release pipeline."""
import base64
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import tempfile

SEMVER = re.compile(
    r"[vV]?(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-((?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


def semver_key(tag):
    """SemVer 2.0 precedence as a sortable tuple, or None for another kind of tag.
    A leading v is allowed and build metadata (+...) is ignored."""
    match = SEMVER.fullmatch(tag) if isinstance(tag, str) else None
    if not match:
        return None
    major, minor, patch, pre = match.groups()
    if pre is None:
        # A normal version outranks each of its pre-releases.
        return (int(major), int(minor), int(patch), 1, ())
    # Numeric identifiers sort numerically and below alphanumeric ones;
    # a longer list of equal leading identifiers ranks higher.
    ids = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (int(major), int(minor), int(patch), 0, ids)


BOARDS = ("pi5", "rock5c", "opi5b", "opi6", "x86_64", "odin2portal", "odin3")
NAMESPACE = "couchmix-ota-v1"
SIGNER = "release@couchmix"
MAX_MANIFEST = 32768
PUBLIC_TAG = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-(?:beta|rc)\.(?:0|[1-9][0-9]*))?")


def manifest_name(board, tag):
    return f"couchmix-ota-{board}-{tag}-manifest.json"


def check_manifest(doc):
    if not isinstance(doc, dict) or type(doc.get("schema")) is not int or doc["schema"] != 1:
        raise ValueError("Unsupported console update manifest")
    tag = doc.get("tag")
    board = doc.get("board")
    if board not in BOARDS or not isinstance(tag, str) or len(tag) > 100 or not PUBLIC_TAG.fullmatch(tag):
        raise ValueError("Invalid board or release tag")
    channel = "beta" if "-" in tag else "stable"
    if (doc.get("version") != tag[1:] or doc.get("channel") != channel or
            doc.get("asset") != f"couchmix-ota-{board}-{tag}.tar.zst"):
        raise ValueError("Update channel, version or asset does not match its tag")
    if (type(doc.get("size")) is not int or not 0 < doc["size"] <= 2**31 or
            not isinstance(doc.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", doc["sha256"]) or
            not isinstance(doc.get("revision"), str) or not re.fullmatch(r"[0-9a-f]{7,40}", doc["revision"])):
        raise ValueError("Invalid update size, checksum or revision")
    if doc.get("min_from_version") is not None and semver_key(doc["min_from_version"]) is None:
        raise ValueError("Invalid minimum installed version")
    if not isinstance(doc.get("notes", ""), str) or len(doc.get("notes", "")) > 4096:
        raise ValueError("Invalid release notes")
    return doc


def production_keys(path):
    keys = set()
    contents = path.read_text()
    if "PLACEHOLDER" in contents:
        raise ValueError("Replace both OTA signing placeholders before making an A/B release")
    for line in contents.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r'release@couchmix\s+(?:namespaces="couchmix-ota-v1"\s+)?ssh-ed25519\s+(\S+)(?:\s+.*)?', line)
        if not match:
            raise ValueError("Expected release@couchmix Ed25519 allowed signers")
        key = base64.b64decode(match[1], validate=True)
        prefix = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32)
        if len(key) != len(prefix) + 32 or not key.startswith(prefix):
            raise ValueError("Invalid release public key")
        keys.add(key)
    if len(keys) < 2:
        raise ValueError("A release and a distinct recovery key are required")


def verify_manifest(raw, signature, signers):
    if not (0 < len(raw) <= MAX_MANIFEST and 0 < len(signature) <= 4096):
        raise ValueError("Invalid signed manifest size")
    with tempfile.TemporaryDirectory() as tmp:
        sig = Path(tmp) / "manifest.sig"
        sig.write_bytes(signature)
        result = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(signers), "-I", SIGNER,
             "-n", NAMESPACE, "-s", str(sig)], input=raw, capture_output=True, timeout=15)
        if result.returncode:
            raise ValueError("Console update signature could not be verified")
    return check_manifest(json.loads(raw))


def verify_bundle(path, manifest):
    with Path(path).open("rb") as stream:
        if stream.seek(0, 2) != manifest["size"]:
            raise ValueError("Console update bundle size mismatch")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != manifest["sha256"]:
            raise ValueError("Console update bundle checksum mismatch")
