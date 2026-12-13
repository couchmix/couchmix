"""Native driver queries for the short-lived runner.hardware subprocess."""

import ctypes as C
import fcntl
import glob
from dataclasses import dataclass
import os
from pathlib import Path
import re
import struct

from runner.hardware import version_key

DRM_IOCTL_GET_CAP = 0xC010640C
DRM_CAP_SYNCOBJ_TIMELINE = 0x14
MSM_DRM_DRIVERS = frozenset({"msm", "msm_dpu"})
VK_SUBMIT_TIMEOUT_NS = 1_000_000_000
VK_RESULT_NAMES = {
    2: "VK_TIMEOUT",
    -1: "VK_ERROR_OUT_OF_HOST_MEMORY",
    -2: "VK_ERROR_OUT_OF_DEVICE_MEMORY",
    -3: "VK_ERROR_INITIALIZATION_FAILED",
    -4: "VK_ERROR_DEVICE_LOST",
    -7: "VK_ERROR_EXTENSION_NOT_PRESENT",
    -8: "VK_ERROR_FEATURE_NOT_PRESENT",
    -9: "VK_ERROR_INCOMPATIBLE_DRIVER",
}


@dataclass
class Device:
    api: str
    version: str
    name: str
    software: bool
    max_texture: int = 0
    submit_error: str | None = None


def msm_lacks_syncobj_timeline(sys_root="/sys", dev_root="/dev"):
    """True when an active msm/msm_dpu render node lacks DRM_CAP_SYNCOBJ_TIMELINE.

    Linux 6.18's drm/msm supports MSM_PARAM_EN_VM_BIND without advertising
    DRIVER_SYNCOBJ_TIMELINE; Mesa 26.1 Turnip then attaches timeline points
    to VM_BIND submits and fails every fenced submit with -EOPNOTSUPP.
    """
    drm = Path(sys_root) / "class/drm"
    try:
        nodes = sorted(drm.glob("renderD*"))
    except OSError:
        return False
    for node in nodes:
        try:
            driver = (node / "device/driver").readlink().name
        except OSError:
            continue
        if driver not in MSM_DRM_DRIVERS:
            continue
        dev_path = Path(dev_root) / "dri" / node.name
        fd = -1
        try:
            fd = os.open(dev_path, os.O_RDWR | os.O_CLOEXEC)
            buf = bytearray(struct.pack("QQ", DRM_CAP_SYNCOBJ_TIMELINE, 0))
            fcntl.ioctl(fd, DRM_IOCTL_GET_CAP, buf)
            _, value = struct.unpack("QQ", buf)
            if value == 0:
                return True
        except OSError:
            continue
        finally:
            if fd >= 0:
                os.close(fd)
    return False


def _library(soname):
    try:
        return C.CDLL(soname)
    except OSError:
        return None


def _bind(lib, name, result, *args):
    function = getattr(lib, name)
    function.restype = result
    function.argtypes = args
    return function


# The EGL entry points take opaque handles, EGLint (32 bits), and EGLBoolean (uint).
Handle = C.c_void_p
Int = C.c_int32
UInt = C.c_uint32
Ints = C.POINTER(Int)
Handles = C.POINTER(Handle)
EGL_NONE = 0x3038


def attrs(*pairs):
    return (Int * (len(pairs) + 1))(*pairs, EGL_NONE)


class EGLFailure(RuntimeError):
    """A driver could support this API but failed to return usable evidence."""


