#!/bin/sh
# Start labwc on the headless wlroots backend inside the sim container and
# print the environment other processes need. Source it:  . sim/start-labwc.sh
export XDG_RUNTIME_DIR=/tmp/xdg
mkdir -p "$XDG_RUNTIME_DIR" && chmod 700 "$XDG_RUNTIME_DIR"
export WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1
export LIBGL_ALWAYS_SOFTWARE=1
mkdir -p "$HOME/.config/labwc"
cp "${CONSOLE:-/console}/setup/labwc/rc.xml" "$HOME/.config/labwc/rc.xml"
labwc > /tmp/labwc.log 2>&1 &
for _ in $(seq 1 50); do
  [ -S "$XDG_RUNTIME_DIR/wayland-0" ] && break
  sleep 0.1
done
export WAYLAND_DISPLAY=wayland-0
export SDL_VIDEODRIVER=wayland
# No sound server in the container.
export SDL_AUDIODRIVER=dummy
echo "labwc up: WAYLAND_DISPLAY=$WAYLAND_DISPLAY"
