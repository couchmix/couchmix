# couchmix-system

The device services for Couchmix:
a user service like couchmix-input that keeps the display in a good mode and
the audio output at the player's volume, restarts and shuts the console
down, and knows its versions and health. The launcher's Settings screen and
power menu talk to it over `$XDG_RUNTIME_DIR/couchmix-system.sock`.

| Path | What |
|---|---|
| `couchmix_system/service.py` | The loop and the socket protocol (its docstring has every command and event), the supervisor link, power. |
| `couchmix_system/display.py` | wlr-randr's output read (`--json`), the mode rules, the player's choice with a 15 s trial; turning the outputs off and on with `wlopm`. |
| `couchmix_system/scanout.py` | Read-only atomic KMS plane queries through libdrm (`vc4` on Pi 5, `rockchip` VOP2 on ROCK 5C), without root or DRM master. |
| `couchmix_system/edid.py` | The mode the kernel command line's `video=` makes up for a TV that doesn't list it, told apart by the TV's EDID, so it's never picked. |
| `couchmix_system/sound.py` | Selects the audio output for the board and connected devices. Applies volume and mute through `wpctl` and plays `tick.wav` on each volume step, at most once every 0.12 s. |
| `couchmix_system/settings.py` | `~/couchmix/settings.json`, written atomically on a thread of its own. |
| `couchmix_system/info.py` | Versions, board `model` (`/proc/device-tree/model`), uptime, temperature, throttling (`vcgencmd` on Pi 5; `None` when absent on ROCK 5C), and the console's id (`console_id`: 12 hex characters hashed from `/etc/machine-id`, which itself never leaves the console). |
| `couchmix_system/network.py` | Wi-Fi and Ethernet through NetworkManager's `nmcli`: the network in use and what's nearby, joining (the network in use kept until the new one works, and brought back if it doesn't), forgetting. And the console's `addresses` (`ip -o addr`: IPv4 first, then global and unique local IPv6; no loopback, link-local or temporary ones), read with the rest. |
| `couchmix_system/devmode.py` | Tracks developer mode, starts the root helper for changes, and handles pairing for full console access or game development while developer mode is on. |
| `couchmix_system/devhelper.py` | Developer mode's root helper, installed as root's own copy (`/usr/local/libexec/couchmix-devmode`): SSH for keys only, system access (the sudo rule and the bench's extras, only from the card), off, and the card's files on the boot partition (a key, system access, the pairing secret, a Wi-Fi network). Also the public key checks and `system_access` that `devmode.py` uses. |
| `couchmix_system/announce.py` | The console's own `_couchmix._tcp` mDNS record, always out from couchmix-system's start (port 7979; TXT `txtvers`, `id`, `state` = `setup`/`off`/`dev` and nothing else): runs `mdns.py --stdin`, sends it the TXT when the state changes, reads back avahi's host name, and starts it again with a backoff (1 s up to 60 s) when it ends. |
| `couchmix_system/mdns.py` | Publishes one service through avahi's D-Bus API (avahi-publish's arguments; Raspberry Pi OS Lite has no avahi-utils). `--stdin` takes TXT updates as JSON lines and withdraws at stdin's end; prints `published`, the name and avahi's host once the record is established; takes the next name on a collision, puts the record in again after a host name change, and exits 1 if avahi leaves the bus. |
| `devmode/` | Developer-mode root helper, its units and polkit rule, installed by the image builder with `install.sh USER`. |
| `couchmix_system/wificountry.py` | The Wi-Fi country: on a console with none, the one the access points nearby announce, else the household's pick in the setup, set through the root helper. |
| `couchmix_system/timezone.py` | The time zone: looked up once, the first time a console from the image is online, and the household's choice from Settings, both set through timedated. |
| `root/` | The Wi-Fi country's root helper (`couchmix-wifi-country`), its oneshot system unit and the polkit rule that lets the console's user start it and nothing more; `install.sh USER` puts them in place, as root (during image assembly). |
| `systemd/couchmix-system.service` | The user unit, in `couchmix.target`, ordered before the launcher. |
| `sim/` | In-process Wi-Fi test doubles (`fake_nmcli.py`, `fake_iw.py`) and container checks for NetworkManager, PipeWire, EDID parsing, Wi-Fi country setup and developer mode. |
| `tests/` | Unit tests, `wlr-randr/`: what `wlr-randr --json` prints for four kinds of TV and the container harness's headless output, and `iw/`: the Pi's iw (a scan, its domain, its devices; names and addresses changed). `nm_mock.py` is python-dbusmock's NetworkManager template, made to join and fail like NetworkManager, for `test_network.py` against the real nmcli (`sim/nm/`). |
| `pi/` | Checks that need the real Pi: `check_sound.py` (volume and mute against a PipeWire recording of the HDMI sink), `check_tick.py` (the volume step's tick against the same recording: one per step, none stacked while a direction is held), `check_restart.py` (a real Restart over a game with a save, timed) and `check_display.py` (the physical KMS scanout plane across mode changes, Home/Resume and screen wake; see Defaults). |

## Defaults

The display service also checks the primary KMS plane after mode changes,
game launch or resume, and screen wake, and during its normal display poll.
The advertised mode alone cannot detect an oversized scanout plane. A Pi
failure put a 3840×2160 destination into a 1920×1080 HDMI mode, cropping the
TV view while compositor screenshots appeared correct.

If two samples 100 ms apart confirm an oversized destination in the same
mode, the service disables and re-enables that output at its current mode
and scale. It retries re-enabling on failure and logs `scanout_recovery`.
Attempts are limited to one per output and mode in five minutes. Healthy
outputs, legitimate downscaling, and unavailable KMS queries cause no reset.
The guard does not change the game's camera or require elevated privileges.

For hardware validation, hold the Pi claim and start a game. Run:

```sh
PYTHONPATH="$HOME/couchmix-system" python3 "$HOME/couchmix-system/pi/check_display.py" \
  --cycles 3 --exercise-recovery > /tmp/display-check.jsonl
```

This check samples physical planes across 4K, 1080p, 720p, Home/Resume and
screen wake. It restores trial settings and wakes/resumes the game on exit.
The recovery exercise supplies the captured mismatch to the real reset path;
it does not claim to reproduce the original compositor trigger. Screenshots
are deliberately excluded because they can temporarily hide this failure.

This guard detects and repairs the observed scanout mismatch rather than
patching labwc itself.

- **Display:** 1920x1080 at 60 Hz (or 59.94); else the largest mode up to
  1080p at 50 Hz or more, of the TV's shape if it offers one; else the TV's
  preferred mode. The 1080p60 that the Pi's kernel command line
  (`video=HDMI-A-1:1920x1080@60`, for the boot console) adds to a TV
  without one isn't the TV's, and is left out. Picked at start, when a DRM
  connector's status or EDID
  changes, and every 30 s. A mode the player picks goes back after 15 s
  unless kept; a kept one is remembered per TV, by its EDID name.
- **Screen** turns off after 5 minutes without input in the launcher
  (`screen_off_s` defaults to 300 and 0 disables this timer), and later
  over a game, which the launcher pauses first (see
  [the launcher](../launcher/README.md#the-screen-going-dark-and-a-slow-start)).
  The launcher runs the timer and asks for the outputs off and on. This
  service keeps the setting and runs `wlopm` (Debian's `wlopm` package),
  which turns the output off through wlroots' output power management, so
  the TV loses signal and can sleep. A game coming to the front turns it
  back on. Without wlopm the screen just stays on.
- **Sound** starts at 80% on HDMI, DisplayPort and local outputs. The
  Odin 2 Portal enables `audio.bluetooth` and gives a connected Bluetooth
  output priority even when docked. Bluetooth has its own volume and mute,
  starting at 50% unmuted. If the connection drops, sound resumes on the
  display or local output at its saved level. Volume moves in steps of 5%.
  A volume change unmutes the current output.
- **Power:** a game in front is quit the way Quit does (it saves), with up to
  10 s to exit, then `systemctl --no-ask-password reboot` (or `poweroff`, or
  `reboot --firmware-setup` for `firmware_setup`). On suspend-capable
  handhelds (`can_suspend`), `suspend` leaves ordinary paused games in RAM.
  Before sleeping, the service waits up to 10 seconds for the supervisor
  to relock the console and for an expiring Local Dev playtest to save
  and exit. It then blanks the display and stick lights, arms
  `/sys/class/rtc/rtc0/wakealarm` for periodic silent battery checks and
  calls `systemctl --no-ask-password suspend`. On battery, the handheld
  saves and shuts down after 4 hours asleep or when a check finds 8%
  charge or less, whichever comes first. If the handheld is charging at
  a check, the service resets the timer and puts it back to sleep.
  On user resume (detected via
  `CLOCK_BOOTTIME - CLOCK_MONOTONIC`), the service relocks the console
  again in case the supervisor was unavailable before sleep, and restores
  the display and stick lights.
  `--power-dry-run` asks logind `CanReboot`/`CanPowerOff`/`CanSuspend`/`CanRebootToFirmwareSetup` instead.
- **Idle power:** defaults to sleep after 15 minutes (`power.sleep_s`: 900)
  on undocked handhelds that support suspend, even while charging.
  Wired consoles and docked handhelds stay on by default
  (`power.poweroff_s`: 0) so a controller press can wake the display.
  The launcher runs these timers too. It takes a handheld as docked until
  its external power goes (`battery.plugged_in`), as a TV in standby can
  drop its connection.
  **Settings > System > Auto shut down** offers Never, 30 minutes, 1 hour,
  2 hours or 4 hours.

  Existing consoles keep any valid `poweroff_s` in `~/couchmix/settings.json`.
  Older releases saved the 4-hour default (14400) even when you only
  changed the volume. That value looks the same as an explicit choice.
  Select **Never** to disable a saved timer.
- **Wi-Fi:** NetworkManager does it, through `nmcli`, as the console's user
  (the factory image supplies the polkit rule). A new
  network gets a connection of its own, autoconnect off until it works;
  then it's named as the network and used from then on, after a reboot
  too. A join that fails (a wrong password, out of range, no internet when
  the console was online) deletes it and follows NetworkManager bringing
  back the network that was in use, asking for it itself when nothing is,
  however long that takes (the way back; a restart of this service mid-way
  carries on with it, from `$XDG_RUNTIME_DIR/couchmix-system-way-back.json`).
  Whether
  there's internet is NetworkManager's connectivity check where it has
  one; the Pi's has none (no `[connectivity]` in its configuration, so it
  says full for any network that's up), and there couchmix-system fetches
  NetworkManager's GNOME check URL itself, after a join and every five
  minutes. A check that fails or doesn't answer isn't a yes. Scans only
  while the launcher's Network screen asks. Read again whenever `nmcli
  monitor` says something changed, and every minute. During a game the
  minute poll runs only while Wi-Fi is disconnected. If the last successfully
  used Wi-Fi profile is still saved for automatic connection and its network
  is visible, an idle device retries it once per poll. No password is ever logged.
- **First-time setup:** while `~/couchmix/first-setup` exists the launcher
  runs it (`setup` in the state); it asks for the marker's removal when
  it's done. `{"cmd": "setup", "run": true}` makes it again.
- **Wi-Fi country:** Raspberry Pi OS keeps Wi-Fi blocked
  until a country is set (raspberrypi-sys-mods' `rfkill default_state=0`;
  Armbian on ROCK 5C leaves it unblocked in the world domain).
  A console with one (`cfg80211.ieee80211_regdom=` in `/boot/firmware/cmdline.txt`
  on Pi 5, `/boot/armbianEnv.txt` `extraargs=`
  on ROCK 5C, or `/proc/cmdline`, or a country in the kernel's global domain)
  is left alone. One with none (the image) has the root helper unblock Wi-Fi in
  the world domain, asks NetworkManager to scan, and reads the Country
  element of each access point's beacon from the kernel (`iw dev wlan0
  scan dump`, no privilege needed): the country most of them announce
  (the strongest's among a tie) is set, up to four scans in. None
  announced: the setup's Wi-Fi step asks (`wifi_country` in the state is
  pick), and every scan after is looked at again. A console that's
  offline, with none of its saved networks nearby, takes the country at
  least two access points and most of those nearby announce (moved).
  Never in Settings.
- **Time zone:** the one `/etc/localtime` points
  to. While `~/couchmix/time-zone-auto` is there (the image writes it)
  it has never been chosen, and once the console is online (connectivity
  full) it's looked up: one HTTPS GET of GeoJS's
  `https://get.geojs.io/v1/ip/geo.json` (free, no key, and its terms
  allow it; ipapi.co's keyless tier is a trial, not for devices). Only
  Host, Accept, Accept-Encoding and Connection go with it: no
  User-Agent, nothing else. Only the answer's `timezone` is read, and it
  counts only if it's one of the picker's zones (tzdata's `zone.tab`).
  It's set with `timedatectl set-timezone`, which polkit lets the
  console's user do and nothing else of timedated's
  (`console/setup/steps/time.sh`), and the marker goes: never looked up
  again. A look that fails is tried again 1, 5 and 30 minutes later,
  then hourly, while online, 8 requests at most; then Settings is the
  way. The failures are kept in the marker, so a restart neither hurries
  the next look nor starts the count again. An answer timedated refused
  is kept there too, and only the setting is tried again.
  Settings > System > Time zone (a region, then a city, from tzdata's `zone.tab`)
  sets it the same way and takes the marker away too.
  `~/couchmix/time-zone.json` keeps how the zone in use was set (looked
  up or chosen), for Settings' note after a restart.
- **The root helper:** `/usr/local/libexec/couchmix-wifi-country`, run
  only as `couchmix-wifi-country@<XX|world>.service`, a sandboxed oneshot
  that polkit lets the console's user start, no other verb, unit or user.
  XX does what `raspi-config nonint do_wifi_country XX` does on trixie
  with NetworkManager: persists `cfg80211.ieee80211_regdom=XX` to the board's
  boot config (`/boot/firmware/cmdline.txt` on Pi 5, `/boot/armbianEnv.txt`
  `extraargs=` on ROCK 5C), runs `iw reg set`,
  unblocks Wi-Fi (`nmcli radio wifi on`, and `rfkill unblock wifi`), and
  writes systemd-rfkill's saved Wi-Fi state unblocked. world refuses a console
  with a country, and otherwise only unblocks Wi-Fi in the world domain,
  setting no country and leaving the boot config alone. It's root's, apart
  from Couchmix's own code, which the console's user may replace.
  The image builder installs it with `root/install.sh USER`.

## Developer mode

Every console runs the same image: SSH off, and the console's user can't
sudo. Developer mode comes in two tiers:

- **Developer mode**, for making games: key-only SSH for the console's
  user and the pairing listener. The user stays a user: no sudo. A
  console from the image turns it on at its first boot
  (`couchmix-devmode-boot.service`, while there's no state yet: how
  "default"); in the launcher, Settings > About > Developer mode turns
  it off, and then it stays off, or on again.
- **System access**, for working on Couchmix itself: developer mode and
  passwordless sudo, and the extras (the reboot fallback's dry run, the
  user in `systemd-journal`), which the bench needs. The dev kit needs
  neither: `couchmix logs` reads the game's run logs and `couchmix stats`
  asks couchmix-system. It goes on only at boot, from an empty
  `couchmix-system-dev` on the card's boot partition (`couchmix
  prepare-card --system` writes one); nothing the TV starts can install
  sudo. Off takes it away with the rest, and on again from the TV is
  developer mode alone. When the card enables system access, the helper
  records `"system": true` and `"system_how": "card"` in its state.

### Parental controls

Anyone with full SSH access can change console data and clear the parent
PIN. Turning on parental controls preserves existing keys. Review them on
the TV during setup or in **Settings → Restrictions**. The `devmode_keys` command
reads full-access keys, including prepared-card keys. It
returns each distinct fingerprint with its comment and the computer name
when known. A change to `devmode.keys_revision` tells the launcher to
refresh the list even if the count stayed the same.

`devmode_revoke` takes the fingerprint and removes every full-access
entry for that key. OpenSSH does not tell the service which key belongs
to each active connection, so revoking full access disconnects the console
user's SSH sessions, including restricted development sessions. Other
authorized computers keep their credentials and can reconnect immediately.
Run `couchmix dev` again to resume watching for edits. If disconnection
fails, restart the console to end any remaining sessions. A prepared
card's network handshake only verifies the host and cannot restore a
revoked key.

For game development, run `couchmix pair --development`. The kit uses a
dedicated Ed25519 key. Pairing cannot reuse a full-access key or promote a
development key to full access. A laptop can keep separate grants for both.
With parental controls enabled, the supervisor requires a fresh parent
PIN for either kind of pairing, even during temporary adult access. The
authorization target for full access is the key fingerprint. For game
development it is `development:<fingerprint>:<prompt number>`. The console
supplies these values from the live prompt.

`development_keys` lists approved laptops and `development_revoke` removes
one development grant by fingerprint. Both use the same request and reply
fields as their full-access counterparts. `devmode.keys_revision` covers
both lists. The supervisor rechecks the installed grants and closes the
revoked laptop's development sessions, including incomplete uploads. Other
laptops can keep working. Turning off developer mode removes both kinds
of keys.

The supervisor verifies the PIN. The system service asks it to authorize
each protected operation, including accepting a pending pairing, against
the actual action and target. A missing or unavailable supervisor blocks
protected operations. The launcher supplies a `token` for a specific task
while restrictions apply. Reviewing and revoking access share the current
computer review session. Developer mode changes, accepting a new key, time
zone changes, firmware setup and disk installation or repair each have
their own authorization. Wi-Fi changes and declining a pairing stay
available. Turning the display off or sleeping ends temporary adult access.

### Developer mode internals

- **Root work** is the helper's alone (`devhelper.py`), run as
  `couchmix-devmode@on.service` and `@off.service`. The polkit rule
  `devmode/install.sh` writes lets the console's user start those two
  units, and nothing else of systemd's. The helper takes no input from
  the user: the verb is the unit's, the user's name is in
  `/etc/couchmix/devmode.conf`.
- **On:** a drop-in, `/etc/ssh/sshd_config.d/00-couchmix-dev.conf`
  (passwords off, `AllowUsers` the console's user, root refused, a laptop
  that stops answering dropped after 15 minutes), checked with `sshd -t`,
  and SSH enabled and started. Half on is rolled back.
  System access that's on stays as it is, untouched; where it's off there's
  no sudo rule.
- **System access** (the card's `couchmix-system-dev`, at boot):
  `/etc/sudoers.d/couchmix-dev` (NOPASSWD), checked with `visudo -cf`
  before it's put in place, and the extras: the reboot fallback's dry run
  (`~/.config/couchmix/reboot-dry-run`) and the user in `systemd-journal`
  (the bench reads the journal), only what wasn't there, each written
  down before it's made, so an install stopped part way leaves nothing off
  doesn't take.
- **Finding it:** couchmix-system keeps an mDNS record up from start to
  stop, whatever the network (`announce.py` over `mdns.py`, through
  avahi): `_couchmix._tcp` on port 7979, TXT `txtvers=1`, `id=` (a hash
  of the machine-id, `info.console_id`) and `state=` `dev` (developer
  mode on, the pairing listener up, first-time setup or not), `setup`
  (the first-time setup runs, and nothing can pair) or `off`. `couchmix
  find` reads it.
- **Pairing:** while developer mode is on (a dev console's too),
  couchmix-system listens on TCP 7979, every address, only from a
  private (RFC 1918), unique local, link-local or loopback address or one
  of the console's own networks. `couchmix pair` sends its public key
  (ed25519, ECDSA or RSA of 2048 bits or more, no options) with a
  commitment to a nonce, gets the console's id, its ed25519 host key and
  a nonce back, then reveals its own; the TV asks "Allow this computer?"
  with a 6-digit code made from both keys, the id and both nonces. The
  person reads it to the computer, which checks it against its own and
  only then pins the host key and says to choose Allow. Allow adds the key
  to `~/.ssh/authorized_keys`, written again from what was parsed; Don't
  allow, 5 minutes without an answer, or developer mode going off add
  nothing. The computer asks for the answer with `pair_wait` (its session
  is kept 10 minutes after). One prompt at a time, one new request a
  second from anyone, and after 5 prompts declined or run out in 10
  minutes none for 10 minutes. The first-time setup doesn't hold it up:
  the launcher puts the prompt over its screens. The code is never logged and never sent over the
  network. devmode.py's docstring has every message and error.
- **Game development pairing** adds `"access": "development"` to the
  opening request. The kit checks for a matching reply before revealing
  its nonce, and each side includes the access type when computing the
  code. The service writes the [OpenSSH `restrict` and `command` options](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT)
  on that key in the existing `authorized_keys` file. The command starts
  the installed `couchmix-console/supervisor/dev_agent.py` with an empty
  environment and isolated Python. OpenSSH denies forwarding, PTYs and
  user SSH startup scripts. A random credential ID in the command binds
  the session to the grant. Re-pairing a revoked key creates a fresh ID.
- **Pairing from the card:** `couchmix prepare-card` writes the kit's key
  (`couchmix-dev.pub`) and a fresh secret (`couchmix-dev.secret`) on the
  card; at boot the key goes in and the helper moves the secret to
  `~/.config/couchmix/dev-card-secret`. On the same port, `couchmix dev`
  sends `{"card": 1, "card_id", "nonce"}` (the id is the first 16 hex of
  the secret's SHA-256); a console holding that secret answers with its
  id, host key, user, a nonce of its own and an HMAC-SHA256 under the
  secret over all of them and the computer's nonce, which the computer
  checks before it pins the host key, and the computer answers with an
  HMAC over the console's nonce (`card_ack`). Then the secret is spent
  (removed), and the launcher says "<name> is paired, from the card" in a
  toast (the state's `pair.last`, result `card`). No secret, or another
  card's, is `no_card` either way; a wrong ack is `bad_ack` and leaves
  the secret (whatever is in between saw the id). No prompt, so none of
  the prompt's limits, only the listener's (nearby, connections, lines).
  The secret works only while developer mode is on; it goes when
  developer mode goes off, once used, or 30 days after couchmix-system
  first saw it with the clock set from the network
  (`/run/systemd/timesync/synchronized`: a first boot's clock is the
  image's, which would make a new card look months old).
- **Off:** the keys first (couchmix-system, as the user;
  `authorized_keys2` too, though the drop-in has sshd read
  `authorized_keys` only), then the helper: the sudo rule, SSH stopped and
  disabled with its sessions ended, the drop-in, the card's secret, and
  the extras it made: system access goes with developer mode.
- **The card's files:** on its boot partition (`/boot/firmware` on Pi 5;
  on ROCK 5C, whose Armbian `/boot` is ext4 that a computer can't write,
  the image's own FAT partition, `COUCHMIX`, mounted at
  `/boot/couchmix-card`), which the image marks with `couchmix-boot.txt`
  (first line `couchmix-boot 1`) so the dev kit's `couchmix prepare-card`
  can find it on a computer. At boot `couchmix-devmode-boot.service`
  (before NetworkManager) takes each once:
  - `couchmix-wifi.json`, `{"ssid", "psk", "hidden"}`, checked strictly
    (the name 1 to 32 bytes of UTF-8, the password null for an open
    network, 8 to 63 printable ASCII characters or 64 hex digits): a
    NetworkManager keyfile, `/etc/NetworkManager/system-connections/couchmix-card-<hash>.nmconnection`
    (root's, 0600: the password on no command line), whatever developer
    mode is. The card's file is overwritten with zeros and removed, a
    wrong one too, with a `.bad` note saying why. The Wi-Fi country is
    still found as ever. WPA2 (and WPA2/WPA3) networks: the keyfile says
    `wpa-psk`, so a WPA3-only one won't join from the card.
  - `couchmix-dev.pub`: its first public key into `authorized_keys`, and
    developer mode on (recovery, for a console that can't reach its
    screen, and prepare-card's key); renamed `.used` (`.bad` without a
    key).
  - `couchmix-system-dev`, empty: developer mode on with system access;
    renamed `.used`.
  - `couchmix-dev.secret`, one line of 64 lowercase hex digits: the card's
    pairing secret, written as the console's user to
    `~/.config/couchmix/dev-card-secret` (0600, nothing followed) while
    developer mode is on, for couchmix-system's card pairing. The card's
    copy is overwritten with zeros and removed (renamed `.bad` when it
    isn't a secret; removed, not taken, while developer mode is off).
- **Legacy development consoles** retain their existing locked-on state when
  the old `/etc/couchmix/devmode-setup-sh` marker is present or the user is
  already in the sudo group. A freshly installed A/B image obtains system
  access from the developer card and supports switching developer mode off.

An image needs: `install.sh USER` (run in its chroot),
openssh-server installed and disabled (its host keys are made at first
boot, before developer mode goes on, and pairing hands out the ed25519
one), avahi-daemon and python3-dbus-fast (for the mDNS record), a
console user who isn't in the sudo group, and `~/couchmix` the user's
own. The helper is part of the OS, root's: an
update of Couchmix's own code doesn't replace it.

## Tests

Standard library only:

```sh
cd system && python3 -m unittest discover -s tests
```

The Wi-Fi tests (`tests/test_network.py`) run there against the sim's
pretend nmcli, and the same tests against the real nmcli over
python-dbusmock's NetworkManager template, from the repo root:

```sh
docker build -t couchmix-nm-test system/sim/nm
docker run --rm -v "$PWD/system":/system:ro -w /system couchmix-nm-test python3 -m unittest tests.test_network
```

The trixie container runs PipeWire and WirePlumber with simulated Pi HDMI,
USB-C DisplayPort and Bluetooth outputs. It checks that a playing game
follows the switch to Bluetooth and back to HDMI. Run from the repo root.

```sh
docker build -t couchmix-pipewire-test system/sim/pipewire
docker run --rm -v "$PWD":/repo:ro -v "$PWD/system":/system:ro couchmix-pipewire-test sh /system/sim/pipewire/check.sh
```

To run only the WirePlumber endpoint check, use the same image with
a simulated BlueZ adapter on a private bus. The Odin configuration must
offer just SBC and aptX playback. TV boards must register no audio endpoints.

```sh
docker run --rm --network=none -v "$PWD":/repo:ro couchmix-pipewire-test dbus-run-session -- python3 /repo/system/sim/pipewire/check_bluetooth.py
```

The power tests launch a native arm64 game, pause it, and check its save on disk
before the system asks logind to reboot. From the repository root on an arm64
Linux host with user namespaces enabled, build the console test image and run
its headless compositor. This image includes the C compiler, SDL2 headers,
bubblewrap and the Couchmix runner components used by the tests.

```sh
docker build -t couchmix-sim -f console/sim/Dockerfile console
docker run --rm --privileged -v "$PWD":/repo:ro -w /repo/system couchmix-sim sh -ec \
  'CONSOLE=/repo/console . /repo/console/sim/start-labwc.sh && python3 -B -m unittest -v tests.test_power_real'
```

The EDID reading against edid-decode, over its corpus of real TVs' and
monitors' EDIDs:

```sh
docker build -t couchmix-edid-test system/sim/edid
docker run --rm -v "$PWD/system":/system:ro couchmix-edid-test python3 /system/sim/edid/check.py
```

Developer mode: `tests/test_devhelper.py` (the keys it takes, the sudo
rule through visudo, on, off, the two tiers, the extras, and the card's
files over a pretend root: the key, system access, the secret and the
Wi-Fi keyfile, each wiped from the card) and `tests/test_devmode.py`
(over the socket, with pairing over
real TCP: the spec's test vector for the code, every message and error,
the limits, the listener and the record following developer mode, system
access as the helper's state has it, and pairing from the card: both
proofs, no_card, bad_ack, the secret spent, and its 30 days)
run with the rest; `tests/test_service.py` has the identity and the
record's state against a pretend announcer. End to end, as root, in a
systemd container that stands in for a household console, with another
container as the Mac (about a minute), from the
repo root:

```sh
python3 system/sim/devmode/run.py
```

To check the restricted SSH command on its own, use the same image
in a disposable container with only a loopback interface. The test runs
the kit's pairing exchange, both console services and OpenSSH. It checks
PIN authorization, disabled forwarding, command and environment isolation,
and revocation during an upload while a separate full-access key stays valid.

```sh
docker build -t couchmix-devmode-e2e system/sim/devmode
python3 system/sim/devmode/restricted.py
```

The time zone (`tests/test_timezone.py`) runs with the rest: tzdata's
zones as the picker lists them, the look-up against a server on
localhost (one GET, nothing else sent; a certificate nobody signed
refused; only the answer's zone read), and the flow against a pretend
timedated: looked up once online, never without the marker, only the
picker's zones taken, tried again later but 8 times at most, a restart
neither hurrying nor forgetting that, a refused answer set again without
asking again, how it was set kept, the household's choice.
The polkit rule against the real timedated is checked on the image
(`image/test-firstboot.sh`).

The Wi-Fi country (`tests/test_wificountry.py`) runs with the rest: the
Pi's recorded scan read, the choice, and the flow against a pretend radio
and helper (`sim/fake_iw.py`). The root helper itself, installed by
`root/install.sh` in a trixie container with systemd and polkit, by hand
(what it writes, what it refuses) and as couchmix-system starts it, as
the console's user (its sandbox, and what polkit refuses), with
couchmix-system's side against it; iw, rfkill and nmcli are stand-ins
there:

```sh
docker build -t couchmix-wifi-country-test system/sim/wificountry
docker run -d --name couchmix-wifi-country-test --privileged --cgroupns=private -v "$PWD/system":/system:ro couchmix-wifi-country-test
docker exec couchmix-wifi-country-test python3 /system/sim/wificountry/check.py
docker rm -f couchmix-wifi-country-test
```

## Running it

On the Pi, `console/setup/deploy.sh` copies this directory to `~/couchmix-system`
and the factory image installs the unit; `system/deploy.sh --who "<who>"
couchmix@couchmix.local` updates just this, waiting while someone else holds
the Pi's claim (`console/setup/claim.sh`). To ask it things over SSH:

```sh
python3 -m couchmix_system --send '{"cmd": "status"}'             # from ~/couchmix-system
python3 -m couchmix_system --send '{"cmd": "set_mode", "mode": "1280x720@60000"}'
python3 -m couchmix_system --send '{"cmd": "keep_mode"}'
python3 -m couchmix_system --send '{"cmd": "power", "action": "reboot"}' --follow 15
python3 -m couchmix_system --send '{"cmd": "screen_power", "on": false}'   # the TV loses signal
python3 -m couchmix_system --send '{"cmd": "set_screen_off", "seconds": 60}'
python3 -m couchmix_system --send '{"cmd": "inhibit_idle", "key": "bench", "seconds": 3600, "reason": "soak"}'
python3 -m couchmix_system --send '{"cmd": "devmode"}'                  # developer mode, as it is
python3 -m couchmix_system --send '{"cmd": "devmode_pair", "accept": false}'   # Don't allow, for what's on the TV
python3 -m couchmix_system --send '{"cmd": "wifi_country"}'       # the country, and the setup's list
python3 -m couchmix_system --send '{"cmd": "time_zone"}'          # the zone, and the picker's list
```

For hardware diagnostics, hold the Pi's claim and copy the checks from the
repository root. Build the native probe using the [console diagnostics guide](../console/README.md#native-diagnostics).

```sh
rsync -a --exclude '__pycache__/' system/pi couchmix@couchmix.local:couchmix-system/
couchmix push ~/couchmix-diagnostics/probe
```

Then, on the Pi:

```sh
python3 ~/couchmix-system/pi/check_sound.py           # the probe's tone at 80, 40 and muted
python3 ~/couchmix-system/pi/check_sound.py --source tone   # the same sine from pw-play
python3 ~/couchmix-system/pi/check_tick.py            # one tick per volume step, none stacked when held
python3 ~/couchmix-system/pi/check_restart.py press   # with the Local Dev probe running, restarts the console
python3 ~/couchmix-system/pi/check_restart.py after   # once it's back
```

A sink's monitor hears what goes into the sink, before its volume and mute,
unless `monitor.channel-volumes` is on: `check_sound.py` turns it on for the
recording and off after.
