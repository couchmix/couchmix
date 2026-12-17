# Real PipeWire, pipewire-pulse, and WirePlumber from trixie (the Pi's), to
# check couchmix-system's sound against the real pw-dump, wpctl, and
# pulse/native hardening rather than a fake. From the repo root:
#
#   docker build -t couchmix-pipewire-test system/sim/pipewire
#   docker run --rm -v "$PWD/system":/system:ro -v "$PWD":/repo:ro couchmix-pipewire-test sh /system/sim/pipewire/check.sh
FROM debian:trixie
# The _apt group may be unmapped under nested rootless Podman.
RUN apt-get -o APT::Sandbox::User=root update \
    && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends \
      libspa-0.2-bluetooth python3-dbus-fast \
      pipewire pipewire-bin pipewire-pulse wireplumber pulseaudio-utils dbus python3 coreutils procps gcc libc6-dev libpipewire-0.3-dev \
    && rm -rf /var/lib/apt/lists/*
