"""The jail a game runs in: the bwrap
command line, the seccomp filter, and finding the game's pid.

    j = Jail(root, save_dir, manifest.load_tree(root))
    argv, fds = j.build()        # run argv with pass_fds=fds, then j.close()
    j.start_network()           # releases the game after the filtered TAP is ready
    pid = j.game_pid(timeout)    # the game's pid outside, once bwrap has said

bwrap runs the game as the only thing in new user, pid, network, ipc, uts
and cgroup namespaces: /usr read-only, the game's directory read-only at /app,
its saves at /save, shared downloads at /data, its shared Mesa shader cache at
/var/cache/mesa, its shared native engine shader cache at /var/cache/shaders
(or Chromium's shared GPU caches over /save/webdata/* for web games) and
profile XDG cache at /var/cache/xdg, a tmpfs /tmp, the GPU's nodes, its pads
(the clones in /dev/couchmix-pads, as /dev/input), the Wayland and PipeWire
PulseAudio (pulse/native) sockets. Native launches may also load a crash
tracer. No capabilities, and a seccomp filter on top. Needs bubblewrap and
python3-seccomp. Online launches also use pasta, iproute2 and libnftables to
configure the private network.
"""

import errno
import glob
import json
import os
import pwd
import select
import shutil
import stat
import tempfile
import threading
import time

from runner import architecture, device_profile, graphics_probe, hardware, network as game_network, wayland
from runner.manifest import SLUG

try:
    import seccomp
except ImportError:  # the Mac's Python: build() needs it, the rest doesn't
    seccomp = None

HERE = os.path.dirname(os.path.abspath(__file__))
BWRAP = "bwrap"
JAIL_SHIM = "/run/couchmix/couchmix-shim.so"
VRAM_LIBRARY = "libVkLayer_couchmix_vram.so"
VRAM_MANIFEST = "VkLayer_couchmix_vram.json"
JAIL_VRAM_DIR = "/run/couchmix/vulkan/implicit_layer.d"
TMP_BYTES = 256 << 20
SHM_BYTES = 256 << 20
RUN_BYTES = 16 << 20
GUEST_SAVE_BYTES = 64 << 20
JAIL_SESSION = "/run/couchmix/session"
JAIL_HARDWARE = "/run/couchmix/hardware.json"
AVATAR_PLACES = (
    "/opt/couchmix/launcher/assets/avatars",
    os.path.expanduser("~/couchmix-launcher/assets/avatars"),
    os.path.abspath(os.path.join(HERE, "../../launcher/assets/avatars")),
)
# Mesa's shaders (and Chromium's GPU shader caches for web games) are shared by
# all profiles playing this game. XDG caches belong to the primary player's
# profile (ephemeral for all-Guest launches). Neither is a save. On exit, the
# supervisor evicts each mounted cache directory independently if it exceeds
# CACHE_DIR_CAP bytes or CACHE_FILES_CAP entries. Mesa gets a 112 MiB soft cap
# and Chromium gets a 24 MiB per-backend soft cap so their own eviction runs
# before the 128 MiB hard ceiling.
JAIL_CACHE = "/var/cache/mesa"
JAIL_SHADER_CACHE = "/var/cache/shaders"
JAIL_XDG_CACHE = "/var/cache/xdg"
WEB_GPU_CACHE_DIRS = (
    "GPUCache",
    "GPUPersistentCache",
    "GrShaderCache",
    "DawnGraphiteCache",
    "DawnWebGPUCache",
    "GraphiteDawnCache",
)
CACHE_MESA_MAX = "112M"
CACHE_DIR_CAP = 128 << 20
# The game's pads: couchmix-input's clones of the real ones, whose nodes are
# made here (console/input/virtualpad.py). The jail's /dev/input is this, so
# a game never sees a real pad or a keyboard.
PADS_DIR = "/dev/couchmix-pads"
APP_ID = "couchmix-game"
PREPARE_APP_ID = "couchmix-prepare"

# Where the shim is looked for, first found wins.
SHIM_PLACES = (
    os.path.join(HERE, "couchmix-shim.so"),
    "/opt/couchmix/lib/couchmix-shim.so",
    os.path.expanduser("~/couchmix/lib/couchmix-shim.so"),
    "/usr/local/lib/couchmix/couchmix-shim.so",
)

# Files from the host's /etc a game's libraries read.
ETC = ("/etc/ld.so.cache", "/etc/localtime", "/etc/drirc", "/etc/fonts", "/etc/alsa",
       "/etc/gai.conf", "/etc/vulkan", "/etc/ssl/certs")

# What Mesa needs to find the GPU from its render node (libdrm reads the
# device's sysfs entry). Read-only.
SYSFS = ("/sys/dev/char", "/sys/devices", "/sys/class/drm", "/sys/bus/platform", "/sys/bus/pci")

# Passed on from the runner's own environment.
PASS_PREFIXES = ("SDL_", "MESA_", "LIBGL_", "GALLIUM_", "EGL_", "LC_")
PASS_KEYS = ("LANG", "LANGUAGE", "TZ", "COUCHMIX_VRAM_BUDGET")
WEB_ANGLE_BACKENDS = frozenset(("gles", "vulkan"))

