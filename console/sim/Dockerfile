# Headless stand-in for the Pi: Debian trixie arm64 (what current Raspberry Pi
# OS is built on), the couchmix-1 runtime's libraries, the runner's jail
# (bubblewrap, python3-seccomp) and Wayland proxy, labwc on the headless wlroots
# backend, and software GL. Good for checking that the pieces fit together,
# for building and running native game folders against the console's libraries.
#
#   docker build --platform linux/arm64 -t couchmix-sim -f sim/Dockerfile .     (from console/)
#
# Use the host architecture for Qt-only tests, or linux/arm64 to run native games.

FROM debian:trixie

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl make gcc libc6-dev pkg-config \
      libpipewire-0.3-dev libsdl2-dev libsdl3-dev libsdl3-image-dev libsdl3-ttf-dev libgles-dev libegl-dev \
      labwc wlrctl grim \
      libgl1-mesa-dri libegl-mesa0 libgles2 \
      python3 python3-dbus-fast python3-evdev python3-seccomp fonts-dejavu-core \
      bubblewrap passt libnftables1 iproute2 procps psmisc \
    && rm -rf /var/lib/apt/lists/*

COPY setup/steps/packages.sh /tmp/couchmix-packages.sh
RUN bash -c '. /tmp/couchmix-packages.sh && apt-get update \
      && apt-get install -y --no-install-recommends "${PKGS_RUNTIME[@]}"' \
    && rm -rf /var/lib/apt/lists/* /tmp/couchmix-packages.sh

# Install the native helpers for suites that mount the source tree read-only.
COPY runner/shim.c runner/audio_fader.c runner/wlproxy.c runner/hw_bench.c runner/vram_layer.c runner/VkLayer_couchmix_vram.json runner/Makefile /build/shim/
RUN make -C /build/shim all \
    && install -D -m 755 /build/shim/couchmix-wlproxy /usr/local/lib/couchmix/couchmix-wlproxy \
    && install -D -m 755 /build/shim/couchmix-audio-fader /usr/local/lib/couchmix/couchmix-audio-fader \
    && install -D -m 755 /build/shim/couchmix-hw-bench /usr/local/lib/couchmix/couchmix-hw-bench \
    && install -m 644 /build/shim/libVkLayer_couchmix_vram.so /build/shim/VkLayer_couchmix_vram.json /usr/local/lib/couchmix/ \
    && install -D -m 644 /build/shim/couchmix-shim.so /usr/local/lib/couchmix/couchmix-shim.so
RUN useradd -m couch
USER couch
WORKDIR /home/couch
