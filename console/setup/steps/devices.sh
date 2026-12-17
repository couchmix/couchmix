step_device_groups() {
  # The supervisor, couchmix-input, the runner and the launcher read the
  # pads' event nodes, and the launcher the power button's: root:input
  # 0660, and uaccess covers only joysticks. video, render, audio and netdev
  # come pre-populated on Raspberry Pi OS's pi user, so non-Pi bases need
  # them added explicitly when present.
  local g
  for g in input video render audio netdev; do
    if getent group "$g" > /dev/null && ! id -nG "$CM_USER" | grep -qw "$g"; then
      usermod -aG "$g" "$CM_USER"
    fi
  done
}

step_pad_touchpads() {
  say "pad touchpads are not a mouse"
  # hid-playstation gives each DualShock 4 and DualSense touchpad its own input
  # device, and libinput (labwc) would turn it into a pointer over the game,
  # with clicks going to whatever window is under it.
  echo 'SUBSYSTEM=="input", KERNEL=="event*", ATTRS{name}=="*Controller Touchpad", ENV{LIBINPUT_IGNORE_DEVICE}="1"' \
    > /etc/udev/rules.d/61-couchmix-pad-touchpad.rules
}

step_virtual_pads() {
  say "a game's pads: couchmix-input's clones, in /dev/couchmix-pads"
  # couchmix-input clones each pad a game plays with through uinput, on
  # every console, so /dev/uinput is the input group's (a game never sees
  # it: its jail's /dev has no uinput). Each clone's node is made again in
  # /dev/couchmix-pads (couchmix-pad-node), which is a game's /dev/input.
  echo 'KERNEL=="uinput", GROUP="input", MODE="0660", OPTIONS+="static_node=uinput"' \
    > /etc/udev/rules.d/60-couchmix-uinput.rules
  echo uinput > /etc/modules-load.d/couchmix-uinput.conf
  # setgid input: a node made in it is the input group's at once (couchmix-pad-node).
  echo 'd /dev/couchmix-pads 2755 root input -' > /etc/tmpfiles.d/couchmix-pads.conf
  install -D -m 755 "$CONSOLE/setup/udev/couchmix-pad-node" /usr/local/libexec/couchmix-pad-node
  install -m 644 "$CONSOLE/setup/udev/71-couchmix-pads.rules" /etc/udev/rules.d/71-couchmix-pads.rules
}

step_pad_leds() {
  say "pad LEDs show the player number"
  # couchmix-input writes each pad's player LEDs (and a DualShock 4's lightbar)
  # from its slot. The kernel creates the LED files root-only.
  cat <<'RULES' > /etc/udev/rules.d/62-couchmix-pad-leds.rules
SUBSYSTEM=="leds", KERNEL=="*:player-*", RUN+="/bin/chgrp -- input '/sys%p/brightness'", RUN+="/bin/chmod -- g+w '/sys%p/brightness'"
SUBSYSTEM=="leds", KERNEL=="input*:red|input*:green|input*:blue", RUN+="/bin/chgrp -- input '/sys%p/brightness'", RUN+="/bin/chmod -- g+w '/sys%p/brightness'"
RULES
}

step_switch_hidraw() {
  say "Switch pads' rumble through hidraw"
  # hid-nintendo holds each rumble packet back until three input reports have
  # come 8-17 ms apart. The 8BitDo's come four at a time every 40 ms, so every
  # packet waits ~5 s. couchmix-input writes these pads' rumble
  # report to their hidraw node itself (a game's rumble reaches it through the
  # pad's uinput clone), and hidraw nodes are root-only. With the same access
  # SDL would drive such a pad with its own HIDAPI driver, which is one more
  # reason couchmix-input and the runner's jail set SDL_JOYSTICK_HIDAPI=0.
  for rule in 63-couchmix-switch-hidraw.rules 72-couchmix-hidraw.rules; do
    install -m 644 "$CONSOLE/setup/udev/$rule" "/etc/udev/rules.d/$rule"
  done
}

step_no_audio_capture() {
  say "no microphone capture in PipeWire or pipewire-pulse (pad and USB mics off)"
  # Games in the bwrap jail receive pulse/native for sound playback, and a USB
  # DualSense or DualShock 4 brings an ALSA capture node. WirePlumber leaves
  # Audio/Source capture nodes disabled and pipewire-pulse blocks record
  # streams, while keeping HDMI Audio/Sink outputs and native pipewire-0
  # (sound.py's pw-dump/wpctl/pw-play, check_sound's pw-record) intact.
  install -D -o root -g root -m 644 \
    "$CONSOLE/setup/wireplumber/50-couchmix-no-capture.conf" \
    /etc/wireplumber/wireplumber.conf.d/50-couchmix-no-capture.conf
  install -D -o root -g root -m 644 \
    "$CONSOLE/setup/pipewire/50-couchmix-no-record.conf" \
    /etc/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf
  install -D -o root -g root -m 644 \
    "$CONSOLE/setup/pipewire/50-couchmix-game-bus.conf" \
    /etc/pipewire/pipewire.conf.d/50-couchmix-game-bus.conf
}

step_bluetooth_audio() {
  say "Bluetooth playback and headset media keys"
  install -D -o root -g root -m 644 \
    "$CONSOLE/setup/udev/66-couchmix-bt-avrcp.rules" \
    /etc/udev/rules.d/66-couchmix-bt-avrcp.rules
  install -D -o root -g root -m 644 \
    "$CONSOLE/setup/wireplumber/50-couchmix-bt-audio.conf" \
    /etc/wireplumber/wireplumber.conf.d/50-couchmix-bt-audio.conf
  # The SPA plugin is in the common Debian base. Only expose audio
  # endpoints on boards cleared to share the radio with gamepads.
  local enabled
  enabled=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["audio"]["bluetooth"])' \
    "$CM_REPO/image/boards/$BOARD/device.json")
  if [[ $enabled != True ]]; then
    install -D -o root -g root -m 644 \
      "$CONSOLE/setup/wireplumber/51-couchmix-bt-disabled.conf" \
      /etc/wireplumber/wireplumber.conf.d/51-couchmix-bt-disabled.conf
  fi
}
