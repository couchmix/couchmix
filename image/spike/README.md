# A/B hardware acceptance

Use the [full candidate procedure](#full-gated-candidate) to qualify an OTA release, including persistent data, health checks and repair. For bootloader bring-up alone, build a disposable spike card from a released Couchmix image. Both slots contain a bootable copy of that release so a trial and fallback can be tested in either direction. The shared FAT holds the provisioning marker and boot selector. These are lab images. The published v0.1.0 images have a single root. Flashing an A/B factory image replaces that installation and its data.

The v0.1.0 ext4 filesystems occupy 2,681,020,416 bytes on Pi 5 and 2,900,217,856 bytes on ROCK 5C, including filesystem metadata. The [spike builder](build.py) uses 4 GiB root slots for both and selects 5 GiB slots when usage exceeds 2.8 GiB. The gated factory build fixes each root slot at 4 GiB. The first A/B candidate with the updater and zstd installed measured 2,681,110,528 bytes on Pi 5 and 2,900,496,384 bytes on ROCK 5C, leaving 1.50 GiB and 1.30 GiB of filesystem capacity respectively. Use a card of at least 16 GB. [Candidate build logs](https://github.com/couchmix/couchmix/actions/runs/48199140712)

## Bootloader spike

Use Linux with Python 3, xz-utils, coreutils, fdisk, e2fsprogs, dosfstools, mtools, u-boot-tools and device-tree-compiler. Work on regular files with sufficient space for the expanded source, two slots and the output. The builder runs as an ordinary user.

From the repo root, select `board=pi5` or `board=rock5c`. These commands use the published v0.1.0 release as input. Set `work` to a directory with enough disk space.

```sh
board=pi5
work=$(mktemp -d)
name="couchmix-launcher-$board-20261208-v0.1.0.img.xz"
gh release download v0.1.0 -R couchmix/couchmix -D "$work" \
  -p "$name" -p "$name.sha256"
(cd "$work" && sha256sum -c "$name.sha256")
xz -dk "$work/$name"
python3 image/spike/build.py "$board" "$work/${name%.xz}" "$work/spike-$board.img"
python3 image/check/check_spike.py "$board" "$work/${name%.xz}" "$work/spike-$board.img"
```

The independent verifier opens the finished image read-only. Keep its output with the physical test results. Use the dev kit from **this checkout** to flash the resulting file to disposable media. Inspect the target in the interactive device picker. `--system` provisions the lab computer's key and sudo access for the slot that first consumes the provisioning files.

```sh
dev/couchmix-dev flash --board "$board" --image "$work/spike-$board.img" --system
```

Use wired Ethernet for testing. The two slots have independent SSH host keys and developer permissions. In step 2 below, on A, after logging in with the provisioned key, re-arm the same lab public key and system access for B immediately before its first trial:

```sh
sudo cp /boot/couchmix-card/couchmix-dev.pub{.used,}
sudo cp /boot/couchmix-card/couchmix-system-dev{.used,}
sudo /usr/local/libexec/couchmix-spike-slot trial
```

These commands use Bash brace expansion. B consumes the files on boot. Verify each slot’s SSH host fingerprint through the physical console or the existing pairing flow and keep separate SSH host aliases for A and B. Use the full candidate below to test shared SSH keys and other persistent state.

## Bootloader fault tests

One SD card can qualify both boards in sequence. If it holds an installation you want to keep, power down and save a full-card backup on the computer first. Flash the first board’s image, finish its tests including repair, and save its serial logs and checksums on the computer. Power down before moving the card, then flash the second board’s image and repeat. Each board needs a serial console or equivalent source of boot logs and a way to cut power. If using the shared Pi, take the [hardware claim](../../console/README.md#sharing-the-pi) first. Capture the tested image's SHA-256, storage medium, firmware build/revision, board model and power source with the results. On the Pi, record `vcgencmd bootloader_version` and `vcgencmd bootloader_config`. On the ROCK, save the U-Boot banner and first-stage slot selection from the serial console.

The Pi’s EEPROM reads `autoboot.txt` from the shared FAT and exposes the resulting selection in the device tree. Check the EEPROM’s `BOOT_WATCHDOG_TIMEOUT` when interpreting a hang before kernel handoff. [Raspberry Pi A/B boot configuration](https://www.raspberrypi.com/documentation/computers/config_txt.html#autoboot-txt) · [EEPROM watchdog settings](https://www.raspberrypi.com/documentation/computers/raspberry-pi.html#BOOT_WATCHDOG_TIMEOUT)

1. Boot A. Record `sudo /usr/local/libexec/couchmix-spike-slot status`, `lsblk -o NAME,PARTLABEL,PARTUUID,SIZE,MOUNTPOINTS`, `findmnt -M /data` and `cat /proc/sys/kernel/random/boot_id`. Verify the card marker is on COUCHMIX. Create a file under the mounted DATA partition and save its checksum.
2. Run `sudo /usr/local/libexec/couchmix-spike-slot trial`. After reboot, confirm that the running root is ROOT_B, the default is A and the DATA checksum matches. On the Pi, also check that /boot/firmware is BOOT_B.
3. Reboot normally **without confirming**. Verify A returns. Repeat the trial, pull power during the candidate boot, restore it, and verify A and the checksum again.
4. Boot a fresh trial and run `sudo /usr/local/libexec/couchmix-spike-slot confirm`. Power-cycle and verify B remains the default. Repeat steps 2–4 with the roles of A and B reversed.
5. On the spare card, make only the inactive slot unbootable. Exercise one case before kernel handoff (e.g. temporarily rename the candidate kernel on the offline filesystem) and one after handoff (e.g. configure an invalid candidate init with a bounded panic timeout). Make a trial and measure the time until the previous good slot returns **without operator intervention**. A fallback that requires someone to cycle power fails this case. Restore the inactive slot between cases. Pi firmware's pre-kernel boot watchdog and the kernel/userspace watchdog cover different parts of startup.
6. Cut power **during** publication of the new default. Use a serial trace and a controllable switch, repeat at different offsets around the write, then restore power. The board must boot a known-good slot, accept another trial, retain the DATA checksum, and keep its shared FAT readable. A normal reboot after the write only tests a completed commit. Keep transcripts, including any hang or unreadable FAT.

Capture a separate result for each board, boot direction, failure point and storage medium. The [ROCK selector evidence](rock5c/README.md) includes the pinned U-Boot build, DT watchdog setting and a replayable QEMU test.

## Full gated candidate

A production-layout candidate has a populated A slot, an empty B slot, shared state on DATA and the root updater. Build two local tagged versions with the **same temporary public trust file**. Independent CI dispatches generate independent keys. These commands require Bash, Git, Python 3, OpenSSH, zstd, several tens of GiB of free space, and an ARM64-capable Docker engine with privileged loop devices. The image builder installs its own filesystem tools in its build container. For ROCK hardware bring a serial console. Use expendable media for both boards and keep the normal installation offline.

From a clean checkout that contains the updater, run the following on the build computer. Set `work` to a new directory on a volume with space for four image builds. The two tags and sample commits exist only in the disposable clone. Keep both private keys on this computer. Use at least 32 GB for the target card when testing staged downloads and persistent games.

```bash
work=$(mktemp -d "$PWD/../couchmix-ota-lab.XXXXXXXX")
work=$(cd "$work" && pwd)
git clone --local --no-tags . "$work/src"
export XDG_CONFIG_HOME="$work/config"
for name in active recovery; do
    ssh-keygen -q -t ed25519 -N '' -f "$work/$name"
done
awk '{print "release@couchmix " $0}' "$work/active.pub" "$work/recovery.pub" > "$work/update-signers"
cd "$work/src"
tags=(v0.2.0-beta.1 v0.2.0-rc.1)
for tag in "${tags[@]}"; do
    git -c user.name='Couchmix lab' -c user.email=lab@couchmix.invalid \
        commit --allow-empty -m "Lab build $tag"
    git tag "$tag"
    revision=$(git rev-parse HEAD)
    for board in pi5 rock5c; do
        out="$work/builds/$tag/$board"
        COUCHMIX_AB_UPDATES=1 COUCHMIX_AB_SIGNERS="$work/update-signers" \
            image/build.sh --board "$board" --out "$out" --cache "$work/cache"
        slots=("$out"/*.slots)
        python3 image/ota.py pack "$board" "$tag" "$revision" "${slots[0]}" "$work/assets"
        python3 image/ota.py sign "$work/assets/couchmix-ota-$board-$tag-manifest.json" \
            "$work/active" --signers "$work/update-signers"
    done
done
```

The hardware test kit runs from this clone. On a Pi use USB boot mode for eMMC or an external SD reader. On a ROCK use an SD reader or the board's Maskrom USB path for eMMC. The host needs the dependencies for the selected [flash transport](../../dev/README.md). Local repair requires Python with zstd support or the `zstd` executable, OpenSSH, and space for the expanded slot images. Re-running the build with the same trust file allows testing later fixes.

### Signed installation and health

1. Take the [shared Pi claim](../../console/README.md#sharing-the-pi) where applicable. Select one board, e.g. `board=pi5`. Flash the older factory image to the identified spare device. The interactive command reports the target before writing.

   ```bash
   factory=("$work/builds/${tags[0]}/$board"/*.img.xz)
   dev/couchmix-dev flash --board "$board" --image "${factory[0]}" --system
   ```

2. Boot slot A and pair from the build computer. Configure Wi-Fi, pair a controller, create a profile and save a game. Record the SSH host key, console ID, installed version and a SHA-256 of the save. Update eligibility requires the shipped `/opt/couchmix` runtime, so keep developer code deployment off. Set the console **Update channel** to **Beta** in Settings for these lab prereleases.
3. Copy only the three signed candidate files to a temporary working directory on the console. Connect one board at a time and verify the SSH host fingerprint against its physical console on first use. Stage them as the `couchmix` user. For a Settings-driven test, restart the supervisor while idle to load the locally staged release, then open **Settings → Updates → Update & Reboot**. For a recovery-bench test, the same staging command accepts `--install` to trigger installation directly while the console is idle.

   ```bash
   host=couchmix@couchmix.local
   ssh_opts=(-i "$XDG_CONFIG_HOME/couchmix-dev/id_ed25519" -o "UserKnownHostsFile=$work/known-hosts-$board")
   base="couchmix-ota-$board-${tags[1]}"
   ssh "${ssh_opts[@]}" "$host" 'mkdir -p "$HOME/ota-lab"'
   scp "${ssh_opts[@]}" "$work/assets/$base.tar.zst" "$work/assets/$base-manifest.json"{,.sig} "$host:ota-lab/"
   ssh "${ssh_opts[@]}" "$host" "cd ota-lab && python3 /opt/couchmix/console/updater/stage.py \
       $base-manifest.json $base-manifest.json.sig $base.tar.zst"
   ssh "${ssh_opts[@]}" "$host" 'systemctl --user restart couchmix-supervisor.service'
   ```

4. On reboot, record `sudo /usr/local/libexec/couchmix-updater-root status`, `findmnt --mountpoint /`, `findmnt --mountpoint /data`, and `journalctl -b -u couchmix-update-confirm.service`. B should confirm automatically after the frame, services, sockets, hardware and 15-second soak succeed. Verify the saved data and pairings, then use **Roll back** in Settings, without network access, and verify A and its data. Repeat on the other board.
5. Reinstall the signed candidate on fresh or restored test media for each fault. Cut power during the inactive-slot write, during the trial boot, and during default-slot confirmation. Forward the confirm unit journal to serial or capture it over SSH. Use its `Committing slot … to boot selector` line as the timing reference and repeat the cut at different offsets; a reset after the commit has returned does not exercise the FAT write. A failure before activation must retain the prior slot. A failed trial must boot its previous good slot automatically. An interrupted confirm must leave a bootable, identifiable default, shared data intact, and a working subsequent update.
6. Exercise health and deadline fallback separately. From the disposable clone after the second tag, make one new local rc tag whose diff causes `console/updater/healthcheck.py` to return an error on `soak` only. Build, pack and sign it with the same commands and keys. On an otherwise healthy console, install it and verify the old slot returns, Settings records the attempted release, and `sudo cat /data/updater/failed-boot.journal` shows the failed boot. For a separate signed candidate, restore the good healthcheck and have the candidate image mask `couchmix-update-confirm.service` during its build. Record whether the early deadline reboots into the previous release within about 180 seconds of trial boot. Run the [pre-kernel and post-handoff fault tests](#bootloader-fault-tests) as well. Record any hang that needs an operator reset as a failure.

### Verify the hardware watchdog

On the ROCK, the image enables the DT node `/watchdog@feaf0000`. Check `sudo wdctl /dev/watchdog0` and the kernel probe log on the running release. Record the device identity and configured watchdog timeout. Both boards boot with `panic=10`, `oops=panic` and `systemd.crash_action=reboot`.

On the expendable card with a serial console, test a WDT0 expiry independently of kernel panic handling. Override systemd's `RuntimeWatchdogSec=0` temporarily in `/run/systemd/system.conf.d/99-couchmix-wdt-test.conf` under `[Manager]` and run `sudo systemctl daemon-reexec`. Once WDT0 is available, let a test process hold the watchdog open without petting it:

```sh
sudo python3 -c 'import os, time; fd=os.open("/dev/watchdog0", os.O_WRONLY); os.write(fd, b"."); time.sleep(600)'
```

Observe an automatic board reset within the measured timeout and record the serial trace and reset cause where firmware exposes it. If the device is missing, still busy, or does not reset, record the failure and remove the temporary override before further tests. A power cycle clears `/run`. ROCK vendor U-Boot has no demonstrated WDT0 arming before Linux; a trial that hard-hangs in early kernel startup before systemd opens the watchdog is a separate acceptance case. Retain the release gate if it remains hung until manual power cycling. A missing kernel that promptly returns to the selector exercises a different path.

### Repair and release decision

Power the lab board off and attach its test medium to a computer. On the identified spare medium, disable PID 1 in **both** root slots, for example by renaming `usr/lib/systemd/systemd` inside each mounted offline ext4 root. Keep the COUCHMIX selector and DATA intact. With DATA unmounted, checksum the entire DATA partition. On Linux, use its PARTUUID after finding the correct disk with `lsblk -o NAME,SIZE,MODEL,PARTLABEL,PARTUUID,MOUNTPOINTS`.

```bash
bundle="$work/assets/couchmix-ota-$board-${tags[1]}.tar.zst"
dev/couchmix-dev flash --repair --board "$board" --image "$bundle" \
    --repair-signers "$work/update-signers"
```

Local repair reads the adjacent manifest and signature, verifies the candidate against the supplied lab keys, restores both system slots and resets the selector. Verify the same DATA checksum **before booting**. Boot again and verify the baseline console ID, SSH key, Wi-Fi, controller, profile and save. For a published official build, `dev/couchmix-dev flash --repair --board "$board" --version X.Y.Z` uses the kit's installed trust and signed GitHub assets. The default version for that path is the latest stable release.

Record the board, boot firmware, medium and transport, host OS, both tagged revisions, manifest hashes, tested boot direction, times, DATA checksums and serial transcripts. Qualify each supported host transport and each board. Keep the repository release gate `COUCHMIX_AB_UPDATES` off until the owner accepts both physical reports, installs the real public keys and configures the protected release environment.