# The seccomp filter: allow by default, deny these (Flatpak's list, plus
# io_uring, whose operations seccomp can't see). (syscall, errno, why)
DENY = (
    ("io_uring_setup", errno.ENOSYS, "io_uring bypasses seccomp"),
    ("io_uring_enter", errno.ENOSYS, "io_uring bypasses seccomp"),
    ("io_uring_register", errno.ENOSYS, "io_uring bypasses seccomp"),
    ("clone3", errno.ENOSYS, "its flags are behind a pointer: glibc falls back to clone"),
    ("ptrace", errno.EPERM, "another process's memory"),
    ("process_vm_readv", errno.EPERM, "another process's memory"),
    ("process_vm_writev", errno.EPERM, "another process's memory"),
    ("mount", errno.EPERM, "mounts"),
    ("umount2", errno.EPERM, "mounts"),
    ("pivot_root", errno.EPERM, "mounts"),
    ("chroot", errno.EPERM, "mounts"),
    ("mount_setattr", errno.EPERM, "mounts"),
    ("move_mount", errno.EPERM, "mounts"),
    ("open_tree", errno.EPERM, "mounts"),
    ("fsopen", errno.EPERM, "mounts"),
    ("fsconfig", errno.EPERM, "mounts"),
    ("fsmount", errno.EPERM, "mounts"),
    ("fspick", errno.EPERM, "mounts"),
    ("unshare", errno.EPERM, "new namespaces"),
    ("setns", errno.EPERM, "other namespaces"),
    ("keyctl", errno.EPERM, "the kernel keyring"),
    ("add_key", errno.EPERM, "the kernel keyring"),
    ("request_key", errno.EPERM, "the kernel keyring"),
    ("userfaultfd", errno.EPERM, "a common exploit primitive"),
    ("bpf", errno.EPERM, "kernel programs"),
    ("perf_event_open", errno.EPERM, "kernel profiling"),
    ("init_module", errno.EPERM, "kernel modules"),
    ("finit_module", errno.EPERM, "kernel modules"),
    ("delete_module", errno.EPERM, "kernel modules"),
    ("kexec_load", errno.EPERM, "another kernel"),
    ("kexec_file_load", errno.EPERM, "another kernel"),
    ("reboot", errno.EPERM, "the machine"),
    ("swapon", errno.EPERM, "the machine"),
    ("swapoff", errno.EPERM, "the machine"),
    ("quotactl", errno.EPERM, "the machine"),
    ("settimeofday", errno.EPERM, "the clock"),
    ("clock_settime", errno.EPERM, "the clock"),
    ("clock_adjtime", errno.EPERM, "the clock"),
    ("adjtimex", errno.EPERM, "the clock"),
    ("syslog", errno.EPERM, "the kernel log"),
    ("acct", errno.EPERM, "process accounting"),
    ("vhangup", errno.EPERM, "terminals"),
    ("open_by_handle_at", errno.EPERM, "files outside the jail"),
    ("name_to_handle_at", errno.EPERM, "files outside the jail"),
    ("fanotify_init", errno.EPERM, "watching the filesystem"),
)
CLONE_NEWUSER = 0x10000000
TIOCSTI = 0x5412
TIOCLINUX = 0x541C
DRM_IOCTL_SET_MASTER = 0x641E
# Mesa 26.1 / Linux 6.18 uses DRM_IOWR (0xC0186441); older headers use DRM_IOW (0x40186441).
DRM_IOCTL_MSM_SET_PARAM_IOWR = 0xC0186441
DRM_IOCTL_MSM_SET_PARAM_IOW = 0x40186441


def find_shim(environ=None):
    env = os.environ if environ is None else environ
    override = env.get("COUCHMIX_SHIM") or ""
    for p in (override, *SHIM_PLACES):
        if p and os.path.isfile(p):
            return p
    return None


def find_vram_layer():
    for place in SHIM_PLACES:
        directory = os.path.dirname(place)
        library = os.path.join(directory, VRAM_LIBRARY)
        manifest = os.path.join(directory, VRAM_MANIFEST)
        if os.path.isfile(library) and os.path.isfile(manifest):
            return library, manifest
    return None


def find_libvulkan():
    """System Vulkan loader for Electron ANGLE Vulkan (which dlopens /runtime/libvulkan.so.1)."""
    arch = architecture.host_arch()
    triple = "aarch64-linux-gnu" if arch == "arm64" else "x86_64-linux-gnu"
    for candidate in (f"/usr/lib/{triple}/libvulkan.so.1", "/usr/lib/libvulkan.so.1"):
        if os.path.isfile(candidate):
            return os.path.realpath(candidate)
    return None


def find_wlproxy():
    for place in SHIM_PLACES:
        candidate = os.path.join(os.path.dirname(place), "couchmix-wlproxy")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    raise RuntimeError("couchmix-wlproxy isn't installed")


def dri_nodes():
    """The GPU's nodes a game needs (none in the sim: software GL): every
    render node and every card node. Both Pi 5 (vc4 display + v3d render)
    and Radxa ROCK 5C (rockchip VOP2 display + panthor Mali-G610 render)
    use Mesa kmsro across split DRM nodes; without the display's card Mesa
    falls back to llvmpipe (4 fps for 34 on the GPU).
    The compositor is that card's DRM master, and a client that didn't
    open it first can't become master, so a game can't set modes or take
    the screen. The GPU's own card node has no connector: nothing to set a
    mode on, and none of its ioctls needs master, so a game may have it
    too. Mesa's Vulkan drivers (v3dv, panvk) ask libdrm for each GPU's
    primary node and open it (VK_EXT_physical_device_drm's hasPrimary);
    without it, v3dv logs "Opening  failed" with an empty path at every
    start."""
    try:
        names = os.listdir("/dev/dri")
    except OSError:
        return []
    return [os.path.join("/dev/dri", n) for n in sorted(names) if n.startswith(("renderD", "card"))]


