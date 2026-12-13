# The time zone from the controller (see lib.sh). A polkit rule and nothing
# else: no zone is set here, and the dev Pi keeps the one it has.

step_timezone_polkit() {
  say "the time zone from the controller (polkit)"
  # couchmix-system sets the time zone through systemd-timedated as the
  # console's user, from its user service: once by itself on a console from
  # the image (looked up when it's first online, while its never-chosen
  # marker is there), and whenever the household picks one in Settings > Time
  # zone. timedated's own policy allows it for the user of an active local
  # session; this rule allows it outright for this user, whatever logind
  # makes of the session, and for this action only: not the time itself,
  # NTP, or the hardware clock's local time.
  # Undo: rm /etc/polkit-1/rules.d/50-couchmix-timedate.rules
  local rules=/etc/polkit-1/rules.d/50-couchmix-timedate.rules
  local tmp
  tmp=$(mktemp)
  cat > "$tmp" <<RULES
// Made by the Couchmix image builder: $CM_USER, the console's user, may set
// the time zone through systemd-timedated without a password, so
// couchmix-system can do it from the controller. Nothing else of timedated's.
polkit.addRule(function(action, subject) {
    if (subject.user == "$CM_USER" && action.id == "org.freedesktop.timedate1.set-timezone") {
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
