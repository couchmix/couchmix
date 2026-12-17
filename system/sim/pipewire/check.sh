#!/bin/sh
# Starts PipeWire and WirePlumber with a USB-C DisplayPort sink and two null
# sinks named like the Pi 5's HDMI sinks (vc4-hdmi-0 and -1), runs check.py
# against them, starts PipeWire again, and runs its second half. When the
# repo's 50-couchmix-no-record.conf is mounted at /repo (or provided via
# COUCHMIX_PIPEWIRE_CONF), also starts pipewire-pulse and verifies playback
# succeeds while module loading and record streams are blocked. See the
# Dockerfile here. Null sinks have no ALSA route: they take a volume only
# once they've played something, so each plays a moment of tone first.
set -e
HERE=$(dirname "$0")
if [ -r /repo/console/setup/wireplumber/50-couchmix-bt-audio.conf ]; then
  dbus-run-session -- python3 "$HERE/check_bluetooth.py"
fi
export XDG_RUNTIME_DIR=/tmp/xdg XDG_CONFIG_HOME=/tmp/xdg-config PYTHONDONTWRITEBYTECODE=1
mkdir -p "$XDG_RUNTIME_DIR" "$XDG_CONFIG_HOME" && chmod 700 "$XDG_RUNTIME_DIR"
dbus-daemon --session --address="unix:path=$XDG_RUNTIME_DIR/bus" --fork --nopidfile > /dev/null
export DBUS_SESSION_BUS_ADDRESS=unix:path=$XDG_RUNTIME_DIR/bus
python3 "$HERE/check.py" tone /tmp/tone.wav

start() {
  pipewire > /tmp/pipewire.log 2>&1 &
  sleep 1
  wireplumber > /tmp/wireplumber.log 2>&1 &
  sleep 2
  for n in 0 1; do
    name=alsa_output.platform-$( [ $n = 0 ] && echo 107c701400 || echo 107c706400 ).hdmi.hdmi-stereo
    pw-cli create-node adapter "{ factory.name=support.null-audio-sink node.name=$name
      node.description=\"Built-in Audio Digital Stereo (HDMI $((n + 1)))\" media.class=Audio/Sink
      object.linger=true audio.position=[FL FR] alsa.card_name=vc4-hdmi-$n }" > /dev/null
    sleep 0.3
    pw-play --target "$name" /tmp/tone.wav
  done
  pw-cli create-node adapter '{ factory.name=support.null-audio-sink node.name=usb-c-dock
    node.description="USB-C Dock" media.class=Audio/Sink device.profile.description="DP-1"
    object.linger=true audio.position=[FL FR] }' > /dev/null
  sleep 0.3
  pw-play --target usb-c-dock /tmp/tone.wav
  wpctl set-default "$(python3 "$HERE/check.py" id vc4-hdmi-1)"
}