def seccomp_filter_fd(*, disable_msm_vm_bind=None):
    """A memfd holding the filter's BPF program, at offset 0, inheritable."""
    if seccomp is None:
        raise RuntimeError("python3-seccomp isn't installed")
    f = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    for name, err, _ in DENY:
        try:
            f.add_rule(seccomp.ERRNO(err), name)
        except (RuntimeError, ValueError, OSError):
            pass  # not on this machine
    # Only clone without CLONE_NEWUSER (bwrap's --disable-userns also says so).
    f.add_rule(seccomp.ERRNO(errno.EPERM), "clone", seccomp.Arg(0, seccomp.MASKED_EQ, CLONE_NEWUSER, CLONE_NEWUSER))
    # No injecting terminal input or claiming DRM master on a primary node.
    for cmd in (TIOCSTI, TIOCLINUX, DRM_IOCTL_SET_MASTER):
        f.add_rule(seccomp.ERRNO(errno.EPERM), "ioctl", seccomp.Arg(1, seccomp.MASKED_EQ, 0xFFFFFFFF, cmd))
    # Linux 6.18 drm/msm enables MSM_PARAM_EN_VM_BIND without advertising
    # DRIVER_SYNCOBJ_TIMELINE, causing Mesa 26.1 Turnip to fail every fenced
    # submit with -EOPNOTSUPP -> VK_ERROR_DEVICE_LOST. Keep Turnip on its
    # legacy submit path until the kernel advertises syncobj timelines.
    if disable_msm_vm_bind is None:
        disable_msm_vm_bind = graphics_probe.msm_lacks_syncobj_timeline()
    if disable_msm_vm_bind:
        for cmd in (DRM_IOCTL_MSM_SET_PARAM_IOWR, DRM_IOCTL_MSM_SET_PARAM_IOW):
            f.add_rule(seccomp.ERRNO(errno.EINVAL), "ioctl",
                       seccomp.Arg(1, seccomp.MASKED_EQ, 0xFFFFFFFF, cmd))
    # The default persona only (no ADDR_NO_RANDOMIZE, READ_IMPLIES_EXEC...).
    f.add_rule(seccomp.ERRNO(errno.EPERM), "personality", seccomp.Arg(0, seccomp.NE, 0))
    fd = os.memfd_create("couchmix-seccomp", 0)
    with os.fdopen(os.dup(fd), "wb") as out:
        f.export_bpf(out)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def install_msm_novmbind_seccomp(*, force=False):
    """Apply the MSM_SET_PARAM seccomp workaround in the current short-lived process."""
    if seccomp is None:
        return False
    if not force and not graphics_probe.msm_lacks_syncobj_timeline():
        return False
    f = seccomp.SyscallFilter(defaction=seccomp.ALLOW)
    for cmd in (DRM_IOCTL_MSM_SET_PARAM_IOWR, DRM_IOCTL_MSM_SET_PARAM_IOW):
        f.add_rule(seccomp.ERRNO(errno.EINVAL), "ioctl",
                   seccomp.Arg(1, seccomp.MASKED_EQ, 0xFFFFFFFF, cmd))
    f.load()
    return True


def _memfd(name, data):
    fd = os.memfd_create(name, 0)
    os.write(fd, data)
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