class EGL:
    def __init__(self, lib):
        self.error = _bind(lib, "eglGetError", Int)
        self.get_proc = _bind(lib, "eglGetProcAddress", Handle, C.c_char_p)
        self.get_display = _bind(lib, "eglGetDisplay", Handle, Handle)
        self.init = _bind(lib, "eglInitialize", UInt, Handle, Ints, Ints)
        self.terminate = _bind(lib, "eglTerminate", UInt, Handle)
        self.bind_api = _bind(lib, "eglBindAPI", UInt, UInt)
        self.choose = _bind(lib, "eglChooseConfig", UInt, Handle, Ints, Handles, Int, Ints)
        self.create = _bind(lib, "eglCreateContext", Handle, Handle, Handle, Handle, Ints)
        self.destroy = _bind(lib, "eglDestroyContext", UInt, Handle, Handle)
        self.current = _bind(lib, "eglMakeCurrent", UInt, Handle, Handle, Handle, Handle)
        self.pbuffer = _bind(lib, "eglCreatePbufferSurface", Handle, Handle, Handle, Ints)
        self.destroy_surface = _bind(lib, "eglDestroySurface", UInt, Handle, Handle)

    def extension(self, name, result, *args):
        ptr = self.get_proc(name.encode("ascii"))
        return C.CFUNCTYPE(result, *args)(ptr) if ptr else None

    def displays(self):
        platform_display = self.extension("eglGetPlatformDisplayEXT", Handle, UInt, Handle, Ints)
        query = self.extension("eglQueryDevicesEXT", UInt, Int, Handles, Ints)
        extensions = self.extension("eglQueryDeviceStringEXT", C.c_char_p, Handle, Int)
        if platform_display:
            count = Int()
            if query and query(0, None, C.byref(count)) and count.value:
                devices = (Handle * count.value)()
                if query(len(devices), devices, C.byref(count)):
                    for device in devices[:count.value]:
                        ext = extensions(device, 0x3055) if extensions else None  # EGL_EXTENSIONS
                        software = b"EGL_MESA_device_software" in (ext or b"").split()
                        yield platform_display(0x313F, device, None), software, "device"  # EGL_PLATFORM_DEVICE_EXT
            if os.environ.get("WAYLAND_DISPLAY"):
                # Use the compositor-selected render device too (split display/render SoCs).
                yield platform_display(0x31D8, None, None), False, "wayland"  # EGL_PLATFORM_WAYLAND_KHR
            yield platform_display(0x31DD, None, None), False, "surfaceless"  # EGL_PLATFORM_SURFACELESS_MESA
        yield self.get_display(None), False, "default"

    def check_failure(self, operation):
        # Unsupported configurations/versions (BAD_MATCH, BAD_ATTRIBUTE, etc.)
        # are ordinary negative answers. Resource, permission and driver loss
        # make a negative answer unreliable.
        error = self.error()
        if error in (0x3001, 0x3002, 0x3003, 0x300E):  # NOT_INITIALIZED, BAD_ACCESS, BAD_ALLOC, CONTEXT_LOST
            raise EGLFailure(f"{operation} failed with EGL error {error:#x}")

    def context(self, display, renderable, attributes, gl, api, software):
        # A surfaceless context needs no surface bits. Specify zero explicitly:
        # EGL defaults to window-capable configs, which excludes device-only EGL.
        # Wayland may expose only window configs. Request a pbuffer-capable
        # config separately if surfaceless binding fails.
        for surface_bits in (0, 1):  # EGL_PBUFFER_BIT = 1
            config, count = Handle(), Int()
            if not self.choose(display, attrs(0x3033, surface_bits, 0x3040, renderable),
                               C.byref(config), 1, C.byref(count)):
                self.check_failure("eglChooseConfig")
                continue
            if not count.value:
                continue
            ctx = self.create(display, config, None, attributes)
            if not ctx:
                self.check_failure("eglCreateContext")
                continue
            surface = None
            try:
                if surface_bits:
                    surface = self.pbuffer(display, config, attrs(0x3057, 1, 0x3056, 1))  # width, height
                    if not surface:
                        self.check_failure("eglCreatePbufferSurface")
                        continue
                if self.current(display, surface, surface, ctx):
                    return gl_device(gl, api, software)
                self.check_failure("eglMakeCurrent")
            finally:
                self.current(display, None, None, None)
                if surface:
                    self.destroy_surface(display, surface)
                self.destroy(display, ctx)
        return None


