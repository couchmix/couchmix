# Shell context for configuring the target root from image/assemble.sh.
: "${CM_USER:?CM_USER names the console user in the image}"
if [ "$(id -u)" != 0 ] || ! ischroot; then
  echo "Image setup must run as root inside the target chroot." >&2
  exit 1
fi
CM_HOME=$(getent passwd "$CM_USER" | cut -d: -f6)
[ -n "$CM_HOME" ] || { echo "No user $CM_USER in the image." >&2; exit 1; }
CONSOLE="$CM_HOME/couchmix-console"
say() { printf '\n== %s\n' "$*"; }