check_pulse_hardening() {
  if [ -n "${COUCHMIX_PIPEWIRE_CONF:-}" ]; then
    conf="$COUCHMIX_PIPEWIRE_CONF"
    if [ ! -r "$conf" ]; then
      echo "FAIL COUCHMIX_PIPEWIRE_CONF=$conf is not readable"
      exit 1
    fi
  else
    conf="/repo/console/setup/pipewire/50-couchmix-no-record.conf"
    if [ ! -r "$conf" ]; then
      echo "skip pulse-hardening: $conf not readable"
      return 0
    fi
  fi

  pulse_sock="$XDG_RUNTIME_DIR/pulse/native"
  rm -f "$pulse_sock"

  install -D -m 644 "$conf" "$XDG_CONFIG_HOME/pipewire/pipewire-pulse.conf.d/50-couchmix-no-record.conf"
  pipewire-pulse > /tmp/pipewire-pulse.log 2>&1 &
  pulse_pid=$!
  trap 'kill "$pulse_pid" 2>/dev/null || true' EXIT

  i=0
  while [ ! -S "$pulse_sock" ]; do
    if ! kill -0 "$pulse_pid" 2>/dev/null; then
      echo "FAIL pipewire-pulse exited before creating $pulse_sock"
      cat /tmp/pipewire-pulse.log || true
      exit 1
    fi
    i=$((i + 1))
    if [ "$i" -ge 50 ]; then
      echo "FAIL pipewire-pulse socket $pulse_sock did not appear"
      cat /tmp/pipewire-pulse.log || true
      exit 1
    fi
    sleep 0.2
  done

  export PULSE_SERVER="unix:$pulse_sock"

  if ! paplay /tmp/tone.wav; then
    echo "FAIL paplay playback on pulse/native failed"
    cat /tmp/pipewire-pulse.log || true
    exit 1
  fi
  echo "ok   paplay playback on pulse/native succeeded"

  # The monitor is a source even on machines without microphones.
  for kind in sink source; do
    target=alsa_output.platform-107c701400.hdmi.hdmi-stereo
    if [ "$kind" = source ]; then target="$target.monitor"; fi
    before=$(pactl get-"$kind"-volume "$target")
    if pactl set-"$kind"-volume "$target" 17% 2>/dev/null ||
       pactl set-"$kind"-mute "$target" toggle 2>/dev/null ||
       [ "$(pactl get-"$kind"-volume "$target")" != "$before" ]; then
      echo "FAIL Pulse client could change $kind volume or mute"
      exit 1
    fi
    echo "ok   Pulse $kind volume and mute changes blocked"
  done

  if [ -n "${COUCHMIX_TEST_FADER:-}" ]; then
    python3 "$HERE/check_game_bus.py"
  fi

  for mod in module-null-sink module-native-protocol-tcp; do
    set +e
    err=$(pactl load-module "$mod" 2>&1)
    rc=$?
    set -e
    if [ "$rc" -eq 0 ]; then
      echo "FAIL pactl load-module $mod unexpectedly succeeded: $err"
      exit 1
    fi
    case "$err" in
      *"Access denied"*)
        echo "ok   pactl load-module $mod blocked (rc=$rc)"
        ;;
      *)
        echo "FAIL pactl load-module $mod failed unexpectedly (rc=$rc): $err"
        cat /tmp/pipewire-pulse.log || true
        exit 1
        ;;
    esac
  done

  for target in "" "alsa_output.platform-107c706400.hdmi.hdmi-stereo.monitor"; do
    set +e
    if [ -n "$target" ]; then
      err=$(timeout 5 parec --device="$target" --raw /dev/null 2>&1)
    else
      err=$(timeout 5 parec --raw /dev/null 2>&1)
    fi
    rc=$?
    set -e
    if [ "$rc" -eq 0 ] || [ "$rc" -eq 124 ]; then
      echo "FAIL parec record stream (${target:-default}) not blocked (rc=$rc): $err"
      exit 1
    fi
    case "$err" in
      *"Access denied"*)
        echo "ok   parec record stream (${target:-default}) blocked (rc=$rc)"
        ;;
      *)
        echo "FAIL parec record stream (${target:-default}) failed unexpectedly (rc=$rc): $err"
        cat /tmp/pipewire-pulse.log || true
        exit 1
        ;;
    esac
  done

  kill "$pulse_pid" 2>/dev/null || true
  wait "$pulse_pid" 2>/dev/null || true
  trap - EXIT
}

if [ -r /repo/console/setup/pipewire/50-couchmix-game-bus.conf ]; then
  install -D -m 644 /repo/console/setup/pipewire/50-couchmix-game-bus.conf \
    "$XDG_CONFIG_HOME/pipewire/pipewire.conf.d/50-couchmix-game-bus.conf"
  if [ -z "${COUCHMIX_TEST_FADER:-}" ]; then
    COUCHMIX_TEST_FADER=/tmp/couchmix-audio-fader
    cc -O2 -I/usr/include/pipewire-0.3 -I/usr/include/spa-0.2 /repo/console/runner/audio_fader.c \
      -o "$COUCHMIX_TEST_FADER" -lpipewire-0.3
  fi
  export COUCHMIX_TEST_FADER
fi
start
python3 "$HERE/check.py" first  # ends by stopping PipeWire
sleep 1
start
python3 "$HERE/check.py" after_restart
check_pulse_hardening