def gl_device(gl, api, software):
    """Read the capabilities of the current context."""
    get_string = _bind(gl, "glGetString", C.c_char_p, UInt)
    renderer = (get_string(0x1F01) or b"").decode("utf-8", "replace")
    version = re.match(rb"(?:OpenGL ES(?:-[A-Z]+)? )?(\d+\.\d+)", get_string(0x1F02) or b"")
    if not version or not renderer:
        raise EGLFailure("glGetString returned no renderer or version from a current context")
    texture_size = Int()
    _bind(gl, "glGetIntegerv", None, UInt, Ints)(0x0D33, C.byref(texture_size))
    software = software or any(s in renderer.lower() for s in ("llvmpipe", "softpipe", "swrast", "swiftshader"))
    return Device(api, version[1].decode(), renderer, software, texture_size.value)


def egl_devices(allow_software=False):
    lib = _library("libEGL.so.1")
    if not lib:
        return
    egl = EGL(lib)
    gles, gl = _library("libGLESv2.so.2"), _library("libGL.so.1")
    seen = set()
    initialized = usable = physical_error = platform_error = False
    for display, software, origin in egl.displays():
        if display and display in seen:
            continue
        seen.add(display)
        if not display or not egl.init(display, None, None):
            # Default display initialization can legitimately fail with no X
            # server. A GPU explicitly enumerated by EGL is stronger evidence.
            physical_error |= origin == "device" and not software
            platform_error |= bool(display) and origin in ("wayland", "surfaceless")
            continue
        initialized = True
        try:
            if gles and egl.bind_api(0x30A0):  # EGL_OPENGL_ES_API
                for renderable, major in ((0x40, 3), (4, 2)):
                    record = egl.context(display, renderable, attrs(0x3098, major), gles, "gles", software)
                    if record:
                        usable |= allow_software or not record.software
                        yield record
                        break
            if gl and egl.bind_api(0x30A2):  # EGL_OPENGL_API
                # Default compatibility contexts can stop at 3.0 while core contexts expose 4.x.
                core = attrs(0x3098, 3, 0x30FB, 2, 0x30FD, 1)
                for profile in (core, attrs()):
                    record = egl.context(display, 8, profile, gl, "gl", software)
                    if record:
                        usable |= allow_software or not record.software
                        yield record
        finally:
            egl.terminate(display)
    drm_failure = (platform_error or not initialized) and glob.glob("/dev/dri/renderD*")
    if not usable and (physical_error or drm_failure):
        raise EGLFailure("EGL could not initialize a display for the available render device")


class VkInstanceCreateInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle), ("flags", UInt), ("pApplicationInfo", Handle),
                ("enabledLayerCount", UInt), ("ppEnabledLayerNames", Handle),
                ("enabledExtensionCount", UInt), ("ppEnabledExtensionNames", Handle)]


class VkQueueFamilyProperties(C.Structure):
    _fields_ = [("queueFlags", UInt), ("queueCount", UInt), ("timestampValidBits", UInt),
                ("minImageTransferGranularity", UInt * 3)]


class VkDeviceQueueCreateInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle), ("flags", UInt),
                ("queueFamilyIndex", UInt), ("queueCount", UInt), ("pQueuePriorities", C.POINTER(C.c_float))]


class VkDeviceCreateInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle), ("flags", UInt),
                ("queueCreateInfoCount", UInt), ("pQueueCreateInfos", C.POINTER(VkDeviceQueueCreateInfo)),
                ("enabledLayerCount", UInt), ("ppEnabledLayerNames", Handle),
                ("enabledExtensionCount", UInt), ("ppEnabledExtensionNames", Handle),
                ("pEnabledFeatures", Handle)]


class VkCommandPoolCreateInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle), ("flags", UInt), ("queueFamilyIndex", UInt)]


class VkCommandBufferAllocateInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle), ("commandPool", C.c_uint64),
                ("level", UInt), ("commandBufferCount", UInt)]


class VkCommandBufferBeginInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle), ("flags", UInt), ("pInheritanceInfo", Handle)]


class VkFenceCreateInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle), ("flags", UInt)]


class VkSubmitInfo(C.Structure):
    _fields_ = [("sType", UInt), ("pNext", Handle),
                ("waitSemaphoreCount", UInt), ("pWaitSemaphores", Handle), ("pWaitDstStageMask", Handle),
                ("commandBufferCount", UInt), ("pCommandBuffers", Handles),
                ("signalSemaphoreCount", UInt), ("pSignalSemaphores", Handle)]


