# Install root-owned helpers outside the replaceable application tree.
step_wifi_country_helper() {
  say "hardware and Wi-Fi country helpers"
  sh "$CM_HOME/couchmix-system/root/install.sh" "$CM_USER" "${BOARD:?}"
}

step_devmode() {
  say "developer mode"
  sh "$CM_HOME/couchmix-system/devmode/install.sh" "$CM_USER"
}

step_hardware_check() {
  install -Dm755 "$CONSOLE/setup/couchmix-hw-check" /usr/local/bin/couchmix-hw-check
}
