"""Read a native or web game directory for the console or the developer CLI.

A repository's couchmix.json lists all its games. Each installed or staged
directory carries exactly one game with a native exec or an HTML entry.
Paths in manifests and launch commands always use forward slashes.
"""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat
import struct

from . import architecture, oars

MAX_ARGS = 32
MAX_ENV = 32
MAX_ARG_LEN = 4096
MAX_GAMES = 64
SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
MANIFEST_MAX = 64 * 1024
COVERS = ("cover.png", "cover.jpg", "cover.jpeg")
MIN_HARDWARE_TIER = 1
MAX_HARDWARE_TIER = 10
HARDWARE_TIER_FIELDS = ("gpu_tier", "cpu_tier")

# Public constants used by v1 developer/diagnostic fixtures.
EM_AARCH64 = architecture.PROFILES["arm64"].machine
INTERP = architecture.PROFILES["arm64"].interp

# What the runner sets itself, which a manifest's "env" may not. Mesa's
# cache is the console's to place and size (the jail's /var/cache/mesa),
# under its old names (MESA_GLSL_CACHE_*, which Mesa still reads) too.
ENV_PREFIXES = ("LD_", "COUCHMIX_", "XDG_", "WAYLAND_", "PULSE_", "PIPEWIRE_", "DBUS_", "MESA_SHADER_CACHE_",
                "MESA_DISK_CACHE_", "MESA_GLSL_CACHE_")
ENV_KEYS = frozenset((
    "VK_IMPLICIT_LAYER_PATH", "VK_ADD_IMPLICIT_LAYER_PATH",
    "HOME", "PATH", "USER", "LOGNAME", "SHELL", "DISPLAY", "TMPDIR",
    "SDL_VIDEODRIVER", "SDL_VIDEO_WAYLAND_WMCLASS", "SDL_VIDEO_X11_WMCLASS", "SDL_APP_ID",
    "SDL_APP_NAME", "SDL_AUDIO_DEVICE_APP_NAME", "SDL_JOYSTICK_HIDAPI",
    "SDL_GAMECONTROLLER_USE_BUTTON_LABELS", "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS",
    "SDL_JOYSTICK_DISABLE_UDEV", "SDL_DYNAMIC_API", "SDL_NO_SIGNAL_HANDLERS",
))


class Refused(Exception):
    """A reason code and a message for the CLI or the game page."""

    def __init__(self, reason, detail):
        super().__init__(f"{reason}: {detail}")
        self.reason = reason
        self.detail = detail


def _no_dup_keys(pairs):
    seen = set()
    for k, _ in pairs:
        if k in seen:
            raise Refused("manifest_damaged", f"the manifest has the key {k[:64]!r} twice")
        seen.add(k)
    return dict(pairs)


def _invalid_constant(value):
    raise Refused("manifest_damaged", f"{value} is not a JSON number")


def loads(data):
    """Decode the bounded UTF-8 couchmix.json object."""
    if len(data) > MANIFEST_MAX:
        raise Refused("manifest_damaged", f"couchmix.json is over {MANIFEST_MAX >> 10} KiB")
    try:
        obj = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_no_dup_keys, parse_constant=_invalid_constant)
    except (UnicodeDecodeError, ValueError):
        raise Refused("manifest_damaged", "couchmix.json isn't valid UTF-8 JSON") from None
    except RecursionError:
        raise Refused("manifest_damaged", "manifest is nested too deeply") from None
    if not isinstance(obj, dict):
        raise Refused("manifest_damaged", "manifest isn't a JSON object")
    return obj


def _entries(data):
    entries = loads(data).get("games")
    if not isinstance(entries, dict) or not 1 <= len(entries) <= MAX_GAMES:
        raise Refused("manifest_damaged", f'couchmix.json needs a "games" object with 1 to {MAX_GAMES} entries')
    result = {}
    for key, entry in entries.items():
        if not SLUG.fullmatch(key):
            raise Refused("manifest_damaged", f"invalid game slug {key[:128]!r}")
        slug = key.lower()
        if slug in result:
            raise Refused("manifest_damaged", f"duplicate game slug {slug!r}")
        if not isinstance(entry, dict):
            raise Refused("manifest_damaged", f"game {slug!r} must be an object")
        result[slug] = entry
    return result


def games(data):
    """Validate a repo manifest, preserving each entry for filtering at pack time."""
    entries = _entries(data)
    for slug, entry in entries.items():
        Manifest(entry, title=slug, slug=slug)
    return entries


