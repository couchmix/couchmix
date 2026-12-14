# Each native Debian image includes the cross toolchain for the other console CPU.
ARG DEBIAN=docker.io/library/debian:trixie-slim
# The CLI, built from this checkout, so the image's couchmix check and pack
# validate exactly as this revision's console does.
FROM ${DEBIAN} AS cli
ARG COUCHMIX_VERSION=development
RUN apt-get -o APT::Sandbox::User=root update \
 && apt-get -o APT::Sandbox::User=root install -y --no-install-recommends python3 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY dev/ dev/
COPY console/library/__init__.py console/library/catalog.py console/library/itch.py console/library/itch_catalog.py console/library/registry.py console/library/release_assets.py console/library/
COPY console/runner/__init__.py console/runner/manifest.py console/runner/architecture.py console/runner/oars.py console/runner/
COPY console/supervisor/guest_agent.py console/supervisor/
COPY console/updater/__init__.py console/updater/artifacts.py console/updater/slots.py console/updater/
COPY image/update-keys/update-signers image/update-keys/
RUN python3 dev/build-zipapp.py --version "$COUCHMIX_VERSION" -o /couchmix

FROM ${DEBIAN} AS tools
LABEL org.opencontainers.image.title="Couchmix SDK" \
      org.opencontainers.image.description="Build, check and release native Linux arm64 and amd64 games for Couchmix (v1 runtime, Debian trixie)" \
      org.opencontainers.image.source="https://github.com/couchmix/couchmix" \
      org.opencontainers.image.vendor="Weldloop LLC" \
      org.opencontainers.image.licenses="MIT"
ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8

# The -dev packages of the couchmix-1 runtime: what console/setup/steps/
# packages.sh installs on the console as PKGS_RUNTIME, at the same versions.
# Then one set of names on both variants (on arm64 they're the native
# tools), a CMake toolchain file, and git's safe.directory: container jobs
# run as root over a workspace that the runner's user owns.
RUN set -eu; \
    apt="apt-get -o APT::Sandbox::User=root"; \
    dev="libsdl2-dev libsdl2-image-dev libsdl2-mixer-dev libsdl2-ttf-dev libsdl2-net-dev \
         libsdl3-dev libsdl3-image-dev libsdl3-ttf-dev \
         libegl-dev libgles-dev libgl-dev libopengl-dev libglu1-mesa-dev libgbm-dev libvulkan-dev \
         libopenal-dev libpipewire-0.3-dev libpulse-dev libasound2-dev \
         libwayland-dev libdecor-0-dev libxkbcommon-dev libx11-dev libxext-dev libxi-dev"; \
    tools="ca-certificates curl file gh git make cmake ninja-build pkgconf python3 xz-utils unzip zip \
           gcc g++ libc6-dev libwayland-bin wayland-protocols"; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
      amd64) target=arm64; triple=aarch64-linux-gnu ;; \
      arm64) target=amd64; triple=x86_64-linux-gnu ;; \
      *) echo "Unsupported SDK host architecture: $arch" >&2; exit 1 ;; \
    esac; \
    dpkg --add-architecture "$target"; \
    gcc_suffix=$(echo "$triple" | tr '_' '-'); \
    pkgs="$tools $dev gcc-$gcc_suffix g++-$gcc_suffix"; \
    for p in $dev; do pkgs="$pkgs $p:$target"; done; \
    $apt update; \
    $apt install -y --no-install-recommends $pkgs; \
    rm -rf /var/lib/apt/lists/*; \
    git config --system --add safe.directory '*'

RUN set -eu; \
    native=$(gcc -dumpmachine); \
    for triple in aarch64-linux-gnu x86_64-linux-gnu; do \
        wrapper=/usr/local/bin/$triple-pkg-config; \
        if [ "$triple" = "$native" ]; then \
            ln -s "$(command -v pkg-config)" "$wrapper"; \
        else \
            printf '%s\n' '#!/bin/sh' "triple=$triple" \
                'export PKG_CONFIG_LIBDIR="${PKG_CONFIG_LIBDIR:-/usr/local/lib/$triple/pkgconfig:/usr/lib/$triple/pkgconfig:/usr/share/pkgconfig}"' \
                'exec pkg-config "$@"' > "$wrapper"; \
            chmod 755 "$wrapper"; \
        fi; \
    done

COPY dev/sdk/*-linux-gnu.cmake /usr/local/share/couchmix/
ENV CC_aarch64_unknown_linux_gnu=aarch64-linux-gnu-gcc \
    CXX_aarch64_unknown_linux_gnu=aarch64-linux-gnu-g++ \
    PKG_CONFIG_aarch64_unknown_linux_gnu=aarch64-linux-gnu-pkg-config \
    CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_LINKER=aarch64-linux-gnu-gcc \
    CARGO_TARGET_AARCH64_UNKNOWN_LINUX_GNU_RUSTFLAGS="-C link-arg=-Wl,-z,max-page-size=16384" \
    CC_x86_64_unknown_linux_gnu=x86_64-linux-gnu-gcc \
    CXX_x86_64_unknown_linux_gnu=x86_64-linux-gnu-g++ \
    PKG_CONFIG_x86_64_unknown_linux_gnu=x86_64-linux-gnu-pkg-config \
    CARGO_TARGET_X86_64_UNKNOWN_LINUX_GNU_LINKER=x86_64-linux-gnu-gcc \
    COUCHMIX_SDK=v1

FROM tools AS sdk-arm64
LABEL io.couchmix.sdk.cross-target=amd64
ENV COUCHMIX_ARCH=arm64 \
    LDFLAGS="-Wl,-z,max-page-size=16384" \
    CMAKE_TOOLCHAIN_FILE=/usr/local/share/couchmix/aarch64-linux-gnu.cmake

FROM tools AS sdk-amd64
LABEL io.couchmix.sdk.cross-target=arm64
ENV COUCHMIX_ARCH=amd64

FROM sdk-${TARGETARCH}
COPY --from=cli /couchmix /usr/local/bin/couchmix
