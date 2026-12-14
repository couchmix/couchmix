# Configure the factory console's labwc session and per-user services.
step_labwc_session() {
  say "labwc session"
  mkdir -p "$CM_HOME/.config/labwc"
  cp "$CONSOLE"/setup/labwc/{rc.xml,autostart,environment} "$CM_HOME/.config/labwc/"
  # Keep login and its PAM session, but suppress the MOTD and last login.
  # The slot owns /etc; an existing DATA volume would hide ~/.hushlogin.
  sed -i 's|^HUSHLOGIN_FILE[[:space:]].*|HUSHLOGIN_FILE /etc/hushlogins|' /etc/login.defs
  grep -Fxq 'HUSHLOGIN_FILE /etc/hushlogins' /etc/login.defs
  printf '%s\n' "$CM_USER" > /etc/hushlogins
  # --skip-login skips agetty's prompt, including the automatic-login line.
  install -d /etc/systemd/system/getty@tty1.service.d
  cat > /etc/systemd/system/getty@tty1.service.d/autologin.conf <<UNIT
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin $CM_USER --skip-login --noissue --nonewline --noclear %I \$TERM
UNIT
  systemctl set-default multi-user.target
  systemctl enable getty@tty1.service
}

step_user_units() {
  say "systemd user units"
  local units="$CM_HOME/.config/systemd/user"
  mkdir -p "$units" "$CM_HOME/.config/couchmix"
  cp "$CONSOLE"/setup/systemd/* "$units/"
  cp "$CM_HOME/couchmix-system/systemd/couchmix-system.service" "$units/"
}