def _link(st):
    # Windows directory junctions and other reparse points can redirect reads.
    return (stat.S_ISLNK(st.st_mode)
            or getattr(st, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@contextmanager
def _regular_file(path):
    def opener(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    st = path.lstat()
    if _link(st) or not stat.S_ISREG(st.st_mode):
        raise Refused("bad_tree", f"{path} must be a regular file")
    with open(path, "rb", opener=opener) as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise Refused("bad_tree", f"{path} must be a regular file")
        yield stream


def _single_game(data, title=None, cover=None):
    entries = _entries(data)
    if len(entries) != 1:
        raise Refused("manifest_damaged", "couchmix.json in a game directory must contain exactly one game")
    slug, obj = next(iter(entries.items()))
    return Manifest(obj, title=title or slug, cover=cover, slug=slug)


def installed_manifest(path):
    """Read launch metadata before the full load_tree inventory, or during migration."""
    try:
        with _regular_file(Path(path) / "couchmix.json") as stream:
            return _single_game(stream.read(MANIFEST_MAX + 1))
    except OSError as error:
        raise Refused("bad_tree", f"cannot read {error.filename or path}: {error.strerror}") from error


def path_inside(s):
    """A relative POSIX filename, interpreted identically on every host."""
    return (isinstance(s, str) and bool(s) and not any(c in s for c in ("\0", "\\", ":"))
            and all(part not in ("", ".", "..") for part in s.split("/")))


def env_key_allowed(k):
    if not isinstance(k, str) or not k or len(k) > 128:
        return False
    if not (k[0].isascii() and (k[0].isalpha() or k[0] == "_")):
        return False
    if not all(c.isascii() and (c.isalnum() or c == "_") for c in k):
        return False
    return not k.startswith(ENV_PREFIXES) and k not in ENV_KEYS


def parse_hardware(value):
    """Keep the requirements this format understands. Unknown graphics APIs
    stay in the any-of list so the console can evaluate the alternatives.
    Legacy (e.g. "tier") and unrecognized future keys are ignored on read so
    existing installs and catalog snapshots stay forward/backward compatible."""
    if not isinstance(value, dict):
        raise Refused("manifest_damaged", '"hardware" must be an object')
    out = {}
    if "graphics" in value:
        graphics = value["graphics"]
        if not isinstance(graphics, dict) or not graphics:
            raise Refused("manifest_damaged", '"hardware.graphics" must be a non-empty object')
        for api, version in graphics.items():
            if not isinstance(api, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", api):
                raise Refused("manifest_damaged", '"hardware.graphics" needs lowercase API names')
            if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", version):
                raise Refused("manifest_damaged", f'"hardware.graphics.{api}" needs a version like "3.1"')
        out["graphics"] = dict(graphics)
    if "memory_mb" in value:
        memory = value["memory_mb"]
        if type(memory) is not int or not 1 <= memory <= 1_048_576:
            raise Refused("manifest_damaged", '"hardware.memory_mb" must be an integer from 1 to 1048576 MiB')
        out["memory_mb"] = memory
    for field in HARDWARE_TIER_FIELDS:
        if field in value:
            spec = value[field]
            if not isinstance(spec, dict) or not spec:
                raise Refused("manifest_damaged", f'"hardware.{field}" must be a non-empty object with "min" and/or "best"')
            extra = set(spec) - {"min", "best"}
            if extra:
                raise Refused("manifest_damaged", f'"hardware.{field}" only accepts "min" and "best"')
            parsed = {}
            for bound in ("min", "best"):
                if bound in spec:
                    num = spec[bound]
                    if type(num) is not int or not MIN_HARDWARE_TIER <= num <= MAX_HARDWARE_TIER:
                        raise Refused("manifest_damaged",
                                      f'"hardware.{field}.{bound}" must be an integer from {MIN_HARDWARE_TIER} to {MAX_HARDWARE_TIER}')
                    parsed[bound] = num
            if "min" in parsed and "best" in parsed and parsed["best"] < parsed["min"]:
                raise Refused("manifest_damaged", f'"hardware.{field}.best" must be greater than or equal to "min"')
            out[field] = parsed
    return out


def validate_hardware_authoring(entry, slug=None):
    """Strict hardware check for developer authoring tools (couchmix check / pack).

    Unlike runtime parse_hardware(), explicitly rejects deprecated hardware.tier
    and unknown keys (catching typos such as gpu_teir) so new manifests are clean.
    """
    if not isinstance(entry, dict) or "hardware" not in entry:
        return None
    hw = entry["hardware"]
    if not isinstance(hw, dict):
        raise Refused("manifest_damaged", '"hardware" must be an object')
    prefix = f"games.{slug}." if slug else ""
    if "tier" in hw:
        raise Refused(
            "manifest_damaged",
            f'{prefix}hardware.tier is no longer supported; replace it with '
            '"gpu_tier" and/or "cpu_tier" (for example {"gpu_tier": {"min": 2}})',
        )
    allowed = {"memory_mb", "graphics", *HARDWARE_TIER_FIELDS}
    extra = sorted(set(hw) - allowed)
    if extra:
        raise Refused(
            "manifest_damaged",
            f'{prefix}hardware has unknown key(s): {", ".join(extra)} '
            f'(expected only {", ".join(sorted(allowed))})',
        )
    return parse_hardware(hw)


def _valid_text(value, limit=None):
    if not isinstance(value, str) or "\0" in value:
        return False
    try:
        size = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        return False
    return limit is None or size <= limit


def _text(obj, key, fallback):
    value = obj.get(key, fallback)
    if not _valid_text(value):
        raise Refused("manifest_damaged", f'"{key}" must be a UTF-8 string')
    return value.strip()


class Manifest:
    """Checked metadata and argv for a directory game."""

    def __init__(self, obj, *, title="Untitled game", cover=None, slug=None):
        self.slug = slug
        path = obj.get("path", ".")
        if path != "." and not (_valid_text(path) and path_inside(path)):
            raise Refused("manifest_damaged", '"path" must be a relative path inside the repository')
        self.name = _text(obj, "title", title) or title
        self.description = _text(obj, "description", "")
        self.players = obj.get("players", 1)
        if type(self.players) is not int or not 1 <= self.players <= 8:
            raise Refused("manifest_damaged", '"players" must be an integer from 1 to 8')
        self.multi_profile = obj.get("multi_profile", False)
        if type(self.multi_profile) is not bool:
            raise Refused("manifest_damaged", f"games.{slug or title}.multi_profile must be true or false")
        if self.multi_profile and self.players < 2:
            raise Refused("manifest_damaged", f"games.{slug or title}.multi_profile requires at least 2 players")
        self.cover = cover
        self.arch = None  # Native ABI or "web", filled by load_tree.
        self.hardware = parse_hardware(obj["hardware"]) if "hardware" in obj else None
        self.content_rating = oars.declaration(obj)
        self.internet = obj.get("internet", False)
        if type(self.internet) is not bool:
            raise Refused("manifest_damaged", '"internet" must be true or false')

        self.entry = obj.get("entry")
        if "entry" in obj:
            if "exec" in obj:
                raise Refused("bad_exec", 'choose either "exec" or "entry" in couchmix.json')
            if not (_valid_text(self.entry, MAX_ARG_LEN) and path_inside(self.entry)
                    and self.entry.lower().endswith(".html")):
                raise Refused("bad_exec", '"entry" must be a relative .html path inside the game directory')
            if "env" in obj:
                raise Refused("bad_env", 'web games cannot set "env" in couchmix.json')
            if self.multi_profile and self.entry.startswith("__couchmix/"):
                raise Refused("manifest_damaged", f"games.{slug or title} reserves __couchmix for console assets")
            self.exec = []
        else:
            if "exec" not in obj:
                raise Refused("bad_exec", 'each game in couchmix.json must specify "exec" or "entry"')
            exe = obj["exec"]
            if not isinstance(exe, list) or not exe:
                raise Refused("bad_exec", "\"exec\" isn't a list with the program first")
            if len(exe) > MAX_ARGS:
                raise Refused("bad_exec", f"\"exec\" has more than {MAX_ARGS} items")
            for a in exe:
                if not _valid_text(a, MAX_ARG_LEN):
                    raise Refused("bad_exec", f"\"exec\" has an item that isn't a string of at most {MAX_ARG_LEN} bytes")
            if not path_inside(exe[0]):
                raise Refused("bad_exec", f"the program {exe[0][:200]!r} must be a relative path inside the game directory")
            self.exec = list(exe)
        self.static_elf = False  # Set by load_tree after inspecting the entry point.
        self.prepare_shaders = None
        if "prepare_shaders" in obj:
            prep = obj["prepare_shaders"]
            if self.entry:
                if not (_valid_text(prep, MAX_ARG_LEN) and path_inside(prep)
                        and prep.lower().endswith(".html")):
                    raise Refused("bad_exec",
                                  '"prepare_shaders" must be a relative .html path inside the game directory')
                if self.multi_profile and prep.startswith("__couchmix/"):
                    raise Refused("manifest_damaged",
                                  f"games.{slug or title} reserves __couchmix for console assets")
                self.prepare_shaders = prep
            else:
                if not isinstance(prep, list) or not prep:
                    raise Refused("bad_exec", "\"prepare_shaders\" isn't a list with the program first")
                if len(prep) > MAX_ARGS:
                    raise Refused("bad_exec", f"\"prepare_shaders\" has more than {MAX_ARGS} items")
                for a in prep:
                    if not _valid_text(a, MAX_ARG_LEN):
                        raise Refused("bad_exec",
                                      f"\"prepare_shaders\" has an item that isn't a string of at most {MAX_ARG_LEN} bytes")
                if not path_inside(prep[0]):
                    raise Refused("bad_exec",
                                  f"the shader preparation program {prep[0][:200]!r} must be a relative path inside the game directory")
                self.prepare_shaders = list(prep)

        env = obj.get("env", {})
        if not isinstance(env, dict):
            raise Refused("bad_env", "\"env\" isn't an object")
        if len(env) > MAX_ENV:
            raise Refused("bad_env", f"\"env\" has more than {MAX_ENV} keys")
        for k, v in env.items():
            if not env_key_allowed(k):
                raise Refused("bad_env", f'"env" may not set {str(k)[:128]!r}')
            if not _valid_text(v, MAX_ARG_LEN):
                raise Refused("bad_env", f"\"env\": {k} isn't a string of at most {MAX_ARG_LEN} bytes")
        self.env = dict(env)

        # A 4K TV is a 1920x1080 screen to a game: the Wayland proxy hides its
        # scale (jail.py). With this, nothing is
        # hidden, and a game that draws at its window's size in pixels
        # draws at the TV's.
        native = obj.get("native_scale", False)
        if not isinstance(native, bool):
            raise Refused("manifest_damaged", "\"native_scale\" isn't true or false")
        self.native_scale = native

    @property
    def program(self):
        return self.entry or self.exec[0]

    def host_exec(self):
        """The command inside the jail, where the game is mounted at /app."""
        if self.entry:
            return ["/runtime/couchmix-web", "/app/" + self.entry]
        return ["/app/" + self.program, *self.exec[1:]]

    def prepare_exec(self):
        """The shader preparation command inside the jail, or None if not declared."""
        if not self.prepare_shaders:
            return None
        if self.entry:
            return ["/runtime/couchmix-web", "--prepare", "/app/" + self.prepare_shaders]
        return ["/app/" + self.prepare_shaders[0], *self.prepare_shaders[1:]]


PT_LOAD, PT_DYNAMIC, PT_INTERP = 1, 2, 3
DT_NULL, DT_NEEDED, DT_STRTAB, DT_STRSZ = 0, 1, 5, 10
ELF_HEAD = 64
MAX_PHDRS = 256
MAX_DYNAMIC = 64 * 1024


def is_bundled_lib(rel):
    """Whether rel names a shared library in the game's lib/ directory."""
    if not rel.startswith("lib/"):
        return False
    base = rel.rsplit("/", 1)[-1]
    return base.endswith(".so") or ".so." in base


def elf_info(read, size, what="the program", *, library=False, arch=None):
    """Check a native ELF against the target ABI; auto detects the ELF's architecture."""
    head = read(0, ELF_HEAD)
    if len(head) < ELF_HEAD or head[:4] != b"\x7fELF":
        raise Refused("bad_elf", f"{what} isn't an ELF program")
    if head[4] != 2 or head[5] != 1:
        raise Refused("bad_elf", f"{what} isn't a 64-bit little-endian program")
    (e_type, e_machine, _, _, e_phoff, _, _, _, e_phentsize, e_phnum) = struct.unpack_from(
        "<HHIQQQIHHH", head, 16)
    detected = next((name for name, abi in architecture.PROFILES.items() if abi.machine == e_machine), None)
    target = architecture.host_arch() if arch is None else arch
    if target != "auto":
        target = architecture.normalize_arch(target)
        if target != detected:
            expected = architecture.PROFILES[target]
            raise Refused("bad_elf", f"{what} is built for another machine (ELF machine {e_machine}, "
                                     f"target is {expected.machine}, {expected.aliases[0]})")
    if detected is None:
        raise Refused("bad_elf", f"{what} is built for an unsupported ELF machine ({e_machine})")
    page = architecture.PROFILES[detected].page_size
    if e_type not in ((3,) if library else (2, 3)):
        raise Refused("bad_elf", f"{what} isn't a shared library" if library else f"{what} isn't an executable")
    if e_phentsize != 56 or not 0 < e_phnum <= MAX_PHDRS or e_phoff + e_phnum * 56 > size:
        raise Refused("bad_elf", f"{what} has a damaged header")
    ph = read(e_phoff, e_phnum * 56)
    if len(ph) < e_phnum * 56:
        raise Refused("bad_elf", f"{what} has a damaged header")
    loads, interp, dynamic = [], None, None
    for i in range(e_phnum):
        p_type, _, p_offset, p_vaddr, _, p_filesz, p_memsz, p_align = struct.unpack_from("<IIQQQQQQ", ph, i * 56)
        if p_type == PT_LOAD:
            if p_filesz > p_memsz or (p_filesz and p_offset + p_filesz > size):
                raise Refused("bad_elf", f"{what} has a damaged loadable segment")
            if (p_filesz > 0 or p_memsz > 0) and (
                p_align < page or p_align & (p_align - 1) or (p_vaddr - p_offset) % page != 0
            ):
                raise Refused(
                    "bad_elf",
                    f"{what} isn't aligned for {page // 1024} KiB pages (PT_LOAD p_align=0x{p_align:x}, "
                    f"(p_vaddr - p_offset) mod {page} = {(p_vaddr - p_offset) % page}; "
                    f"link with -Wl,-z,max-page-size={page})",
                )
            loads.append((p_vaddr, p_offset, p_filesz))
        elif p_type == PT_INTERP:
            if interp is not None or not 1 < p_filesz < 256 or p_offset + p_filesz > size:
                raise Refused("bad_elf", f"{what} has a damaged loader path")
            name = read(p_offset, p_filesz)
            if len(name) != p_filesz or name[-1:] != b"\0" or b"\0" in name[:-1]:
                raise Refused("bad_elf", f"{what} has a damaged loader path")
            interp = name[:-1].decode("utf-8", "replace")
        elif p_type == PT_DYNAMIC and p_filesz <= MAX_DYNAMIC and p_offset + p_filesz <= size:
            dynamic = read(p_offset, p_filesz)
    if not loads:
        raise Refused("bad_elf", f"{what} has no loadable segments")
    needed = []
    if dynamic:
        entries = [struct.unpack_from("<qQ", dynamic, o) for o in range(0, len(dynamic) - 15, 16)]
        strtab = strsz = None
        offs = []
        for tag, val in entries:
            if tag == DT_NULL:
                break
            if tag == DT_STRTAB:
                strtab = val
            elif tag == DT_STRSZ:
                strsz = val
            elif tag == DT_NEEDED:
                offs.append(val)
        if strtab is not None and strsz is not None and strsz <= MAX_DYNAMIC:
            base = next((off + strtab - va for va, off, sz in loads if va <= strtab < va + sz), None)
            if base is not None and base + strsz <= size:
                table = read(base, strsz)
                for o in offs[:256]:
                    end = table.find(b"\0", o)
                    if 0 <= o < len(table) and end > o:
                        needed.append(table[o:end].decode("utf-8", "replace"))
    return {"arch": detected, "machine": e_machine, "interp": interp, "needed": needed}


def check_shared_lib(read, size, what="the library", *, arch=None):
    """Check ELF DSOs in lib/. A linker script may also have a .so filename."""
    if read(0, 4) != b"\x7fELF":
        return None
    info = elf_info(read, size, what, library=True, arch=arch)
    if info["interp"] is not None:
        check_interp(info, what)
    return info


def check_interp(info, what="the program"):
    """Refused unless the program asks for its architecture's runtime loader."""
    expected = architecture.PROFILES[info["arch"]].interp
    if info["interp"] != expected:
        raise Refused("bad_elf", f"{what} asks for the loader {str(info['interp'])[:100]}; expected {expected}")


def _files(root):
    """Inventory a staged tree. A release or dev push contains only directories and files."""
    st = root.lstat()
    if _link(st) or not stat.S_ISDIR(st.st_mode):
        raise Refused("bad_tree", f"{root} must be a game directory")
    files = {}
    pending = [""]
    while pending:
        parent = pending.pop()
        with os.scandir(root / parent) as entries:
            for entry in entries:
                rel = f"{parent}/{entry.name}" if parent else entry.name
                st = entry.stat(follow_symlinks=False)
                if _link(st):
                    raise Refused("bad_tree", f"{rel} is a link; include the actual file or directory")
                if stat.S_ISREG(st.st_mode):
                    files[rel] = (Path(entry.path), _executable(st.st_mode))
                elif stat.S_ISDIR(st.st_mode):
                    if rel == "couchmix.json":
                        raise Refused("manifest_damaged", "couchmix.json must be a regular file")
                    pending.append(rel)
                else:
                    raise Refused("bad_tree", f"{rel} must be a regular file or directory")
    return files


def _elf_reader(stream):
    # The CLI also runs on Windows, where os.pread is unavailable.
    def read(offset, size):
        stream.seek(offset)
        return stream.read(size)
    return read


def _elf_kind(stream, rel, arch):
    what = f"the program {rel}"
    info = elf_info(_elf_reader(stream), os.fstat(stream.fileno()).st_size, what, arch=arch)
    if info["interp"] is not None:
        check_interp(info, what)
        return "dynamic", info["arch"]
    return "static", info["arch"]


def _program_kind(path, rel, arch):
    with _regular_file(path) as stream:
        head = stream.read(4)
        if head.startswith(b"#!"):
            stream.seek(0)
            line = stream.readline(256)
            interpreter = line[2:].strip().split(None, 1)
            if (not interpreter or not interpreter[0].startswith(b"/") or b"\x00" in line
                    or b"\r" in line or (len(line) == 256 and not line.endswith(b"\n"))):
                raise Refused("bad_exec", f"{rel} needs an absolute #! interpreter and a short Unix-style first line")
            return "script", None
        if head == b"\x7fELF":
            return _elf_kind(stream, rel, arch)
        raise Refused("bad_exec", f"{rel} must be a native ELF executable or a script starting with #!")


def _executable(mode):
    # Windows has no POSIX execute bits. The uploader sets the remote mode.
    return os.name == "nt" or bool(mode & 0o111)


def _source_files(root, selection):
    """Inventory the laptop files selected for SSH sync, including internal file aliases."""
    files = {}
    for rel, source in selection.items():
        if rel == "couchmix.json" and isinstance(source, bytes):
            # The CLI filters the repo manifest in memory before sync/pack.
            files[rel] = (source, False)
            continue
        path = Path(source).resolve(strict=True)
        if not path_inside(rel) or not path.is_relative_to(root) or not path.is_file():
            raise Refused("bad_tree", f"{rel} must be a file inside the project")
        # The sender restores executable mode for ELF and shebang files, including
        # Windows checkouts. _program_kind tests the contents of the entry point.
        files[rel] = (path, True)
    return files


def _script_helpers(files, program, arch):
    # The wrapper may launch executables anywhere in the installed tree.
    # lib/ DSOs are checked separately, including files without execute bits.
    for rel, (path, executable) in files.items():
        if rel == program or not executable or is_bundled_lib(rel):
            continue
        with _regular_file(path) as stream:
            if stream.read(4) == b"\x7fELF":
                yield _elf_kind(stream, rel, arch)


def _resolve_arch(files, arch, programs, skip_programs):
    """Require one ABI for the entry point and bundled libraries, including script wrappers."""
    targets = {detected for _, detected in programs if detected}
    if len(targets) > 1:
        raise Refused("bad_elf", "multiple game architectures in the launch programs; select a target with --arch")
    target = next(iter(targets), arch)
    for rel, (entry, _) in files.items():
        if rel not in skip_programs and is_bundled_lib(rel):
            with _regular_file(entry) as stream:
                info = check_shared_lib(_elf_reader(stream), os.fstat(stream.fileno()).st_size,
                                        f"the library {rel}", arch=target)
                if info:
                    target = info["arch"]
    if target == "auto":
        hint = os.environ.get("COUCHMIX_ARCH")
        return architecture.normalize_arch(hint) if hint and hint != "auto" else architecture.host_arch()
    return target


def _check_web(files, game, source_files):
    if game.entry not in files:
        raise Refused("bad_exec", f"the HTML entry {game.entry!r} is missing from the game directory")
    # The CLI flattens internal aliases. An HTML entry cannot be a link,
    # including through one of its parents.
    if source_files is not None and Path(os.path.abspath(source_files[game.entry])) != files[game.entry][0]:
        raise Refused("bad_tree", f"the HTML entry {game.entry!r} must not be a link")
    if game.prepare_shaders:
        if game.prepare_shaders not in files:
            raise Refused("bad_exec",
                          f"the shader preparation entry {game.prepare_shaders!r} is missing from the game directory")
        if (source_files is not None
                and Path(os.path.abspath(source_files[game.prepare_shaders])) != files[game.prepare_shaders][0]):
            raise Refused("bad_tree", f"the shader preparation entry {game.prepare_shaders!r} must not be a link")
    for rel, (path, _) in files.items():
        if rel == "couchmix.json":  # Already validated, possibly supplied as bytes.
            continue
        with _regular_file(path) as stream:
            if stream.read(4) == b"\x7fELF":
                raise Refused("bad_elf", f"web games cannot include native ELF files ({rel!r})")


def load_tree(path, *, title=None, source_files=None, arch=None) -> Manifest:
    """Validate an unpacked game and resolve its launch command without executing it.

    The caller must keep this tree stable during validation and use. The developer
    CLI can pass a filtered mapping of game filenames to source paths, with the
    single-game couchmix.json optionally supplied as bytes. The console inventories
    the installed directory and verifies its file modes. arch=None uses the host ABI.
    Both hosts support web games. A packager may use "auto" to infer the
    release target or "web" to require an HTML entry.
    """
    root = Path(os.path.abspath(path))
    try:
        if arch not in ("auto", "web"):
            arch = architecture.host_arch() if arch is None else architecture.normalize_arch(arch)
        files = _files(root) if source_files is None else _source_files(root, source_files)
        if "couchmix.json" not in files:
            raise Refused("manifest_damaged", "couchmix.json is missing from the game directory")
        data, _ = files["couchmix.json"]
        if not isinstance(data, bytes):
            with _regular_file(data) as stream:
                data = stream.read(MANIFEST_MAX + 1)
        # The game directory is already the root of the packed game. "path" only
        # describes the layout of the source repository.
        cover = next((name for name in COVERS if name in files), None)
        man = _single_game(data, title, cover)
        if man.entry:
            if man.multi_profile and ((source_files is None and (root / "__couchmix").exists()) or
                                      any(rel.split("/", 1)[0] == "__couchmix" for rel in files)):
                raise Refused("manifest_damaged", f"games.{man.slug} reserves __couchmix for console assets")
            _check_web(files, man, source_files)
            man.arch = "web"
            return man
        if arch == "web":
            raise Refused("bad_exec", 'a web game requires an HTML "entry" in couchmix.json')
        if man.program not in files:
            raise Refused("bad_exec", f"the program {man.program!r} is missing from the game directory")
        entry, executable = files[man.program]
        if not executable:
            raise Refused("bad_exec", f"mark {man.program!r} executable (chmod +x)")
        kind = _program_kind(entry, man.program, arch)
        man.static_elf = kind[0] == "static"
        # A shebang has no architecture. Inspect the native programs it ships.
        programs = [kind]
        skip_programs = {man.program}
        if kind[0] == "script":
            programs.extend(_script_helpers(files, man.program, arch))
        if man.prepare_shaders:
            prep_prog = man.prepare_shaders[0]
            if prep_prog != man.program:
                if prep_prog not in files:
                    raise Refused("bad_exec",
                                  f"the shader preparation program {prep_prog!r} is missing from the game directory")
                prep_entry, prep_exec = files[prep_prog]
                if not prep_exec:
                    raise Refused("bad_exec", f"mark {prep_prog!r} executable (chmod +x)")
                prep_kind = _program_kind(prep_entry, prep_prog, arch)
                programs.append(prep_kind)
                skip_programs.add(prep_prog)
                if prep_kind[0] == "script" and kind[0] != "script":
                    programs.extend(_script_helpers(files, prep_prog, arch))
        man.arch = _resolve_arch(files, arch, programs, skip_programs)
        return man
    except OSError as error:
        raise Refused("bad_tree", f"cannot read {error.filename or root}: {error.strerror}") from error
