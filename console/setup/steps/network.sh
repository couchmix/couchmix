step_game_network() {
  say "TUN and firewall modules for game networking"
  # The runner can create the TAP and firewall in each game's namespaces
  # without root once its kernel modules are available.
  local modules=(tun nf_tables nf_conntrack nft_ct nf_conncount nft_connlimit)
  printf '%s\n' "${modules[@]}" | tee /etc/modules-load.d/couchmix-network.conf > /dev/null
}

step_wifi_polkit() {
  say "Wi-Fi from the controller (polkit)"
  # couchmix-system joins, changes and forgets Wi-Fi through
  # NetworkManager (nmcli) as the console's user, from its user service, with
  # no password. NetworkManager's own polkit policy and Debian's rule (sudo and
  # netdev groups) already allow it for the user of an active local session,
  # and the user manager counts as one today. This rule allows it outright for
  # this user, whatever logind makes of the session, and for these three
  # actions only:
  #   settings.modify.system  add, change and delete system connections
  #   network-control         bring connections up and down
  #   wifi.scan               ask for a Wi-Fi scan
  # Not turning Wi-Fi or networking off, the hostname, global DNS, sleep, or
  # anything outside NetworkManager. polkit picks the file up by itself.
  # Undo: rm /etc/polkit-1/rules.d/50-couchmix-network.rules
  local rules=/etc/polkit-1/rules.d/50-couchmix-network.rules
  local tmp
  tmp=$(mktemp)
  cat > "$tmp" <<RULES
// Made by the Couchmix image builder: $CM_USER, the console's
// user, may join, change and forget Wi-Fi networks through NetworkManager
// without a password, so couchmix-system can do it from the controller.
polkit.addRule(function(action, subject) {
    if (subject.user == "$CM_USER" &&
        (action.id == "org.freedesktop.NetworkManager.settings.modify.system" ||
         action.id == "org.freedesktop.NetworkManager.network-control" ||
         action.id == "org.freedesktop.NetworkManager.wifi.scan")) {
        return polkit.Result.YES;
    }
});
RULES
  if ! cmp -s "$tmp" "$rules"; then
    install -o root -g polkitd -m 640 "$tmp" "$rules"
    echo "installed $rules"
  fi
  rm -f "$tmp"
}

step_wifi_powersave() {
  say "Wi-Fi power saving off"
  # A console with its screen off can drop off the home network for over an
  # hour: Wi-Fi stays associated and NetworkManager sees nothing, the Pi
  # still reaches out, but nothing on the network can reach it (no ping,
  # ssh or mDNS) until it joins again. The CYW43455's power
  # saving with a mesh router is the likely cause, and a console on mains
  # power gains nothing from it. NetworkManager applies this to every Wi-Fi
  # connection as it comes up.
  # Undo: rm /etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf
  local conf=/etc/NetworkManager/conf.d/50-couchmix-wifi-powersave.conf
  local tmp
  tmp=$(mktemp)
  cat > "$tmp" <<CONF
# Made by the Couchmix image builder: no Wi-Fi power saving (2 = disable).
[connection]
wifi.powersave = 2
CONF
  if ! cmp -s "$tmp" "$conf"; then
    install -o root -g root -m 644 "$tmp" "$conf"
    echo "installed $conf"
  fi
  rm -f "$tmp"
}
