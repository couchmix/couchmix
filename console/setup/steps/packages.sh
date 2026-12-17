# Packages (see lib.sh). The launcher's own (PySide6, Qt Quick) are in
# launcher/packages.txt, which the image builder installs.

# The couchmix-1 runtime provides trixie's versions of these libraries.
# Native games ship any other libraries they need in lib/.
# https://developer.couchmix.gg/docs/reference/runtime/#shared-libraries
PKGS_RUNTIME=(
  libsdl2-2.0-0 libsdl2-image-2.0-0 libsdl2-mixer-2.0-0 libsdl2-ttf-2.0-0 libsdl2-net-2.0-0
  libsdl3-0 libsdl3-image0 libsdl3-ttf0
  libegl1 libgles2 libegl-mesa0 libgl1-mesa-dri libgbm1 libvulkan1 mesa-vulkan-drivers
  libgl1 libopengl0 libglu1-mesa
  # libpipewire-0.3-0t64 stays here even though games only receive pulse/native:
  # libsdl3-0 and libopenal1 link against it at load time before falling back
  # to PulseAudio.
  libopenal1 libpipewire-0.3-0t64 libdecor-0-0 libwayland-egl1 libasound2t64 libpulse0 libxkbcommon0
  # What GLFW links on Linux (and engines built on it): X11 even on
  # Wayland, and OpenGL ES 1 beside 2. Listed for themselves: games
  # count on them, whatever else pulls them in.
  libx11-6 libxext6 libxi6 libgles1
)
# What the console runs on. The image has these.
PKGS_CONSOLE=(
  ca-certificates rsync iproute2
  labwc wlrctl wlr-randr wlopm grim
  python3 python3-evdev python3-dbus-fast fonts-dejavu-core
  pipewire pipewire-pulse wireplumber pipewire-bin libspa-0.2-bluetooth
  bluez
  bubblewrap python3-seccomp passt libnftables1
  # addr2line: the supervisor symbolizes a local game's crash for couchmix dev.
  binutils
  "${PKGS_RUNTIME[@]}"
)
PKGS_BUILD=(make gcc libc6-dev libpipewire-0.3-dev)