def _vk_err(step, status):
    name = VK_RESULT_NAMES.get(status)
    return f"{step} returned {name} ({status})" if name else f"{step} returned {status}"


def _vulkan_submit_check(lib, physical_device):
    """Exercise an empty fenced queue submit to verify the Vulkan driver actually executes."""
    get_qfp = _bind(lib, "vkGetPhysicalDeviceQueueFamilyProperties", None,
                    Handle, C.POINTER(UInt), C.POINTER(VkQueueFamilyProperties))
    create_device = _bind(lib, "vkCreateDevice", Int, Handle, C.POINTER(VkDeviceCreateInfo), Handle, Handles)
    destroy_device = _bind(lib, "vkDestroyDevice", None, Handle, Handle)
    get_queue = _bind(lib, "vkGetDeviceQueue", None, Handle, UInt, UInt, Handles)
    create_pool = _bind(lib, "vkCreateCommandPool", Int,
                        Handle, C.POINTER(VkCommandPoolCreateInfo), Handle, C.POINTER(C.c_uint64))
    destroy_pool = _bind(lib, "vkDestroyCommandPool", None, Handle, C.c_uint64, Handle)
    alloc_cb = _bind(lib, "vkAllocateCommandBuffers", Int,
                     Handle, C.POINTER(VkCommandBufferAllocateInfo), Handles)
    begin_cb = _bind(lib, "vkBeginCommandBuffer", Int, Handle, C.POINTER(VkCommandBufferBeginInfo))
    end_cb = _bind(lib, "vkEndCommandBuffer", Int, Handle)
    create_fence = _bind(lib, "vkCreateFence", Int,
                         Handle, C.POINTER(VkFenceCreateInfo), Handle, C.POINTER(C.c_uint64))
    destroy_fence = _bind(lib, "vkDestroyFence", None, Handle, C.c_uint64, Handle)
    queue_submit = _bind(lib, "vkQueueSubmit", Int, Handle, UInt, C.POINTER(VkSubmitInfo), C.c_uint64)
    wait_fences = _bind(lib, "vkWaitForFences", Int, Handle, UInt, C.POINTER(C.c_uint64), UInt, C.c_uint64)

    qcount = UInt()
    get_qfp(physical_device, C.byref(qcount), None)
    if not qcount.value:
        return "vkGetPhysicalDeviceQueueFamilyProperties returned 0 queue families"
    qprops = (VkQueueFamilyProperties * qcount.value)()
    get_qfp(physical_device, C.byref(qcount), qprops)
    qfi = None
    for idx in range(qcount.value):
        if qprops[idx].queueCount and (qprops[idx].queueFlags & 0x3):  # GRAPHICS | COMPUTE
            qfi = idx
            break
    if qfi is None:
        for idx in range(qcount.value):
            if qprops[idx].queueCount:
                qfi = idx
                break
    if qfi is None:
        return "no usable Vulkan queue family"

    prio = C.c_float(1.0)
    qinfo = VkDeviceQueueCreateInfo(sType=2, queueFamilyIndex=qfi, queueCount=1, pQueuePriorities=C.pointer(prio))
    dinfo = VkDeviceCreateInfo(sType=3, queueCreateInfoCount=1, pQueueCreateInfos=C.pointer(qinfo))
    device = Handle()
    status = create_device(physical_device, C.byref(dinfo), None, C.byref(device))
    if status != 0:
        return _vk_err("vkCreateDevice", status)
    pool = C.c_uint64()
    fence = C.c_uint64()
    try:
        queue = Handle()
        get_queue(device, qfi, 0, C.byref(queue))
        status = create_pool(device, C.byref(VkCommandPoolCreateInfo(sType=39, queueFamilyIndex=qfi)),
                             None, C.byref(pool))
        if status != 0:
            return _vk_err("vkCreateCommandPool", status)
        cb = Handle()
        status = alloc_cb(device, C.byref(VkCommandBufferAllocateInfo(
            sType=40, commandPool=pool.value, level=0, commandBufferCount=1)), C.byref(cb))
        if status != 0:
            return _vk_err("vkAllocateCommandBuffers", status)
        status = begin_cb(cb, C.byref(VkCommandBufferBeginInfo(sType=42)))
        if status != 0:
            return _vk_err("vkBeginCommandBuffer", status)
        status = end_cb(cb)
        if status != 0:
            return _vk_err("vkEndCommandBuffer", status)
        status = create_fence(device, C.byref(VkFenceCreateInfo(sType=8)), None, C.byref(fence))
        if status != 0:
            return _vk_err("vkCreateFence", status)
        submit = VkSubmitInfo(sType=4, commandBufferCount=1, pCommandBuffers=C.pointer(cb))
        status = queue_submit(queue, 1, C.byref(submit), fence.value)
        if status != 0:
            return _vk_err("vkQueueSubmit", status)
        status = wait_fences(device, 1, C.byref(fence), 1, VK_SUBMIT_TIMEOUT_NS)
        if status != 0:
            return _vk_err("vkWaitForFences", status)
        return None
    finally:
        if fence.value:
            destroy_fence(device, fence.value, None)
        if pool.value:
            destroy_pool(device, pool.value, None)
        destroy_device(device, None)


