# Couchmix console services

The supervisor launches a web or native Linux game from its installed folder in
a systemd scope using bubblewrap, seccomp, and a dedicated Wayland proxy. The
library manages GitHub releases, itch.io builds and developer builds. Input and
Bluetooth services route controllers and handle the Home button.
[Making games for Couchmix](https://developer.couchmix.gg/docs/)

The supervisor's data directory defaults to `~/couchmix` and can be set
with `--home`. Each installed game and Local Dev build needs a root
`couchmix.json` with exactly one entry in `games` and an explicit launch
target (`exec` for native builds, `entry` for web packages). The lowercased
key is the game's slug. The CLI selects that
entry from the [repository manifest](https://developer.couchmix.gg/docs/reference/manifest/)
when packing or syncing a game.

| Source | Game ID | Game path under the data directory |
|---|---|---|
| Local Dev | `dev:<slug>` | `dev/<slug>` |
| GitHub | `github:<owner>/<repo>/<slug>` | `github/<owner>/<repo>/<slug>` |
| itch.io | `itch:<numeric-game-id>` | `itch/<numeric-game-id>` |

GitHub and itch.io installs use a `release-<hex>` directory under the game path.
Saves use the same game path under `saves/<profile>/`. When only Guests are
playing, `/save` is a temporary 64 MiB folder instead. Downloads under
`data/` are shared across profiles for that game. Games in the same
repository share a release-list request when polling for updates.
Their installed versions, channels and data are independent.

Each game shares its Mesa shader cache at `caches/_shared/<game path>/mesa`
across profiles. Native games also mount a shared engine shader cache at
`caches/_shared/<game path>/shaders` (`/var/cache/shaders`, exposed as
`COUCHMIX_SHADER_CACHE_DIR`). Web games mount `caches/_shared/<game path>/web`
over Chromium's GPU shader cache subdirectories under `/save/webdata/*` so
WebGL2 shaders persist across profiles without entering player saves. The
active profile (or the primary player's profile in a multi-profile session)
keeps its own XDG cache at `caches/<profile>/<game path>/xdg`; Guests on
their own use `/tmp/.cache`. Each mounted cache directory has an independent
limit of 128 MiB and 5,000 files and directories (Mesa uses a 112 MiB soft cap
and the web runtime sets a 24 MiB per-backend GPU cache cap so internal eviction
runs before the hard limit), so an oversized XDG cache never clears a healthy
shared shader cache and junk written to a shared cache still heals on exit.
Uninstalling retires all caches for that game. At startup, the library discards
any legacy per-profile Mesa directories in the background because a game could
have written private files there.

Games can opt into install-time shader compilation with `"prepare_shaders"` in
`couchmix.json` (a native argv list or a web `.html` entry). On GitHub and
itch.io installs and updates, the supervisor runs the hook after publishing the
release inside an isolated prepare jail (read-only `/app`, shared shader caches
writable, temporary 64 MiB `/save`, no network, `/data`, saves, controllers, or
audio, offscreen via `couchmix-wlproxy --prepare`, 120 s timeout, skippable, and
non-fatal) and records `caches/_shared/<game path>/prepared.json` keyed by
`(asset_id, mesa_id, web_runtime_id)`. If another game is open during install,
or after an OS Mesa or web runtime upgrade, preparation is deferred to the next
launch. Evicting a shared shader cache at game exit removes `prepared.json` so
the cache can be rebuilt.

On the first web installation the library fetches the
[runtime pinned by the OS](runner/web_runtime_pins.py) for the console CPU.
It verifies the size and SHA-256 and installs the bundle under
`runtimes/web/<release>-<first 12 digest characters>/` on the persistent
partition. Only web launches mount this directory read-only at `/runtime`.
The supervisor checks for the required version again on launch. Previous
versions remain available during an A/B trial. See the
[runtime build guide and hardware probe](web-runtime/README.md).

Each game scope requests `TasksMax=15%` of the system-wide task limit.
Each thread in the game, bubblewrap, and their helper processes counts
toward it. To set an absolute limit, pass a positive integer with
`--tasks-max N`.

On PCs with AMD graphics, the supervisor checks GPU memory once a second.
It adds private resident VRAM and GTT to the game's cgroup memory use
when enforcing the limit. The out-of-memory event reports the GPU share.

## itch.io preview

For searching, pairing, purchases and receipt recovery, see
[Play an itch.io game](../sites/developer.couchmix.gg/src/content/docs/publish/itch-play.md).
Public Search and installed play work without an OAuth client.
Set the approved device grant's public `CLIENT_ID` in
[itch_config.py](supervisor/itch_config.py) to enable linking and online
installs. Players scan a QR code, compare the code on itch.io with the TV
and approve access. The console polls itch.io directly.
`BUY_INSTALL` controls only new paid checkouts. With it off, linked
players can still install authorized games, try demos, recover purchases
and download updates.
See [the rollout checklist](ITCH-ROLLOUT.md) before enabling a pilot.

The public lookup address `itch:creator/project` resolves to a numeric ID.
The first validated package binds its manifest slug to that ID. Uninstall
keeps this binding and personal saves. If a new release changes the slug,
ask the creator to restore the original slug. A verified project rename
with the same ID can be found by searching for the new address. Neither a
matching title nor a recycled address transfers saves to another project.

The supervisor retrieves a complete download from itch.io and validates
its channel, build, embedded manifest and archive. Installed bytes are
shared locally. Playing them offline never checks for a purchase. Each
update or reinstall needs fresh file access. Disconnecting one profile
removes only its local link. To revoke access across consoles, use
[itch.io API key settings](https://itch.io/user/settings/api-keys).

The database stores a profile's account ID, display name, consent scopes,
client ID, revision and an opaque credential reference. The bearer is in
`.itch-credentials/` under the supervisor's data root, outside game mounts.
The directory is mode 0700 and each separate credential file is mode 0600.
Administrators and processes running as the console user are trusted.
Local profiles do not isolate that OS account. Use `couchmix pair --development`
to grant limited game development access through the installed agent.
Plain `couchmix pair` grants a shell that can read profile credentials.
Reserve full access for trusted administrators. Exclude the credential
directory from backups, diagnostic archives and exports. Do not collect
QR images, verification URLs, device or authorization codes, request
bodies, signed storage locations or core dumps. After a restore without
credential files, connect again from the affected profile.

## Failure evidence

Launch replies and events include a `launch_id` and a source fingerprint. The
fingerprint covers the named Python files in `supervisor/`, `runner/`, and
`library/`, the native sources in `runner/`, and the optional developer crash tracer. The identity also records the shim path and digest. When no shim is
found, `launcher_shim_error` says so. The supervisor computes it once before
accepting launches.
The `game_pid` event and `status` response bind the game PID and process start
ticks to that launch, its wrapper PID, and its scope. Collectors use this
identity instead of searching for another process with the same executable.

One background worker samples the current game's threads every 250 ms. It
retains one bounded sample, including process start time, states, and wait
channels. Samples contain at most 64 threads. Truncation and unreadable threads
remain explicit. The worker never holds the supervisor lock.

Deadline kills use that cached sample. They never read proc files or wait for
sampling. A `tasks_max` kill sends SIGTERM first and has no deadline, so it
takes one bounded sample after the trigger and before the signal. The signal precedes diagnostic serialization and log submission.
The `kill` event includes the thread sample in `diagnostics.threads`.
Its identity includes the launch, game ID, profile, wrapper PID, game PID, and
scope. Observation, completion, and signal-request timestamps use monotonic
nanoseconds. `signal_ns` names the signal-request boundary, not kernel delivery.

Only a complete, verified sample observed less than one second ago has status
`ready`. A sample observed before such a trigger has status `cached`.
Stale, missing, truncated, unverified, and wrapper-only evidence remains marked.
Such evidence cannot establish a passing diagnostic capture. Sampling records
save-worker progress when that service provides a nonblocking snapshot.

## Deploying to a development console

Boot the Couchmix A/B image for your device. On x86_64, install to the
internal drive first. For the AYN Odin 2 Portal, provision system access
with `--system` when flashing over USB-C. For removable media, use
`couchmix prepare-card --system`. Pair the computer.
From the repository root, run:

```sh
console/setup/deploy.sh --who "<who>" couchmix@couchmix.local
```

This deploys the console, launcher and system into `/data/dev-override/` and
refreshes the user services. `launcher/deploy.sh` and `system/deploy.sh` each
refresh just that component. Deploy lists changed files that are installed
when the OS image is built, including compositor settings, udev rules and
root helpers. Rebuild the image to apply those changes.
Developer mode with system access also makes
the reboot fallback log while you test. Turning developer mode off restores
the factory application. See [Flash and develop](../image/README.md#flash-and-develop).

## On a Radxa ROCK 5C

Couchmix supports the standard **Radxa ROCK 5C** (`RK3588S2`, Mali-G610 MC4 GPU,
2 GB – 32 GB RAM). The cost-down **ROCK 5C Lite** (`RK3582`) fuses off the Mali
GPU and has no hardware 3D acceleration; runner diagnostics require `/dev/dri/renderD*` and reject GPU-less boards.

Hardware setup before booting a ROCK 5C:
- **External IPEX antenna (mandatory)**: ROCK 5C has no PCB trace antenna for
  its soldered AIC8800D80 Wi-Fi 6 / Bluetooth chip. Attach a 2.4/5 GHz IPEX
  antenna, or Wi-Fi scans and Bluetooth pairing (`-85 dBm` floor) will fail.
- **USB-C power**: Use a **fixed 5V / 3A–5A** USB-C supply (ROCK 5C does not
  negotiate higher PD voltages; never attach a dumb fixed 9V/12V adapter).
- **Cooling**: Attach a heatsink (and PWM fan on the 2-pin header for sustained
  3D play).

The ROCK 5C image enables the Panthor overlay, includes the Mali-G610 CSF
firmware and uses the Debian Mesa graphics drivers. It disables USB
autosuspend for the onboard AIC8800D80 wireless module.

The supervisor automatically scales each game scope's `MemoryMax` from
   `/proc/meminfo` by reserving 512 MiB for the console and assigning the
   remaining whole MiB to the game. The limit includes the game's
   GPU buffers: the kernel charges them to the game's scope. The supervisor
   adds the GPU driver memory that the kernel does not charge (panthor's
   tiler heaps). `couchmix-lsto` uses
   standard Bluetooth Core Spec HCI opcodes (`0x0c36`/`0x0c37`) and works
   without vendor-specific HCI commands.

## Sharing the Pi

Several sessions, people's and Claude's, use the same Pi. Claim it before
you deploy to it or run tests on it, and release it after:

```sh
setup/claim.sh couchmix@couchmix.local "<who>" "<what>" <minutes>   # take it, or renew yours
setup/claim.sh couchmix@couchmix.local release "<who>"
setup/claim.sh couchmix@couchmix.local                              # who holds it
```

The claim is `~/couchmix/claim.json` on the Pi: who, what, and until when
(epoch seconds, by the Pi's clock). An expired claim counts as none. While
someone else holds one, `claim.sh`, the three deploy scripts
(`setup/deploy.sh`, `../launcher/deploy.sh`, `../system/deploy.sh`), the
soak (`run` and `clean`) say who and what
and wait; `--no-wait` gives up
instead, with exit 75. They go ahead under your own claim when they know
your name: `--who "<who>"`, or `COUCHMIX_WHO` in their environment (on
the Pi's side of an ssh, for the soak; a
`systemd-run` unit doesn't get your shell's, so put `--who` on its command
line). `<who>` has to be yours alone: two agents under one name don't
wait for each other, and either one's release ends the claim for both.
`claim.sh` and the deploy scripts wait on the Mac, one short ssh call
every 15 s (`COUCHMIX_CLAIM_POLL`), so stopping them leaves nothing on the
Pi that would take it later. `system/pi/check_restart.py` (which restarts
the Pi) doesn't look at the claim: hold yours while you run it. `setup/claim.py` has the rest, and
`tests/test_pi_claim.py` tries it all against a fake ssh.

## Native diagnostics

The test projects in `carts/` exercise SDL2 input, sound and saves
(`probe`), GLES rendering (`hello-gl`), SDL3 (`hello-sdl3`) and multi-profile
sessions (`time-trial`). Build them with the ARM64 simulator from the
repository root. The output is four
ordinary game folders, each containing `couchmix.json` and `bin/game`.

```sh
docker build --platform linux/arm64 -t couchmix-sim -f console/sim/Dockerfile console
mkdir -p "$HOME/couchmix-diagnostics"
docker run --rm --platform linux/arm64 --user "$(id -u):$(id -g)" \
  -v "$PWD/console/carts":/src:ro -v "$HOME/couchmix-diagnostics":/out \
  couchmix-sim make -C /src OUT=/out
```

To test the two time trials with the kit, build for the console's CPU and
copy the web sample outside this Git checkout. Use names that exist on your TV.

```sh
cp -r console/carts/time-trial-web/. "$HOME/couchmix-diagnostics/time-trial-web"
(cd "$HOME/couchmix-diagnostics/time-trial" && couchmix run --players 1:Chris,2:Leo)
(cd "$HOME/couchmix-diagnostics/time-trial-web" && couchmix run --players 1:Chris,2:Leo)
```

Change paint with Left or Right, sprint
with 24 presses of A, and reset the lane with B. Launch again with
`--players 1:Leo` to see P2’s paint and the family leaderboard. For the
launcher picker, connect two controllers, use `couchmix push` and select
the game on the TV.

For an interactive check, run `couchmix push ~/couchmix-diagnostics/probe --launch`
from a paired laptop. To run the soak, hold the console's claim and copy the
built fixtures and bench to the development console.

```sh
ssh couchmix@couchmix.local 'mkdir -p couchmix-console/carts/out'
rsync -a console/bench couchmix@couchmix.local:couchmix-console/
rsync -a ~/couchmix-diagnostics/ couchmix@couchmix.local:couchmix-console/carts/out/
ssh -t couchmix@couchmix.local 'python3 ~/couchmix-console/bench/soak.py run --who "<who>"'
```

The soak copies each selected build into its own Local Dev folder and calls
`dev_register`. Pass `--games probe,hello-gl,hello-sdl3` to exercise all
three. Afterward, `soak.py clean --who "<who>"` removes the marked copies.

## Bluetooth manager

`bt/couchmix_bt.py` keeps a NoInputNoOutput agent registered as BlueZ's
default and the adapter pairable, and takes commands on
`$XDG_RUNTIME_DIR/couchmix-bt.sock`: `status`, `list`, `pair_start`,
`scan`, `pair_cancel`, `pair_liven` (the pairing screen sends it when
someone wakes the console or plugs in a display: it brings a multi session
back to fast bursts and lets pads that failed try again), `disconnect_pad`,
`disconnect_pads` (disconnect one or all connected Bluetooth gamepads without
holding discovery or touching BT audio), `forget` and
`answer` (for prompts). Its docstring has the full protocol. Everything it sees, including every RSSI reading during a
pairing or scan session, goes to `bt-events.jsonl` in the results directory.

The `list` command returns saved controllers in `pads` and headphones and
speakers in `audio`. On boards with `audio.bluetooth`, `audio_scan_start`
reports nearby audio candidates in bursts. The search stops on
`audio_scan_stop`, controller pairing, selection or client disconnect.
Only an explicit `pair_device` request starts an audio pairing. Use
`connect`, `disconnect` or `forget` with a saved device's address.
Selecting a new output disconnects the previous one once the new one is
ready. At startup, the manager tries the last active trusted output once.
Discovery or explicit selection takes priority over that attempt.

Nothing scans unless someone asks. The launcher's pairing screen sends
`{"cmd": "pair_start", "multi": true}` when it opens: couchmix-bt runs
discovery in bursts and pairs, trusts and connects every gamepad in
pairing mode at -85 dBm or stronger, one at a time, until the screen sends
`pair_cancel` (or its connection drops). The bursts are 5 s every 15 s
for 2 minutes after the screen opens, a pad connects or a new one is
heard, and 1.5 s once a minute otherwise. They're for the Pi 5's Wi-Fi,
which shares the chip with Bluetooth: discovery nonstop took it off the
network, and most of its packets wait out each burst.
There's no discovery around a connection: a gamepad that
BlueZ says is Connected or Paired ends a burst under way, and the next
waits while its driver sets it up and 15 s after (`--settle`), or until
it disconnects; bt-events logs each `hold` and each burst it holds back
(`bursts_held`). A pad that
fails is tried again a few seconds later, three times at most, and
doesn't end the session. A `pair_start` without `multi` pairs the first
gamepad and ends, for tools and tests.

A gamepad that's connected with no input device 12 s later (its driver's
probe failed, as hid-nintendo's did on a choked radio) is disconnected
once, so it reconnects and gets probed again; it's not done again to the
same pad for a minute, then two, four, up to 16. So is one with a motion
sensor that sends nothing at all in the 5 s after its input devices
appear (`silent_pad`, `--silent-wait`): the 8BitDo can come up like that after
a pairing, while a still pad's sensor reports nonstop.
couchmix-bt reads the pad's event nodes itself, read-only, for those
seconds. A pad without a motion sensor reports nothing while it lies
still, so it's never called silent. bt-events logs every checked
connection (`pad_setup`: when its input device came, and its first
event).

On the Pi it needs `python3-dbus-fast` and runs as `couchmix-bt.service`, part
of `couchmix.target`. To look around without changing anything (no pairing,
trusting, connecting or removing; the agent rejects every request):

```sh
bt=couchmix-console/bt/couchmix_bt.py
python3 $bt --read-only --results /tmp/bt &
python3 $bt --send '{"cmd": "status"}'
python3 $bt --send '{"cmd": "scan", "seconds": 20}' --follow 25
kill %1
```

A multi session lasts as long as the connection that started it, so from a
shell it runs for `--follow`'s seconds:
`python3 $bt --send '{"cmd": "pair_start", "multi": true}' --follow 60`.

On the Mac, `--backend fake` needs only Python: a pretend adapter with one
paired pad, where every pair or scan session finds a new gamepad after 2 s, and a
`fake` command puts pads in pairing mode (an open pairing screen finds them
at once) and makes them drop, wake, unplug themselves or ask for
authorization.

The tests run it against python-dbusmock's `bluez5` template on a private
system bus in Docker, extending the template at runtime with gamepads that
turn up during discovery, `Bonded`, Pair errors and calls into the agent:

```sh
bt/run-tests.sh
```

## Parental controls

The supervisor owns the console PIN, the rolling failure window and the shared
approval for each installed GitHub or itch.io release in `meta/library.sqlite3`. A
successful PIN prompt authorizes its stated task. Only **Temporarily lift
restrictions** opens the full library. The session ends when its launcher
disconnects, the active player changes, the screen turns off, the console
sleeps or restarts, or someone chooses **Restore restrictions**.

The supervisor measures the 30-minute PIN cooldown using elapsed time,
including time asleep. Clock corrections during the same boot do not
affect it. After a reboot it uses the saved deadline and caps the remaining
wait at 30 minutes if the clock has moved back.

A restricted launch uses the shared internet choice. **Play once** always
runs offline. Data already downloaded under `data/` stays available to all
players of the game. A paused adult game needs adult access again, even if a
child may start the same game offline.

An itch.io purchase grants access to a file. A parent still decides which
installed builds everyone can play. Review the installed content rating
and internet request again after an update or demo replacement, even when
the displayed version stays the same. Uninstalling removes the grant.

### Game development

Use `couchmix pair --development` to request game development access. The TV
shows the laptop's fingerprint, code and permissions before asking for the
parent PIN when controls are enabled. Anyone with the laptop can send a game,
including code written by someone else. Only approve computers you trust.

The console runs the [installed agent](supervisor/dev_agent.py) for that key.
It can sync a project, start a sandboxed playtest, restart its own playtest
and read shared Local Dev logs and performance. Full console access is a
separate grant. A development key cannot run shell commands or reset the PIN.

An explicit push or playtest opens the shared Local Dev shelf. Projects with
the same slug share a build and internet setting. Each player keeps separate
saves and play history. Internet starts off and the parent's choice applies
across edits, even during temporary adult access. GitHub releases keep their
own approvals. A profile switch, sleep or restart ends the session. Run the
kit command again on an approved laptop to start another. Turning off the
display alone keeps both Local Dev and Play once sessions alive. Before
sleep, the system gives a closing playtest time to save.

Open **Settings → System → Game development** and select **Game development
laptops**. Revoking a laptop stops its watches, transfers and playtests.
Projects and saves stay on the console.
Revoking a full console key disconnects all active SSH sessions for the
console user. Other approved computers can reconnect.

### Forgotten PIN

Close any game first. From a computer that already has **full console
access**, connect as the console user over SSH and run the following command
on the console.

```sh
python3 ~/couchmix-console/supervisor/clear_parent_pin.py
```

The command stops and restarts the supervisor, turns off controls and clears
shared approvals and cooldowns. It preserves profiles, saves, installed games,
normal settings and paired computers. Set a new PIN in Settings and choose
the shared games again. Without a computer that still has full access there
is no PIN reset on the console.

## Player-initiated reports

The reporter runs alongside the other user services. The launcher asks
`couchmix-reporter.sock` for status and sends a `report` request only when
the player chooses to share diagnostics. A failure or a restart alone
never authorizes an upload. The reply acknowledges local storage. A separate
`delivery` event confirms acceptance by Sentry. The event ID in the optional
phone link connects feedback to the same report. A four-character report
code can collide, so confirm the event and timestamp before acting on it.

The sampler retains two minutes in RAM. Only a typed subset of the local
diagnostics can reach the queue. The local boot marker separates monotonic
clocks across reboots. Previous-session reports contain only events with
a matching marker, when available. An update attempt ID distinguishes two
rollbacks of the same release. The supervisor records that attempt in its
local boot markers only when running the matching trial slot and release.
A rollback report uses the failed trial's timeline only if the markers
identify one previous boot. Otherwise it omits the timeline. Neither
identifier leaves the console.
Approved reports persist under `~/couchmix/results/reporter/queue/` for up
to 72 hours, at most ten reports or 3 MB, oldest discarded first. Exclude
the reporter directory from exports and backups.

Queue age uses time since boot, including suspend. The reporter saves
these times under the user runtime directory so a service restart or
network clock correction cannot prematurely expire a report. After a
reboot it waits for clock synchronization before checking persisted
reports for expiry and sending them. When a report is prepared before
clock synchronization, Sentry assigns its receive time and the timeline
retains relative timings.

Both public Sentry destinations in the checkout are empty. Official builds
use the Actions repository variables `COUCHMIX_SENTRY_CONSOLE_DSN` for the
image and `COUCHMIX_SENTRY_WEB_DSN` for the [website](../sites/couchmix.gg/README.md).
Supply two public client keys from the same project. Never put an account
token in either variable. Keep IP and geographic scrubbing enabled and
verify the site origin, attachment limits and [privacy disclosure](https://couchmix.gg/privacy/)
before enabling reports. On a development console, explicitly set
`COUCHMIX_REPORT_DSN` in the reporter's environment to use a test project.
The default checkout, simulator and automated tests do not send reports.

Search the private project for `report_ref:CM-XXXX`. Review linked feedback
and the three attachments. When promoting a bug through Sentry's GitHub
integration, write a public reproduction summary and omit private reports,
attachments, email addresses and phone links. A reporter who supplied a
GitHub handle for updates can be mentioned on the issue.

### Optional native crash traces

Store crash tracing is off by default. On a test image, add
`--crash-traces` to the supervisor command or pass
`--game-env COUCHMIX_CRASH_TRACE=1`. Only dynamically linked GitHub and
itch.io games get the optional preload. Missing shims leave games playable.
Developer tracing still requires its shim and keeps local symbolization and
line buffering. Developer frames never enter reports.

For a fatal signal the shim records up to 25 executable file offsets. If the
faulting instruction belongs to a shared library, it checks the mappings at
the time of the fault, including libraries opened after launch. The
supervisor reads at most 8 KiB from that run's log and the reporter checks
the offsets and recognized library names again. Only those fields can
enter a report. The fingerprint uses the library and offset, then the first
game offset if available, and finally the exit status. For an abort
delivered by libc, grouping skips the shared signal delivery routine
and uses the game caller or exit status. A game's log can
imitate a marker, so treat offsets as diagnostic hints.

Static executables and web games skip preloading. Engines such as Godot may
install a different handler. An x86-64 build without frame pointers may
only yield the faulting address. A missing trace leaves normal crash
detection, exit details and the timeline intact.

Before turning this on in release images, check each of Pi 5, ROCK 5C and
x86-64 with representative SDL2, Vulkan, Godot and Unity or custom store
games. Compare the same builds with tracing off and on. Exercise repeated
launch, play, suspend, resume, exit and return to Home, then run a sustained
session and compare crashes, memory, responsiveness and frame timing.
Use a controlled crash fixture to check later-loaded libraries, signal
reporting, privacy and clean recovery. Keep the default off until the
reporting release is stable and the board checks pass.

Initial verification covered 96 x86-64 launches across SDL2, SDL3,
headless Godot and a custom Vulkan workload. The 88 traced launches
included 108 SDL pause/resume cycles. These were software-rendered runs.
Uncapped multithreaded llvmpipe hit harness deadlines. At a comparable
frame count, the untraced GL run also exceeded the 15-second shutdown
deadline. All six bounded repeats passed. Orange Pi 5B and Orange Pi 6
each passed 80 isolated AArch64 probes for normal buffering, engine and
chained signal handlers, reused save file descriptors, executable crashes
and a late-loaded test library with the board's Mesa filename.
The Pi 5, ROCK 5C and physical GPU matrix remains open.
