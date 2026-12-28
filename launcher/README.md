# Couchmix Launcher UI

The Couchmix Launcher UI, in Qt Quick (QML) with Python for the sockets.

The full Launcher product also includes the console services, runner, and SD card
image in this repository. See the [repository overview](../README.md).

| Path | What |
|---|---|
| `couchmix_launcher/console.py` | The logic, without Qt: every screen's state, what each press does, what goes to the supervisor, couchmix-input and couchmix-bt. |
| `couchmix_launcher/navigation.py` | `LauncherMenus`: Home shelves (`BrowseShelves.qml`), header tab navigation, catalog search and direct GitHub lookup. |
| `couchmix_launcher/backend.py` | Feeds `LauncherMenus` socket messages, presses and keys, and hands QML whatever changed. |
| `couchmix_launcher/render.py` | Keeps the main window frozen while a game is in front (the gate), and logs the `painted`, `first_frame` and `frames` records used by the soak, the hardware checks and the launcher tests. |
| `couchmix_launcher/app.py`, `sockets.py`, `power.py`, `log.py` | The native Wayland fullscreen window (`couchmix-launcher`), reconnecting JSON-line Unix sockets, physical power-button watcher (`pwr_button` / `rk805 pwrkey`), and non-blocking rotating JSONL log. |
| `couchmix_launcher/osk.py`, `library_ui.py`, `profiles.py`, `qr.py` | The on-screen keyboards (a repository search, a profile's name, a Wi-Fi password), every sentence/badge the library UI says, profile avatars (`GRID_COLUMNS = 4`), and pure-Python ISO/IEC 18004 QR encoding. |
| `couchmix_launcher/netsetup.py` | Settings > Network, joining and forgetting Wi-Fi, and the first-time setup, with automatic/manual Wi-Fi country selection, mixed into the Console. |
| `couchmix_launcher/parental.py` | Parent PIN entry, action-specific authorization, computer review, shared game permissions and Play once. |
| `couchmix_launcher/itch_ui.py`, `qml/ItchDialog.qml` | Profile linking, account replacement, purchase QR, recovery and operation cancellation. |
| `couchmix_launcher/report_ui.py`, `qml/ReportDialog.qml` | Failure prompts, manual reports, delivery status and optional QR follow-up. |
| `couchmix_launcher/devmode.py` | Developer mode: Settings > About's row, its screen, and Turn off's question, mixed into the Console. |
| `couchmix_launcher/timezone.py` | Settings > System > Time zone, its regions and then its cities over Settings (LB and RB a letter at a time), mixed into the Console. |
| `couchmix_launcher/theme.py`, `covers.py` | Soft white and Midnight palettes and deterministic procedural game covers. |
| `assets/brand/` | The Couchmix wordmarks and first-run illustrations, bundled as PNGs for offline use. |
| `qml/` | The screens: Home shelves, Library (`AllGames.qml`), Search, Game info with repository and support QR codes, Settings and its pickers, pairing, Change player order, the controller test, the power menu, dialogs, toasts, the starting screen and the veil a sleeping screen dims under. `Theme.qml` has the colours and type. |
| `fonts/` | Figtree 600 to 800, and its licence (OFL): loaded at start, so nothing depends on the system's fonts. |
| `systemd/couchmix-launcher.service` | The user unit started by `couchmix.target`. |
| `tests/` | Unit tests for `Console`/`LauncherMenus`, the keyboard and the sentences; the launcher headless against the fake supervisor; the end-to-end library flow against the real one. |

Choose **Soft white**, **Midnight**, or **Automatic** in **Settings → Display → Appearance**.
Automatic is the default. It switches to Soft white at 05:00 and Midnight at 19:00
on the console’s local clock. Setup, Home, Library, menus, and the launch screen share
the same palette.

In **Settings → Display → Background**, press **Up** or **Down** to preview a
background across the screen. **Paper waves** starts at 55% strength.
**Cover light** picks up colors from the highlighted game. Choose **Fading dots**
for a subtle texture or **Flat** for the palette’s solid background.
Press **Left** or **Right** to adjust strength in 5% steps from 5% to 100%.
Press **A** to apply or **B** to cancel. Flat hides the slider and preserves
your last saved strength. All profiles share these choices, and Automatic
keeps the same background when it switches palettes.

## itch.io

Search accepts `itch:creator/project` alongside GitHub addresses. Discover
merges the two cached catalogs locally. A page opened from a listing keeps
its provider's identity and generation. A withdrawn or changed listing
requires reopening the project. An installed game remains playable.

The supervisor advertises provider support in the library reply. Older
supervisors continue to use GitHub search. With the pilot enabled, the
player can connect from Settings → Accounts → itch.io or from a game. Scan the
pairing QR on any network and compare the code on itch.io with the TV
before approving access. Purchases have a separate QR for the creator's
page. B cancels the active request.
While a phone prompt is open the display skips idle dimming. Screen-off
still closes the prompt. An authorized download continues with the
display off unless parental controls relock. Suspending the console or
changing profiles cancels the transfer.
The launcher keeps those messages on the initiating connection and out of
the shared tiles. For expected scan counts, account switching, parental
controls and purchase recovery, see [the player guide](../sites/developer.couchmix.gg/src/content/docs/publish/itch-play.md).

## Tests

Run the launcher suites from the repository root. Discovery includes the
controller logic, catalog search and GitHub release details, QML, and socket tests.
The UI tests use Qt's offscreen platform and skip if PySide6 is unavailable.
The in-game volume and dimming test runs a private headless labwc session when
labwc, grim, wlrctl, wlr-randr and the LayerShellQt QML module are installed.

```sh
PYTHONPATH=launcher:console python3 -m unittest discover -s launcher/tests
```

The launcher test image, `console/sim/Dockerfile.launcher`, is the console's
sim image plus `packages.txt`: PySide6 and the Qt Quick modules used on
hardware. To run the full suites with its Python:

```sh
docker build -t couchmix-sim -f console/sim/Dockerfile console
docker build -t couchmix-sim-launcher -f console/sim/Dockerfile.launcher launcher
docker run --rm -v "$PWD":/repo:ro -w /repo -e PYTHONPATH=launcher:console \
  couchmix-sim-launcher python3 -m unittest discover -s launcher/tests
```

`COUCHMIX_SCREENS=<dir>` saves what those tests render.

## Deploying the launcher

The factory image installs PySide6 and the other dependencies in
`launcher/packages.txt`. On a Couchmix A/B console with developer system
access, refresh the launcher from the repository root:

```sh
launcher/deploy.sh --who "<who>" couchmix@couchmix.local
```

The command respects the console claim, copies the launcher into the
user-owned developer override on DATA and restarts its user service.

## A keyboard

For development: arrows, Enter (A), Escape (B), Backspace (X), Page Up and
Down (LB, RB), F1 or Home (Home), F2 (Y), F3 or the Menu key (Start, the
Options button), F4 (Select), and the power key (the power menu, as the Pi 5's `pwr_button`
or ROCK 5C's `rk805 pwrkey` physical power button). On Search, typing and
Ctrl+V go into the field and Home and End move the caret.

## Pane layouts

Reuse these layouts for new screens. Each sets the spacing for its contents on the shared page background. Dialogs use a solid `ModalPanel` over a dimmed `ModalBackdrop`.

| Layout | Use it for | Examples |
| --- | --- | --- |
| `WidePane` | A single workspace that needs the whole width, such as a grid or keyboard. Supply its content bounds in page coordinates. | Library, profile editor, Search |
| `SplitPane` | A leading column for navigation or identity and a wider detail column. Supply a Column in each slot. | Settings, Profile |
| `TaskPane` | A centered stack for one task. Add its title, instructions, and controls in reading order. The panel sizes to its contents. | Pair a controller, Wi-Fi setup, TV setup |

The shared header places the Couchmix wordmark on the left, the page tabs
in the center, and the clock, avatar, and Settings button on the right.
Allow space around cover art for the focus outline and pulse.

## Home and the buttons

A fresh console offers **Search catalog**, **Add owner/repo**, and **Pair a laptop**.
Continue Playing lists recently played games, with a suspended game first. Library
lists installed games. Discover and keyword search show the games reviewed
for the [Couchmix catalog](https://github.com/couchmix/catalog). Local Dev
appears when a laptop pushes a game over SSH.

Enter `owner/repo` in Search for all games in a public repository, or
`owner/repo/slug` for one, including games outside the catalog. Submit a
query with Start or the keyboard's Search button. Open a result to see
the cover, description, player count and time played when available.
Use the D-pad to choose **Play**, **Install** or another action.
**Install** downloads the build for your console.

Choose **Game info → Details** for releases, updates, internet access,
saved games, downloaded data and the **View on GitHub** QR code.
Uninstall preserves the profile's save. Press B to return to the game
overview. On either screen, LB and RB turn pages when a description
or the list of details spans several pages.

On eligible game pages, choose **Support developer** to show a separate
QR code. Check the domain beside the code before opening the link on your
phone. Press B to go back. The console hides support when it can't verify
the game's identity or the clock, or when the catalog is seven days old.
Cached browsing and installed games remain available.

Home and Library show **Update** when an installed GitHub game differs from
the release on its selected channel. This includes an older replacement if
the developer withdraws a release. Choose **Update** in **Game info** to install it.
The console starts checking after one minute, spaces background requests ten
minutes apart, and checks the oldest due game first. A single request checks
all due games in the same repository. Each game becomes due again after
eight hours. **Game info → Details → Check for update** checks sooner.

A on an installed Home or Library tile starts the game. Start (+, Menu,
Options or Start on the controller) opens **Game info**, which offers
Play/Resume, Details, Update, Close game, Allow for everyone and Uninstall.
Home suspends a game and returns to the launcher. A or Home resumes it, and
X on its tile (or **Close game** in **Game info**) asks to close it.

On consoles with reporting enabled, choose **Report a problem** in **Game
info → Details** or **Settings → About** to send recent diagnostics to
Couchmix via Sentry. After a game failure or service reboot, press **Y** to
send or **B** to dismiss. For a failed system update, use **Send report** in
**Settings → Updates**. Reports saved offline can be retried for up to 72 hours.

The confirmation shows a report reference. Scan the optional QR code to add
a description, a photo or contact details. While restrictions are active,
players can send diagnostics for a fault, and the launcher hides manual
reporting and the QR code. See [what a report includes](https://couchmix.gg/privacy/).

Up from the first Home or Library row focuses the current tab. Left and Right
move between Home, Library, Search, Controllers, Profile, and Settings. The current page
has a black or white pill. Controller focus is blue in Soft white and lime in
Midnight. Controllers shows a compact icon and connected controller count (highlighted when
two or more are awake, without expanding a label) and jumps straight into Settings → Controllers;
Profile and Settings expand to show their labels. Controller connect/disconnect
notifications appear along the bottom (hiding the bottom button hints while shown). Press A to open
the focused tab, Down to return to the visible page, or B to return to the
home row. A focused game tile grows, gains an outline, and gently pulses.
The bottom of Home and Library shows the selected action and any available
Close or Game info shortcuts using the connected controller’s button labels.

Confirmation dialogs have two buttons, the action at the left and Cancel at the
right ("Close and start" | "Cancel"): left and right move the focus, A
presses the focused one, B cancels. The focus starts on the action, except
where it can't be taken back (Delete, Clear save data, Forget, Restart,
Shut down, closing a Guest's game), which start on Cancel.

In Settings, choose a section on the left. Press A or Right to move into
its controls. Press B to return to the sections. Left and Right adjust a
slider. The bottom of the screen shows what the controller buttons do on
the focused row.

- **Display → TV mode** shows the current mode. Press A to choose from
  the modes the TV offers, with Automatic first and seven modes per page.
  On qualifying consoles (GPU tier 4+, nominal 8 GB+ RAM, hardware GPU)
  connected to a 4K60 TV in Automatic mode, focusing **TV mode** shows a
  hint suggesting 4K for sharper menus.
- **Storage → Manage games** opens Library.
  Press B to return to Storage.
- **Accounts** shows the current profile’s itch.io connection when available.
- **Restrictions** manages the shared PIN, game approvals and internet access.
- **System** includes the time zone, power actions and idle timers. Open
  **Game development** to manage laptop and Local Dev permissions.
- **Updates** separates the console update channel from the default
  **Pre-releases** setting for games.
- **About** shows the console identity, version and model. Open
  **Technical details** for component versions, the active system slot,
  hardware warnings and sensor readings.

The launcher saves Appearance in `background` and the
background pattern and strength in `wallpaper` and `wallpaper_strength`
in `launcher-state.json` alongside home's place. On upgrade, pinned Dawn,
Midday and Golden hour become Soft white. Dusk and Late night become
Midnight. If no pattern was saved, the launcher uses Paper waves.
Sound's volume plays a
short tick at the new level on each step (couchmix-system). Display also
has Screen off after (5, 15 or 30 minutes, 1 hour, or Never;
5 by default), kept in couchmix-system's `settings.json`. When the screen
turns off, connected Bluetooth gamepads are disconnected so they sleep
(wired and built-in pads stay untouched); unused spare Bluetooth pads also
disconnect after 15 minutes of inactivity. On a handheld docked to an
external display, the built-in gamepad is automatically suppressed while
at least one external controller is connected (leaving external pads as
Player 1+, keeping a sole Bluetooth controller awake until screen-off, and
restoring the built-in pad as soon as you undock or lose the last external
controller). During solo play, docking with an external controller hands
Player 1 over to it, and undocking lets the first press on the built-in
pad take Player 1 back. To give Player 1 back to the external controller
without docking, pause and choose Resume with it. Controllers
has Pair a controller, Change player order (with a pad connected) and the
pads, by player number. A on a connected paired pad offers Test, Disconnect
and Forget; on one that isn't connected it asks to forget it; on one by cable
it opens Test.

On a handheld, pressing a volume button shows a bar labeled **Volume**
in the launcher and above a running game. The bar updates in place while
the button is held. During play it disappears 1.5 seconds after the last
press. The game keeps focus and continues running.
`GameVolume.qml` uses a separate Wayland layer, so the launcher window
stays frozen. This needs an image with `qml6-module-org-kde-layershell`.

On the Odin 2 Portal, open **Settings > Sound > Pair headphones or speaker**
and choose a nearby device. Back stops the search. Press A on a saved device
to connect, disconnect or forget it. Bluetooth playback takes priority even
when docked and starts at 50% volume. Volume and mute are saved separately
for Bluetooth. If the headphones disconnect, audio returns to the display
or local output at its previous level.

**System → Time zone** shows the current city and country. On a console
installed from an image, couchmix-system looks up the zone the first time
it connects to the internet. You can also choose the zone here. A opens the
regions as tzdata names them (Americas, Europe, ...), and A on one its
cities, each with its country, seven at a time, LB and RB a letter at a
time, the zone in use ticked; B goes back a level. A city chosen is set
through couchmix-system and never looked up after, and the top bar's clock
is drawn again as soon as the zone changes.

The test screen draws the pad flat, its buttons, sticks
and triggers live from couchmix-input's `test_pad` stream, named as the
pad's own labels. Every press shows and none acts, Home included
(couchmix-input holds it back from the supervisor), B too: held for 2 s it
leaves, with a ring filling round "Hold B to leave". The
triggers drive the pad's motors, ZL the left and ZR the right, as hard as
they're pulled (couchmix-input does that, through a Switch pad's hidraw
node as the runner does).

## Parental controls

Go to **Settings → Restrictions → Turn on restrictions** to set one PIN for
everyone. Turning on restrictions leaves the games installed and starts with an
empty approved library. Profiles keep separate saves and history. Anyone
can choose any avatar and use that player’s saves.

**Write down your PIN and keep it somewhere safe.** Enter 4–8 digits,
including leading zeros, and press Start to submit. The discreet button
guide stays still as you type. Press Select (View on Xbox, − on Switch,
Share on PlayStation) for the keypad. There, A chooses a digit, X deletes
and B cancels. Six incorrect entries within 30 minutes block PIN attempts
for 30 minutes, even after a restart. Approved games remain playable.

During setup, review **Computers with full access**. Anyone with this access
can change console data and clear the PIN. Revoke access for any computer
you no longer trust. This may disconnect other computers, which can
reconnect with their own keys. Only a computer that already has full access
can clear a forgotten PIN. There’s no reset on the TV.
If laptops already have game development access, setup lists those grants
separately before you choose games.

- **Approve games** lists unapproved installed GitHub releases. Read the
  developer-reported content and interactive features for each game. LB and
  RB turn pages. These notes are optional and also appear in **Game info →
  Content information**. A selects a game. Internet starts off. Press X to
  enable it for a game that requests it. Press Start to review the selection,
  then A to **Allow for everyone**. An update needs a new approval.
- **Approved games and internet access** lets you revoke approval or change
  shared internet access. These choices leave normal game settings intact.
  Previously downloaded data stays available to all players, even offline.
- **Play once** allows one offline session with the active player’s saves.
  Home pauses and resumes the game. Quitting, changing profiles, sleep or
  restarting ends the exception. The console can’t tell who holds the
  controller.
- **Temporarily lift restrictions** opens the full library, Search, Discover,
  Local Dev, developer support links and normal internet settings for
  other games. An open padlock appears in the
  header. Use **Game info → Allow for everyone** to review an installed game.
  **Restore restrictions** ends this access immediately. Changing profiles,
  screen off, sleep, shutdown and restart also end it. Dimming alone keeps
  access. A suspended adult game needs a fresh unlock to resume. You can
  close it and start an approved game instead.

A PIN for a single task keeps restrictions in place. Wi-Fi changes and
stable system updates need no PIN. The console asks before time zone
changes, firmware setup, Beta channel selection, installing a beta system
update, manual rollback or granting a computer full access.

Under **Settings → System → Game development**, both actions require the
PIN when restrictions are active.

- **Game development laptops** lists the name and key fingerprint of each
  laptop approved for playtesting. Select one with A and press A again to
  revoke it. Its playtests and watches stop. Other laptops keep their
  approvals, and projects and saves stay on the console. A computer can
  have both types of access. Revoke its full access separately.
- **Local Dev internet access** lists shared projects by name and
  `dev:<slug>`. Press A to change a project’s internet access, then A to
  confirm or B to cancel. Internet starts off even if the game requests
  it. The choice applies to all players, including after edits and while
  restrictions are lifted. With parental controls off, you can also
  change the same setting in **Game info → Details**. Projects outside
  this list use their normal **Game info → Details** internet setting.

## Developer mode

Developer mode starts on at first boot. Turning it off in Settings
removes the paired keys and keeps it off across restarts.

**Game development only.** On the same network, run
`couchmix pair --development` on the laptop. The TV shows **Approve
this laptop for game development**, the laptop’s name, its key fingerprint
and a six-digit code. Enter the code on the laptop. Read the warning
and choose **Approve** only if the codes match. When parental controls are
enabled, enter the parent PIN even if restrictions are temporarily lifted.
B declines the request. An expired request grants no access.

Anyone using the laptop can run code in the game sandbox, including
projects from other people. Couchmix can’t verify who wrote it. The
laptop can see shared playtest logs and performance data across profiles.
This approval gives no shell access and leaves any existing full access
intact.

Running `couchmix push`, `couchmix run` or `couchmix dev` starts a session.
While restrictions apply, shared projects appear in the Library and
on the **Local Dev** shelf during that session. Builds with the same
slug update the same project. Saves and play history follow the active
player. GitHub releases still need their own approval. Switching
players, sleeping or restarting ends the session. Run a command from an
approved laptop to start again without another PIN.

**Full console access.** When parental controls are enabled, adding a full
access key also requires a fresh PIN, even during temporary access.
On a computer on this network, `couchmix pair`
asks the console over the network; there's no code to start. The TV puts
up "Allow this computer?" over whatever screen is up (not over a game in
front: it comes when the screens do), with the computer's name, where it
asked from, and a 6-digit code, big ("482 913"): "Tell your computer this
code. Choose Allow once it says the codes match." couchmix checks the
code against its own, and only then says to choose Allow. Only Allow,
chosen on the TV, adds the computer's key: the focus starts on Don't
allow, an A in the prompt's first moment isn't taken, and B is Don't
allow. The prompt goes when couchmix-system stops saying it's pending
(answered, or run out), and it wakes a dimmed screen. It comes over the
first-time setup's screens too (the pairing screen, the TV check, Wi-Fi
and its password keyboard, Who's playing), the same way: a computer can
pair as soon as the console is on the network.

Full access grants SSH as the console user. System access (passwordless
sudo and the bench’s extras) turns on only at boot, from an empty
`couchmix-system-dev` file on the card’s boot partition.
`couchmix prepare-card --system` writes one. Turning off developer mode
also removes system access. Nothing on the TV turns it on.

**Pairing from the card.** `couchmix prepare-card` writes the computer's
key and a secret on the card's boot partition; at boot the key goes in
and the secret is kept for couchmix-system, and `couchmix dev` proves it
to the console. Nothing is asked on the TV: a toast says "Chris's
MacBook is paired, from the card.", and About's Developer mode screen
says the same under Last pairing.

Open **Settings → About → Developer mode** to see its status. On a console
with no games installed, you can also use **Get started** on Home.

- **Off:** what it does, Turn on and Cancel, the focus on Cancel (so the
  press that got there doesn't turn it on). Turning on shows the pairing
  screen's spinner.
- **On:** "Ready. On a computer on this network, run:" and
  `couchmix pair`, big; SSH (`couchmix@couchmix.local`), the keys, how
  the last pairing went, and System access ("On, from the card" or
  "Off: couchmix prepare-card --system"). Turn off asks for confirmation,
  with Cancel focused, and says system access goes too.
- **Legacy development console** (an older machine marked for permanent
  development or whose user is already in the sudo group): "On, set up by setup.sh", and no Turn off, as before
  (couchmix-system says system access is on there). Computers pair with
  it all the same.

About shows how a computer finds the console. It shows the Name on the
network (avahi's, such as `couchmix.local`), its Address (the first one,
IPv4 first, or Not connected) and its Console ID, the same 12 hex digits
`couchmix find` shows. couchmix-system does the work (its
`devmode.py`, and the identity in its state). About also shows the
board's `Model` (from `/proc/device-tree/model`, such as Raspberry Pi 5 or
Radxa ROCK 5C) when known. Technical details shows uptime, temperature
and throttling on boards that report them.

## Wi-Fi and the first-time setup

Settings > Network shows Ethernet when it's plugged in, the
Wi-Fi network in use with its signal and Connected (or No internet), and
the networks nearby, strongest first, a lock on the secured ones. A on one
joins it: a saved or open one at once, a secured one after its password
on the password keyboard (every key a US keyboard has, Shift for each
key's other character, the characters dots until Show). The join screen
says how it goes, then Connected or a plain sentence: that password
didn't work, out of range, no internet. couchmix-system does the joining
(its `network.py`): the network in use stays until the new one works, and
if it doesn't the console goes back to it and says so ("Back on X"). A on
the network in use, or Forget on a saved one, asks first on Cancel; the
one in use asks twice. B on the join screen leaves it (so do Home and the
pairing screen), and a toast says how it went; another join waits for it
("Still joining X."). Nothing typed is logged, nor the presses on the
password keyboard: in order they'd spell it, so the launcher only counts
them and couchmix-input logs them unnamed (`quiet`) while it's up.

The first-time setup runs while couchmix-system says so (its marker,
`~/couchmix/first-setup`, created by the factory image): the
pairing screen (A is Next), the TV check ("Does this look right?": Keep, or
the TV mode picker — skipped when the TV is already cleanly in its automatic
1080p60 or 59.94 Hz mode), Wi-Fi (skipped when the console is online
already, by cable, the Imager's settings or the card's `couchmix-wifi.json`
from `couchmix prepare-card --wifi`; a network that's connected but not
online yet says Connected, and the step goes on by itself once it is;
"Set up Wi-Fi later" is always the list's last row in view, and Up from
the first network goes to it),
and Who's playing (the profile form renaming the first profile), followed by
the static hardware performance check when performance tiers aren't cached
yet, each with dynamic "Step N of M" in the top bar for the active steps.
When a qualifying console (GPU tier 4+, nominal 8 GB+ RAM, hardware GPU) is
connected to a 4K@60/59.94 Hz TV in Automatic mode, an unnumbered "Use 4K?"
prompt follows, letting the player try 4K through the 15-second Keep/Go back
trial or choose "Not now". Home does nothing meanwhile. Completing setup
lands on Home and couchmix-system takes the marker away. To run it again, a
hidden command:
`python3 -m couchmix_system --send '{"cmd": "setup", "run": true}'` from
`~/couchmix-system`.

## Profiles

Each player gets an illustrated avatar and can pick from 32 designs in
**Choose avatar** during setup or in **Add profile** or **Edit profile**.
The console assigns an unused avatar at random to new and existing profiles
that need one. Players can edit their name (up to 16 characters) and avatar. The supervisor remembers the active player and up to
eight profiles. Each profile has its own saves, playtime and recent games.
The library, settings and player order are shared. The Profile tab shows four avatars per row with player names underneath. A check marks the active player. Press A on a player to switch to that profile, or choose Edit profile in the left column to rename, change avatar, or delete. The final + opens Add profile while there are fewer than eight players.
Choosing another player switches to their profile;
with a game suspended it asks "Close X and switch to Y?" first, as the save
is its profile's. Add profile is its own screen: the name on a keyboard of
letters, digits and a space (a capital starts each word), and Choose avatar
under the name. Edit profile, in the Profile tab's left column, has Name,
Avatar and Delete profile rows, and Delete profile asks "Delete Sam and
Sam's saves?" on Cancel. The last profile has no Delete, and neither has
one whose game is suspended. Home's place is kept
per profile in `launcher-state.json`.

**Guest** comes after the profiles in the Profile tab and in Who's playing.
Games start fresh for a Guest, and their saves, playtime and place on Home
aren't kept. The library and settings are the same as everyone's, but
connecting itch.io and installing or updating its games need a profile.
Guest stays the active player until someone picks a profile or the console
restarts, which brings back the last profile.

With two or more profiles, Who's playing comes up at boot (a file in the
runtime directory, `couchmix-whos-playing`, says it has this boot, so a
launcher that restarts doesn't ask again) and when the screen wakes from
off, the profile playing focused: one A carries on. B does nothing there
(Home goes home, as the one playing). With one profile it comes only when
the screen wakes with a Guest playing, so the owner doesn't carry on
without their saves.

### Playing together

With one controller connected, **Play** and **Play once** start the game
as the player shown in the top bar. To play as someone else or as Guest,
switch in the Profile tab before starting the game. On a docked handheld,
the built-in gamepad is suppressed whenever at least one external controller
is connected, so a single external controller launches solo as Player 1 and
two or more external controllers open **Who’s playing?** with only those
controllers.

With two or more controllers connected, games that support multiple
profiles open **Who’s playing?** if the console has at least two profiles.
Each controller has a colored cursor and starts on its last profile if
available. If Guest is in the top bar, the controller that pressed **Play**
and any without a last profile start on Guest. Choose a profile with the
D-pad and press **A**. Press **Start** when everyone is ready. Press **B** to
undo your choice or, if you haven’t picked yet, to cancel. Leave spare
controllers unselected. The player in the top bar stays the same.

Each profile can join once. Anyone can choose **Guest**, even if another
player is a Guest too. Guests get no personal save or play history. Games can
see the names of the profiles you choose, including when playing online.
**Play once** always runs offline. On a one-profile console the first
controller plays as whoever is in the top bar and the others join as Guests.

A new controller can join while a spot is available. The game pauses and
a panel appears over its last frame. Choose a profile or Guest, or press
**B** to keep the controller out of the game. To add it later, press
**Home**, open the paused game’s **Game info** and select **Players**. Controllers
that wake while Home is open wait until you select **Players** or **Resume**.
Reconnecting controllers keep their places. Restart the game to change an
existing player’s profile.

In **Game info → Details**, **Clear save data** affects the active profile only.
**Clear shared data** removes the game’s shared records for everyone,
including names the game may keep on leaderboards after a profile is
deleted. Uninstalling the game preserves both kinds of save data.

## The screen going dark, and a slow start

Without input the screen dims to about 30%, and later turns off. A running
game is paused first, as Home does. By default:

| | Dims after | Turns off after |
| --- | --- | --- |
| The launcher | 2 minutes | 5 minutes |
| A game on a handheld's own screen | 5 minutes | 10 minutes |
| A game on a TV | 5 minutes | 1 hour |

**Settings → Display → Screen off after** sets the launcher's time. A longer
time applies to games too, and with **Never** they aren't paused. An
undocked handheld with suspend support sleeps 15 minutes after the last
input, even while charging, and pauses the game by then whatever the display
setting. **Settings → System → Auto sleep** changes that. Dimming comes a
third of the way to the sooner of the two settings, but not before the time
in the table. The exception is a game that sleeps after 5 minutes: it dims
after 2.

A dimmed game keeps playing. Controller buttons, deliberate stick or trigger
movement, keyboard, pointer, touch and volume keys restore full brightness.
Stick drift and game frames don't count. A button, trigger or stick held
still does, for up to 10 minutes in case something is lying on the
controller. On the launcher's own screens only the press counts, not the
holding. `GameDim.qml` uses an input-transparent Wayland layer above the
game, leaving the launcher frozen. The input service and the game's Wayland
proxy each report activity at most once a second.

A game is neither dimmed nor paused while an idle inhibit is held: by a soak,
a console claim, or a playtest for as long as the laptop that started it
stays connected (`couchmix dev`, `couchmix run --wait`). A laptop that went
to sleep or lost its network counts as connected for about 15 minutes. The
launcher's own screens don't dim then either, but still turn off.

Auto shut down never closes a game that its player left running, even once
it's paused this way, or because the controller or the TV went off. It does
close one that its player paused. A docked handheld doesn't sleep by itself,
as no controller could wake it. A TV in standby can drop its connection, which
looks like leaving the dock, so the handheld counts as docked until its
external power goes too.

After the supervisor confirms the pause, the launcher fades to black.
couchmix-system turns the output off through wlroots' output power management
(`wlopm`), so the TV can sleep. The launcher freezes on the veil's last frame
until it wakes (`slept` records what it cost). A game stays paused on wake.
Press A on its tile or Home to resume.

On the launcher, a pad press, the power button, a key or a pad connecting
wakes the display. The waking press and its repeats do nothing else.
couchmix-input holds back a waking Home. A BlueZ prompt or a pad starting
to pair on the pairing screen wakes it too. If the output doesn't come back on (`wlopm`
failing), the launcher asks again after 2, 5, 10 and then every 30
seconds, and on any press. The logs have `screen_dim`, `screen_off`,
`screen_wake` and `slept` (the launcher's) and `output_power`
(couchmix-system's).

On the starting screen, B cancels: the supervisor stops the launch as
Close game does (it doesn't count toward the failure block), and the
screens come back as they were.

## Pads

A is the button that confirms and B the one that goes back, by their
labels: on a Nintendo pad (an 8BitDo in Switch mode is one) A is the right
button, on Xbox and PlayStation pads the bottom one (couchmix-input maps
them). The on-screen instructions use the labels of the pad pressed last,
including × and ○ for PlayStation.

If a player's controller disconnects during play, Couchmix pauses the game
and shows a pairing panel over its last frame. Wake the controller to
reclaim its player number, plug one in by USB, or put a new controller in
pairing mode. The panel lists controllers as they connect. Press **A** on
a working controller to resume. Another player can do this too. Games
with a player picker still ask new players to join before play continues.
Press **B** or **Home** to return to Home and leave the game paused.

In the library, Settings > Controllers > Pair a controller opens the
pairing screen. It also opens by itself after 3 s without a controller.
It pairs every pad put in pairing mode and stays up until B or Done.

A controller that stops sending input during play also brings up the
pause panel. Bluetooth discovery waits until the controller disconnects
or has been silent for about 5 s, so a brief stall can recover without
scanning. In the library a silent controller counts as connected until
the kernel drops it. couchmix-bt sets a 5 s link supervision timeout.

The console's physical power
button (`pwr_button` on Pi 5, `rk805 pwrkey` on ROCK 5C) opens the power menu
(Restart, Shut down, Cancel), including while a game is in front. Restart and Shut down's
confirm, there and in Settings, opens on Cancel: A presses the focused
button.

Change player order (Settings > Controllers): A on each pad in the order
wanted makes it the next player, and its LEDs follow at once. Once at least
one controller has confirmed, Start (+/Menu/Options) finishes early and puts
unconfirmed wireless controllers to sleep; Done focuses once every pad has
pressed so A also finishes. B leaves at any time without disconnecting pads,
and the pads that didn't press keep their order after those that did.
couchmix-input keeps the order as the library's numbering, which reaches
games through the supervisor's sticky slots; launching from a non-slot-0 pad
without the player picker promotes that pad to Player 1, and resuming a
paused game while Player 1 is absent promotes the resuming pad (including a
Guest spare on a one-profile console) into Player 1.