def vulkan_devices():
    lib = _library("libvulkan.so.1")
    if not lib:
        return
    create = _bind(lib, "vkCreateInstance", Int, C.POINTER(VkInstanceCreateInfo), Handle, Handles)
    enumerate_devices = _bind(lib, "vkEnumeratePhysicalDevices", Int, Handle, C.POINTER(UInt), Handles)
    properties = _bind(lib, "vkGetPhysicalDeviceProperties", None, Handle, Handle)
    destroy = _bind(lib, "vkDestroyInstance", None, Handle, Handle)
    instance = Handle()
    status = create(C.byref(VkInstanceCreateInfo(sType=1)), None, C.byref(instance))
    if status == -9:  # VK_ERROR_INCOMPATIBLE_DRIVER, e.g. the loader with no ICD
        return
    if status != 0:
        raise RuntimeError(f"vkCreateInstance returned {status}")
    try:
        count = UInt()
        status = enumerate_devices(instance, C.byref(count), None)
        if status != 0:
            raise RuntimeError(f"vkEnumeratePhysicalDevices returned {status}")
        if not count.value:
            return
        devices = (Handle * count.value)()
        status = enumerate_devices(instance, C.byref(count), devices)
        if status != 0:
            raise RuntimeError(f"vkEnumeratePhysicalDevices returned {status}")
        for device in devices[:count.value]:
            # VkPhysicalDeviceProperties has a fixed ABI. Reserve aligned space
            # for the whole structure and read its five leading uint32s and name.
            buf = (C.c_uint64 * 512)()
            properties(device, buf)
            prefix = C.cast(buf, C.POINTER(UInt))
            version = f"{(prefix[0] >> 22) & 127}.{(prefix[0] >> 12) & 1023}"
            name = C.string_at(C.addressof(buf) + 20, 256).split(b"\0", 1)[0].decode("utf-8", "replace")
            submit_error = _vulkan_submit_check(lib, device)
            yield Device("vulkan", version, name, prefix[4] == 4, submit_error=submit_error)  # VK_PHYSICAL_DEVICE_TYPE_CPU
    finally:
        destroy(instance, None)


def detect(allow_software, errors=None):
    """Prefer real devices, then the highest version of each API."""
    best = {}
    failed = {}
    for devices in (egl_devices(allow_software), vulkan_devices()):
        for device in devices:
            if device.software and not allow_software:
                continue
            if device.submit_error:
                if device.api not in failed or not device.software:
                    failed[device.api] = f"{device.name}: {device.submit_error}"
                continue
            current = best.get(device.api)
            if current is None or ((not device.software, version_key(device.version)) >
                                   (not current.software, version_key(current.version))):
                best[device.api] = device
    if errors is not None:
        for api, detail in failed.items():
            if api not in best:
                errors[api] = detail
    return best