class Jail:
    """One launch's jail. build() makes the fds bwrap reads and returns the
    command; close() closes them once bwrap has started (or failed to)."""

    def __init__(self, root, save_dir, man, *, fullscreen=False,
                 environ=None, extra_env=None, dri=None, bwrap=BWRAP, shim=None,
                 die_with_parent=True, cache_dir=None, shared_cache_dir=None, allow_software_gpu=None,
                 network=None, data_dir=None, gpu_prefixes=None, web_runtime=None,
                 shared_save_dir=None, player_saves=None, session=None, avatars_dir=None,
                 prepare=False, frame_trace_path=None, hardware_snapshot=None, cap_height=None):
        self.root = os.path.abspath(root)
        self.prepare = bool(prepare)
        self.save_dir = os.path.abspath(save_dir) if save_dir else None
        self.session_dir = None
        self.session = session
        if self.prepare:
            if man.prepare_exec() is None:
                raise ValueError("This game did not declare prepare_shaders.")
            if any(x is not None for x in (save_dir, cache_dir, data_dir, session, shared_save_dir, player_saves)):
                raise ValueError("Shader preparation cannot mount saves, data, profile caches, or sessions.")
        elif man.multi_profile:
            if not session or not shared_save_dir or not player_saves:
                raise ValueError("Multi-profile games need a session and save paths.")
            if not all(SLUG.fullmatch(pid) for pid in player_saves):
                raise ValueError("Invalid player save ID.")
            self.player_saves = {pid: os.path.abspath(path) for pid, path in player_saves.items()}
            primary = session["primary_profile"]
            if ((primary is not None and primary not in self.player_saves) or
                    self.save_dir != self.player_saves.get(primary)):
                raise ValueError("The primary save must match the launch session.")
            self.shared_save_dir = os.path.abspath(shared_save_dir)
            self.avatars_dir = (os.path.abspath(avatars_dir) if avatars_dir else
                                next((p for p in AVATAR_PLACES if os.path.isdir(p)), None))
        elif session is not None or shared_save_dir is not None or player_saves is not None:
            raise ValueError("This game did not opt in to multi-profile sessions.")
        self.man = man
        self.web_runtime = None
        if man.arch == "web":
            if not web_runtime:
                raise RuntimeError("The web runtime is missing.")
            self.web_runtime = os.path.abspath(web_runtime)
        # Standalone probes pass only cache_dir and keep caches under it.
        # Launches without a profile (all-Guest, shader prep) can pass only
        # shared_cache_dir to mount shared shader caches while keeping XDG in /tmp.
        mesa_root = shared_cache_dir or cache_dir
        self.mesa_cache_dir = os.path.join(os.path.abspath(mesa_root), "mesa") if mesa_root else None
        self.shader_cache_dir = (os.path.join(os.path.abspath(mesa_root), "shaders")
                                 if mesa_root and not self.web_runtime else None)
        self.web_cache_dir = (os.path.join(os.path.abspath(mesa_root), "web")
                              if self.web_runtime and mesa_root else None)
        self.xdg_cache_dir = os.path.join(os.path.abspath(cache_dir), "xdg") if cache_dir else None
        self.cache_dirs = tuple(p for p in (
            self.mesa_cache_dir, self.shader_cache_dir, self.web_cache_dir, self.xdg_cache_dir
        ) if p)
        self.data_dir = os.path.abspath(data_dir) if data_dir else None
        self.network = False if self.prepare else (man.internet if network is None else network)
        self.network_lock = threading.Lock()
        self.network_start_lock = threading.Lock()
        self.network_session = None
        self.network_released = False
        self.block_read = self.block_write = None
        self.net_files = {}
        self.net_inode = None
        if gpu_prefixes is None:
            gpu_prefixes = device_profile.load_profile()["gpu"]["env_prefixes"]
        self.pass_prefixes = PASS_PREFIXES + tuple(gpu_prefixes)
        self.fullscreen = fullscreen
        self.frame_trace_path = os.path.abspath(frame_trace_path) if frame_trace_path else None
        self.cap_height = None if self.prepare else (int(cap_height) if cap_height else None)
        self.hardware_snapshot = dict(hardware_snapshot) if isinstance(hardware_snapshot, dict) else None
        self.hardware_fd = None
        self.environ = dict(os.environ if environ is None else environ)
        self.allow_software_gpu = (hardware.software_gpu_allowed(self.environ) if allow_software_gpu is None
                                   else allow_software_gpu)
        self.extra_env = dict(extra_env or {})
        for name in ("COUCHMIX_SESSION_FILE", "COUCHMIX_SHARED_SAVE_DIR",
                     "COUCHMIX_SHADER_CACHE_DIR", "COUCHMIX_PREPARE_SHADERS",
                     "COUCHMIX_HARDWARE_FILE"):
            self.extra_env.pop(name, None)
        web_angle = self.extra_env.pop("COUCHMIX_WEB_ANGLE", self.environ.get("COUCHMIX_WEB_ANGLE"))
        self.web_angle = web_angle if self.web_runtime and web_angle in WEB_ANGLE_BACKENDS else None
        self.web_vulkan_loader = None
        if self.web_angle == "vulkan":
            has_bundled = os.path.exists(os.path.join(self.web_runtime, "libvulkan.so.1"))
            if not has_bundled:
                self.web_vulkan_loader = find_libvulkan()
                if not self.web_vulkan_loader:
                    self.web_angle = None
        budget = self.extra_env.get("COUCHMIX_VRAM_BUDGET", self.environ.get("COUCHMIX_VRAM_BUDGET"))
        self.vram_layer = find_vram_layer() if budget and budget != "0" else None
        self.dri = dri_nodes() if dri is None else list(dri)
        self.bwrap = bwrap
        # The supervisor's jails outlive it: the next supervisor SIGTERMs a
        # game left behind, so it saves (reap_stale).
        self.die_with_parent = die_with_parent
        self.extra_env.pop("LD_PRELOAD", None)
        if self.prepare or man.static_elf or self.web_runtime:
            self.extra_env.pop("COUCHMIX_DEV_TRACE", None)
            self.extra_env.pop("COUCHMIX_CRASH_TRACE", None)
        self.shim = None
        self.dev_trace = self.extra_env.get("COUCHMIX_DEV_TRACE") == "1"
        if self.dev_trace or self.extra_env.get("COUCHMIX_CRASH_TRACE") == "1":
            self.shim = shim or find_shim(self.environ)
            if not self.shim or not os.path.isfile(self.shim):
                self.shim = None
                self.extra_env.pop("COUCHMIX_CRASH_TRACE", None)
        self.uid, self.gid = os.getuid(), os.getgid()
        try:
            self.user = pwd.getpwuid(self.uid).pw_name
        except KeyError:
            self.user = "couch"
        self.fds = []
        self.proxy = None
        self.wayland = None  # the game's security-context socket, until release()
        # bwrap's info fd, read once (read_info): what it has said so far,
        # and one reader at a time.
        self.info_r = None
        self.info_buf = b""
        self.info_lock = threading.Lock()
        self.child_pid = None  # the jail's first process, outside: bwrap's reaper

    def env(self):
        """The game's whole environment."""
        uid = self.uid
        app_id = PREPARE_APP_ID if self.prepare else APP_ID
        e = {}
        for k, v in self.environ.items():
            if k.startswith(self.pass_prefixes) or k in PASS_KEYS:
                e[k] = v
        e.update({
            "HOME": "/save" if self.save_dir or self.man.multi_profile or self.prepare else "/tmp",
            "PATH": "/usr/bin:/bin", "USER": self.user, "LOGNAME": self.user,
            "TMPDIR": "/tmp", "XDG_RUNTIME_DIR": f"/run/user/{uid}",
            # Without persistent caches Mesa and XDG both use /tmp.
            "XDG_CACHE_HOME": "/tmp/.cache",
            "SDL_VIDEO_WAYLAND_WMCLASS": app_id, "SDL_VIDEO_X11_WMCLASS": app_id, "SDL_APP_ID": app_id,
            "SDL_APP_NAME": app_id, "SDL_AUDIO_DEVICE_APP_NAME": app_id,
            # Pads through evdev only: with hidraw, SDL's HIDAPI drivers
            # and couchmix-input would each send pads their own commands.
            "SDL_JOYSTICK_HIDAPI": "0",
            # The bottom face button is A, whatever is printed on it.
            "SDL_GAMECONTROLLER_USE_BUTTON_LABELS": "0",
            # SDL drops pad input without keyboard focus otherwise.
            "SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS": "1",
            # No udev events cross the user namespace: SDL watches
            # /dev/input with inotify instead.
            "SDL_JOYSTICK_DISABLE_UDEV": "1",
            "COUCHMIX_SAVE_DIR": "/save",
        })
        if self.prepare:
            e["COUCHMIX_PREPARE_SHADERS"] = "1"
        if self.data_dir:
            e["COUCHMIX_DATA_DIR"] = "/data"
        if self.man.multi_profile and not self.prepare:
            e["COUCHMIX_SHARED_SAVE_DIR"] = "/shared"
            e["COUCHMIX_SESSION_FILE"] = JAIL_SESSION + "/session.json"
        if self.hardware_snapshot is not None:
            e["COUCHMIX_HARDWARE_FILE"] = JAIL_HARDWARE
        if self.shim:
            e["LD_PRELOAD"] = JAIL_SHIM
        if self.mesa_cache_dir:
            e["MESA_SHADER_CACHE_DIR"] = JAIL_CACHE
            e["MESA_SHADER_CACHE_MAX_SIZE"] = CACHE_MESA_MAX
        if self.shader_cache_dir:
            e["COUCHMIX_SHADER_CACHE_DIR"] = JAIL_SHADER_CACHE
        if self.xdg_cache_dir:
            e["XDG_CACHE_HOME"] = JAIL_XDG_CACHE
        if self.wayland_socket():
            e["WAYLAND_DISPLAY"] = "wayland-0"
            e["XDG_SESSION_TYPE"] = "wayland"
            e.setdefault("SDL_VIDEODRIVER", "wayland")
        # The game's own shared libraries, in its lib/.
        e["LD_LIBRARY_PATH"] = "/app/lib"
        if self.vram_layer:
            e["VK_ADD_IMPLICIT_LAYER_PATH"] = JAIL_VRAM_DIR
            e["COUCHMIX_VRAM_LAYER"] = "1"
        e.update(self.extra_env)
        e.update(self.man.env)  # the manifest can't set any key above (manifest.env_key_allowed)
        if self.web_runtime:
            e["LD_LIBRARY_PATH"] = "/runtime/lib"
            if self.web_angle:
                e["COUCHMIX_WEB_ANGLE"] = self.web_angle
        return e

    def proxy_flags(self):
        app_id = PREPARE_APP_ID if self.prepare else APP_ID
        flags = ["--app-id", app_id, "--hide-cursor"]
        if not self.man.native_scale or self.cap_height:
            flags.append("--hide-scale")
        if self.fullscreen:
            flags.append("--fullscreen")
        if self.prepare:
            flags.append("--prepare")
        if self.cap_height:
            flags += ["--cap-height", str(self.cap_height)]
        if self.frame_trace_path:
            flags += ["--frame-trace", self.frame_trace_path]
        return flags

    def runtime_dir(self):
        return self.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{self.uid}"

    def write_session(self, session):
        """Publish one complete snapshot through the game's read-only directory mount."""
        if self.session_dir is None:
            raise ValueError("There is no live session.")
        # Stage outside the mount, on the same filesystem. A reader sees the old
        # generation or the new one, never a partially written temporary file.
        fd, path = tempfile.mkstemp(dir=self.runtime_dir())
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as staged:
                json.dump(session, staged, ensure_ascii=False)
            os.replace(path, os.path.join(self.session_dir, "session.json"))
        except BaseException:
            os.unlink(path)
            raise
        self.session = session

    def display_socket(self):
        """The compositor's own socket, or None."""
        d = self.environ.get("WAYLAND_DISPLAY")
        if not d:
            return None
        p = d if d.startswith("/") else os.path.join(self.runtime_dir(), d)
        return p if os.path.exists(p) else None

    def wayland_socket(self):
        """The socket the game gets as its wayland-0: its security context's
        once build() has made it (labwc keeps screen capture, a virtual
        keyboard and the like from clients on it)."""
        if self.proxy is not None:
            return self.proxy.path
        return self.display_socket()

    def argv(self, seccomp_fd, passwd_fd, group_fd, info_fd):
        rt = f"/run/user/{self.uid}"
        a = [self.bwrap,
             "--unshare-user", "--unshare-pid", "--unshare-net", "--unshare-ipc", "--unshare-uts",
             "--unshare-cgroup-try", "--disable-userns", "--assert-userns-disabled",
             "--hostname", "couchmix", "--clearenv",
             "--ro-bind", "/usr", "/usr",
             "--symlink", "usr/lib", "/lib", "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin"]
        if self.die_with_parent:
            a.insert(1, "--die-with-parent")
        if os.path.isdir("/usr/lib64"):
            a += ["--symlink", "usr/lib64", "/lib64"]
        for p in ETC:
            a += ["--ro-bind-try", p, p]
        if self.block_read is not None:
            # bwrap also holds a writer. EOF from a crashing supervisor can
            # never release the barrier; only start_network() writes a byte.
            a += ["--block-fd", str(self.block_read), "--sync-fd", str(self.block_write)]
            for path, fd in self.net_files.items():
                a += ["--ro-bind-data", str(fd), path]
        if not self.allow_software_gpu:
            # Hide the system software Vulkan driver even when a game selects
            # its own VK_DRIVER_FILES. Keep the hardware ICDs visible as usual.
            for path in sorted(glob.glob("/usr/share/vulkan/icd.d/lvp_icd*.json")):
                a += ["--ro-bind", "/dev/null", path]
        a += ["--file", str(passwd_fd), "/etc/passwd", "--file", str(group_fd), "/etc/group",
              "--ro-bind", self.root, "/app"]
        if self.web_runtime:
            if (self.web_vulkan_loader and os.path.isdir(self.web_runtime)
                    and not os.path.exists(os.path.join(self.web_runtime, "libvulkan.so.1"))):
                # Electron's bundled ANGLE dlopens /runtime/libvulkan.so.1 next to
                # the binary rather than searching /usr/lib. Mount the console's
                # Vulkan loader there while keeping /runtime read-only.
                a += ["--dir", "/runtime"]
                for entry in sorted(os.listdir(self.web_runtime)):
                    a += ["--ro-bind", os.path.join(self.web_runtime, entry), "/runtime/" + entry]
                a += ["--ro-bind", self.web_vulkan_loader, "/runtime/libvulkan.so.1"]
            else:
                a += ["--ro-bind", self.web_runtime, "/runtime"]
        if self.data_dir:
            a += ["--bind", self.data_dir, "/data"]
        if self.save_dir:
            a += ["--bind", self.save_dir, "/save"]
        elif self.prepare or self.man.multi_profile:
            a += ["--size", str(GUEST_SAVE_BYTES), "--tmpfs", "/save"]
        else:
            a += ["--dir", "/save"]
        if self.man.multi_profile and not self.prepare:
            a += ["--bind", self.shared_save_dir, "/shared"]
            for pid, path in self.player_saves.items():
                a += ["--bind", path, "/saves/" + pid]
        a += ["--size", str(TMP_BYTES), "--tmpfs", "/tmp",
              "--proc", "/proc", "--dev", "/dev",
              "--perms", "1777", "--size", str(SHM_BYTES), "--tmpfs", "/dev/shm"]
        if self.mesa_cache_dir:
            a += ["--bind", self.mesa_cache_dir, JAIL_CACHE]
        if self.shader_cache_dir:
            a += ["--bind", self.shader_cache_dir, JAIL_SHADER_CACHE]
        if self.web_cache_dir:
            # Bind Chromium's GPU shader caches over /save/webdata/* so WebGL2
            # shaders persist across profiles and all-Guest runs without writing
            # cache blobs into player saves.
            for name in WEB_GPU_CACHE_DIRS:
                a += ["--bind", os.path.join(self.web_cache_dir, name), f"/save/webdata/{name}"]
        if self.xdg_cache_dir:
            a += ["--bind", self.xdg_cache_dir, JAIL_XDG_CACHE]
        for node in self.dri:
            a += ["--dev-bind", node, node]
        if self.dri:
            for p in SYSFS:
                a += ["--ro-bind-try", p, p]
        if not self.prepare and os.path.isdir(PADS_DIR):
            a += ["--dev-bind", PADS_DIR, "/dev/input"]
        else:  # no pads to give it: an empty /dev/input, which SDL watches
            a += ["--dir", "/dev/input"]
        a += ["--size", str(RUN_BYTES), "--tmpfs", "/run", "--perms", "0700", "--dir", rt]
        if self.man.multi_profile and not self.prepare:
            a += ["--ro-bind", self.session_dir, JAIL_SESSION]
            if self.avatars_dir:
                a += ["--ro-bind-try", self.avatars_dir, "/run/couchmix/avatars"]
        if self.hardware_fd is not None:
            a += ["--perms", "0444", "--ro-bind-data", str(self.hardware_fd), JAIL_HARDWARE]
        way = self.wayland_socket()
        if way:
            a += ["--ro-bind", way, f"{rt}/wayland-0"]
        # Sound: only PipeWire's PulseAudio socket (pulse/native) is exposed to
        # games (SDL2, SDL3, OpenAL, and libpulse all use or fall back
        # to pulse/native). Raw pipewire-0 is omitted for graph isolation and
        # the loopback bus handles Home-menu fades. Background shader prep
        # gets no audio socket.
        if not self.prepare:
            a += ["--ro-bind-try", os.path.join(self.runtime_dir(), "pulse", "native"), f"{rt}/pulse/native"]
        if self.shim:
            # A store game should still start if an update removes the tracer.
            a += ["--ro-bind" if self.dev_trace else "--ro-bind-try", self.shim, JAIL_SHIM]
        if self.vram_layer:
            library, manifest = self.vram_layer
            a += ["--ro-bind", library, f"/run/couchmix/{VRAM_LIBRARY}",
                  "--ro-bind", manifest, f"{JAIL_VRAM_DIR}/{VRAM_MANIFEST}"]
        # The jail's own root (where /etc's files and the mount points
        # are) read-only too; /tmp, /save, /var/cache/*, /run and /dev
        # stay writable.
        a += ["--remount-ro", "/", "--chdir", "/app"]
        for k, v in sorted(self.env().items()):
            a += ["--setenv", k, v]
        cmd = self.man.prepare_exec() if self.prepare else self.man.host_exec()
        a += ["--seccomp", str(seccomp_fd), "--info-fd", str(info_fd), "--"] + cmd
        return a

    def prepare_cache_dirs(self):
        for path in self.cache_dirs:
            if not os.path.lexists(path):
                os.makedirs(path, exist_ok=True)
            if not stat.S_ISDIR(os.lstat(path).st_mode):
                raise ValueError("The game's cache path must be a directory.")
        if self.web_cache_dir:
            for name in WEB_GPU_CACHE_DIRS:
                sub = os.path.join(self.web_cache_dir, name)
                if not os.path.lexists(sub):
                    os.makedirs(sub, exist_ok=True)
                if not stat.S_ISDIR(os.lstat(sub).st_mode):
                    raise ValueError("The game's web shader cache path must be a directory.")
            if self.save_dir:
                webdata = os.path.join(self.save_dir, "webdata")
                if os.path.lexists(webdata):
                    if not stat.S_ISDIR(os.lstat(webdata).st_mode):
                        raise ValueError("The game's web save path must be a directory.")
                    for name in WEB_GPU_CACHE_DIRS:
                        mount = os.path.join(webdata, name)
                        if os.path.lexists(mount) and not stat.S_ISDIR(os.lstat(mount).st_mode):
                            raise ValueError("The game's web shader cache mount path must be a directory.")

    def build(self):
        """(argv, pass_fds): run argv with these fds inherited. With a
        compositor, the game's Wayland socket is a security context made
        here; release() ends it once the game has. Raises
        wayland.WaylandError if the compositor won't make one, or
        RuntimeError if a requested tool is missing."""
        if self.dev_trace and not self.shim:
            raise RuntimeError("the requested development tracer couchmix-shim.so isn't installed")
        if self.man.multi_profile and not self.prepare:
            for path in (self.shared_save_dir, *self.player_saves.values()):
                os.makedirs(path, exist_ok=True)
                if not stat.S_ISDIR(os.lstat(path).st_mode):
                    raise ValueError("The game's save path must be a directory.")
            if self.session_dir is None:
                self.session_dir = tempfile.mkdtemp(prefix="couchmix-session-", dir=self.runtime_dir())
                self.write_session(self.session)
        if self.data_dir:
            os.makedirs(self.data_dir, mode=0o755, exist_ok=True)
            if not stat.S_ISDIR(os.lstat(self.data_dir).st_mode):
                raise ValueError("the game's downloaded data path must be a directory")
        self.prepare_cache_dirs()
        display = self.display_socket()
        if display and self.wayland is None:
            app_id = PREPARE_APP_ID if self.prepare else APP_ID
            path = os.path.join(self.runtime_dir(), f"{app_id}-{os.getpid()}-{id(self) & 0xFFFFFF:x}.wayland")
            binary = find_wlproxy()
            self.wayland = wayland.SecurityContext.open(display, path, app_id=app_id)
            try:
                self.proxy = wayland.GameProxy.open(binary, self.wayland, self.runtime_dir(), self.proxy_flags())
            except BaseException:
                self.wayland.close()
                self.wayland = None
                raise
        home_dir = "/save" if self.save_dir or self.man.multi_profile or self.prepare else "/tmp"
        passwd = (f"{self.user}:x:{self.uid}:{self.gid}:Couchmix game:{home_dir}:/usr/sbin/nologin\n"
                  "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n").encode()
        group = f"{self.user}:x:{self.gid}:\nnogroup:x:65534:\n".encode()
        sec = seccomp_filter_fd()
        self.fds.append(sec)
        pw = _memfd("couchmix-passwd", passwd)
        self.fds.append(pw)
        gr = _memfd("couchmix-group", group)
        self.fds.append(gr)
        if self.hardware_snapshot is not None:
            hw_bytes = (json.dumps(self.hardware_snapshot, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
            self.hardware_fd = _memfd("couchmix-hardware", hw_bytes)
            self.fds.append(self.hardware_fd)
        self.info_r, info_w = os.pipe()
        self.fds.append(info_w)
        if self.network:
            self.block_read, self.block_write = os.pipe()
            self.fds.append(self.block_read)
            for path, content in (
                ("/etc/resolv.conf", f"nameserver {game_network.DNS}\noptions timeout:1 attempts:2\n"),
                ("/etc/hosts", "127.0.0.1 localhost\n"),
                ("/etc/nsswitch.conf", "hosts: files dns\n"),
            ):
                fd = _memfd("couchmix-" + os.path.basename(path), content.encode())
                self.net_files[path] = fd
                self.fds.append(fd)
        argv = self.argv(sec, pw, gr, info_w)
        fds = list(self.fds)
        if self.network:
            fds.append(self.block_write)  # retained by the supervisor until startup succeeds
        return argv, fds

    def start_network(self):
        """Called after bwrap starts. Failures leave the game behind its barrier."""
        if not self.network:
            return
        # Serialize repeat starts without making release() wait for bwrap
        # or pasta. Only publishing the session and opening the barrier need
        # to be atomic with teardown.
        with self.network_start_lock:
            pid = self.read_info(timeout=5)
            with self.network_lock:
                if self.network_released:
                    raise RuntimeError("this game network session has ended")
                if self.network_session is not None:
                    return
                if pid is None or type(self.net_inode) is not int:
                    raise RuntimeError("bwrap did not identify a private network namespace")
                session = self.network_session = game_network.Session(pid, self.net_inode)
            try:
                session.wait_ready()
                with self.network_lock:
                    if self.network_released:
                        raise RuntimeError("this game network session has ended")
                    os.write(self.block_write, b"1")
                    os.close(self.block_write)
                    self.block_write = None
            except BaseException:
                self._end_network()
                raise

    def wait_network(self):
        """Revoke the TAP even if the reaper itself crashes while the game runs."""
        with self.network_lock:
            session = self.network_session
        if session is None:
            return
        session.process.wait()  # release() may be closing it on another thread
        self._end_network()

    def _end_network(self):
        with self.network_lock:
            self.network_released = True
            session, self.network_session = self.network_session, None
            if self.block_write is not None:
                os.close(self.block_write)
                self.block_write = None
        if session is not None:
            session.close()

    def release(self):
        """The game is over: its Wayland socket goes (and close()), and
        bwrap's info fd unless a reader has it, which closes it as bwrap's
        end goes."""
        self.close()
        try:
            self._end_network()
        finally:
            if self.session_dir is not None:
                shutil.rmtree(self.session_dir, ignore_errors=True)
                self.session_dir = None
            if self.proxy is not None:
                self.proxy.close()
                self.proxy = None
            if self.wayland is not None:
                self.wayland.close()
                self.wayland = None
            if self.info_lock.acquire(blocking=False):
                try:
                    self._close_info()
                finally:
                    self.info_lock.release()

    def close(self):
        """Closes the fds bwrap was given (once it has been started)."""
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = []

    def read_info(self, timeout):
        """The jail's first process's pid outside it, from bwrap's info fd,
        or None if it didn't say within timeout (it failed, or is slow).

        From any thread (the supervisor's find_game, and whatever else asks
        game_pid): one reads at a time, since two readers of the fd would
        each get part of what bwrap wrote, and the others wait for it, up
        to their own timeout. What's read is kept, so a later call goes on
        from it; the fd is closed once bwrap has said, or gone."""
        deadline = time.monotonic() + timeout
        if not self.info_lock.acquire(timeout=max(0.0, timeout)):
            return self.child_pid
        try:
            while self.child_pid is None and self.info_r is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                r, _, _ = select.select([self.info_r], [], [], left)
                if not r:
                    break
                chunk = os.read(self.info_r, 4096)
                if not chunk:  # bwrap's gone, or closed it without a word
                    self._close_info()
                    break
                self.info_buf += chunk
                try:
                    info = json.loads(self.info_buf)
                    self.child_pid = int(info["child-pid"])
                    self.net_inode = info.get("net-namespace")
                except (ValueError, KeyError, TypeError):
                    continue
            if self.child_pid is not None:
                self._close_info()
            return self.child_pid
        finally:
            if self.network_released:  # release() may have found a reader here
                self._close_info()
            self.info_lock.release()

    def _close_info(self):
        """Under info_lock."""
        if self.info_r is not None:
            try:
                os.close(self.info_r)
            except OSError:
                pass
            self.info_r = None

    def game_pid(self, timeout=2.0):
        """The game's pid outside the jail: the only child of bwrap's
        reaper. None if there's none within timeout."""
        deadline = time.monotonic() + timeout
        child = self.read_info(timeout)
        if child is None:
            return None
        while True:
            kids = children(child)
            if kids:
                return kids[0]
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.01)


def children(pid):
    """pid's children, from /proc (the kernel's list, else a scan)."""
    try:
        with open(f"/proc/{pid}/task/{pid}/children") as f:
            return [int(x) for x in f.read().split()]
    except OSError:
        pass
    out = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                stat = f.read()
        except OSError:
            continue
        # comm can hold spaces and parentheses: the fields start after the last ")".
        fields = stat[stat.rfind(")") + 2:].split()
        if len(fields) > 1 and fields[1] == str(pid):
            out.append(int(name))
    return sorted(out)


def exit_reason(rc):
    """bwrap's exit status as (signal number or None, exit code or None):
    bwrap exits 128 + n for a game killed by signal n."""
    if rc is None:
        return None, None
    if rc < 0:
        return -rc, None
    if 128 < rc < 128 + 65:
        return rc - 128, None
    return None, rc
