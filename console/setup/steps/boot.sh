step_session_boot() {
  say "boot time"
  # The launcher on screen within 12 s of the kernel starting.
  # Undo:
  #   rm /etc/cloud/cloud-init.disabled \
  #     /etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf \
  #     /etc/systemd/system/systemd-user-sessions.service
  # Kernel arguments are set by the board BSP.
  #
  # cloud-init did the Imager's first-boot setup (user, ssh, Wi-Fi) and has
  # nothing left to do, but ran on every boot: about 1 s in the chain to
  # sysinit.target, and its config stages pulled in network-online.target and
  # with it NetworkManager-wait-online (6 s). This file is its off switch.
  if [ -d /etc/cloud ] && [ ! -e /etc/cloud/cloud-init.disabled ]; then
    touch /etc/cloud/cloud-init.disabled
    echo "cloud-init off from the next boot"
  fi
  # getty@tty1 is Type=idle: agetty, and so the autologin, waits until the
  # boot's queued jobs are done or 5 s pass. With network-online.target in
  # the boot that was always the full 5 s. The autologin has nothing to keep
  # tidy on the console. The drop-in also lets getty retry labwc for longer:
  # it can now start before the display's DRM device is there (see the file).
  local dropin=/etc/systemd/system/getty@tty1.service.d/couchmix-boot.conf
  if ! cmp -s "$CONSOLE/setup/boot/getty-tty1.conf" "$dropin"; then
    install -D -m 644 "$CONSOLE/setup/boot/getty-tty1.conf" "$dropin"
    echo "getty@tty1: Type=simple, and labwc retried for 40 s"
  fi
  # Every login session, the autologin's too, and the user manager wait for
  # systemd-user-sessions.service, and it waits for network.target, which
  # comes once NetworkManager has started: 3 s here, most of it its netplan
  # sync (four rounds of netplan generate and daemon-reload). Nothing in the
  # console's session needs the network to start, and ssh doesn't wait on
  # this unit. A drop-in can't remove an ordering, so this is the packaged
  # unit with network.target taken out of After=, made again on every run.
  # It hides the packaged one, so a systemd upgrade that changes the unit
  # isn't followed until the next image build; one the image builder doesn't expect
  # goes back to the packaged unit. (Were this unit to fail, /run/nologin
  # would stay and refuse every login but root's, ssh's too.)
  local vendor=/usr/lib/systemd/system/systemd-user-sessions.service
  local ours=/etc/systemd/system/systemd-user-sessions.service
  local made="# Made by the Couchmix image builder"
  local tmp
  tmp=$(mktemp)
  if [ -f "$vendor" ]; then
    { echo "$made from $vendor: the same, without After=network.target."
      awk '
        /^After=/ {
          line = substr($0, 7)
          n = split(line, words, /[[:space:]]+/)
          out = ""
          for (i = 1; i <= n; i++) {
            if (words[i] != "" && words[i] != "network.target")
              out = (out == "" ? words[i] : out " " words[i])
          }
          print "After=" out
          next
        }
        { print }
      ' "$vendor"; } > "$tmp"
  fi
  # Only the After= line may differ, and it must still start the same way.
  if [ -s "$tmp" ] && diff <(grep -v '^After=' "$vendor") <(grep -v -e '^After=' -e "^$made" "$tmp") > /dev/null \
      && grep -q '^ExecStart=/' "$tmp" && [ -x "$(sed -n 's/^ExecStart=\([^ ]*\).*/\1/p' "$tmp" | head -n 1)" ] \
      && ! grep '^After=' "$tmp" | tr '= ' '\n\n' | grep -qxF 'network.target'; then
    if ! cmp -s "$tmp" "$ours"; then
      install -m 644 "$tmp" "$ours"
      echo "systemd-user-sessions: no longer after network.target"
    fi
  elif head -n 1 "$ours" 2>/dev/null | grep -q "^$made"; then
    rm -f "$ours"
    echo "WARNING: $vendor isn't what the image builder expects: the packaged unit is back"
  else
    echo "WARNING: $vendor isn't what the image builder expects: left alone"
  fi
  rm -f "$tmp"
}

step_watchdog() {
  say "hardware watchdog (reboots if the whole system locks up, e.g. a GPU hang)"
  mkdir -p /etc/systemd/system.conf.d
  printf '[Manager]\nRuntimeWatchdogSec=15s\n' | tee /etc/systemd/system.conf.d/couchmix-watchdog.conf > /dev/null
}
