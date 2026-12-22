# Couchmix console images

| Board | Hardware | Installation and boot |
| --- | --- | --- |
| `pi5` (default) | Raspberry Pi 5, Pi 500 and CM5 | Flash the factory image to removable media. The EEPROM uses a shared selector and separate FAT firmware slots. |
| `rock5c` | Radxa ROCK 5C with Mali-G610 | Flash SD or eMMC. The image includes the board's U-Boot and AIC8800 USB radio drivers. |
| `opi5b` | Orange Pi 5B | Flash SD or eMMC. The image includes the board's U-Boot and AP6275P radio firmware. |
| `opi6` | Orange Pi 6 (CIX Sky1 / P1) | Flash microSD or NVMe. Uses the board's SPI UEFI firmware in ACPI mode with the mirrored 7.0.14 Panthor kernel and GRUB A/B slots. |
| `odin2portal` | AYN Odin 2 Portal (7-inch OLED, Base / Pro / Max) | Flash internal storage over USB-C Fastboot. The first install replaces the bootloader and resets Android data, including in dual-boot mode. |
| `odin3` | AYN Odin 3 (6-inch AMOLED, Base / Pro / Max / Ultra) | Flash internal storage over USB-C Fastboot. The first install replaces the bootloader and resets Android data, including in dual-boot mode. |
| `x86_64` | 64-bit UEFI PCs, including the wo-we H7 and MINISFORUM UM780L Slim | Boot the live USB to try, install or repair Couchmix. Debian supplies signed shim, GRUB and kernel. |

## Build and verify

Use a Linux container engine that can run the target architecture with privileged loop devices. The builder supplies the filesystem and Debian tools. Keep space for the base cache, two 4 GiB slot images, the factory image and build scratch space.

```sh
image/build.sh --board pi5 --out image/out --cache image/cache
image/check-rootfs.sh image/out/<name>.img.xz
image/test-firstboot.sh image/out/<name>.img.xz
./scripts/test.py image
```

The image and SHA-256 sidecar are ready to flash. Keep the matching `.records/` and `.slots/` directories for verification and OTA packaging. The static check mounts the image read-only. The first-boot check starts real systemd services in a container, switches slots against a shared DATA volume, checks system access and exercises the developer override. The PC installer also has a QEMU/OVMF Secure Boot test in `image/test-install.sh`. It places its disposable disks in the user cache by default. Set `TMPDIR` to use another filesystem with room for the live image and virtual NVMe.

### Orange Pi 6

The standard `image/build.sh --board opi6` image uses the locked, mirrored `linux-image-7.0.14-couchmix-opi6` kernel (Mali-G720 hardware acceleration via Panthor + Mesa) and boots via the board's SPI UEFI firmware in ACPI mode. See [the Orange Pi 6 board notes](spike/opi6/README.md) for SPI BIOS requirements and hardware bring-up details.

### AYN Odin 2 Portal & Odin 3

Build the system image and first-install bootstrappers from the same checkout. Run these commands on Linux from the repository root. The flash-tools build needs an empty working directory.

```sh
image/build.sh --board odin2portal   # or --board odin3
project_dir=$(pwd)
(cd "$(mktemp -d)" && "$project_dir/dev/flash-tools/build.sh" common "$project_dir/image/out")
```

The system image (`.img.xz`), its checksum, `odin2portal-bootstrap.img`, and `odin3-bootstrap.img` are in `image/out/`. Follow the [Odin 2 Portal setup guide](https://couchmix.gg/devices/ayn-odin-2-portal/) or [Odin 3 setup guide](https://couchmix.gg/devices/ayn-odin-3/) to choose a storage layout and flash over USB-C.

### Build stages

1. `base.sh` bootstraps Debian trixie with `mmdebstrap`. Boards of the same architecture share a cached root filesystem. The base requires Debian trixie-backports Mesa 26.1.x and trixie labwc 0.8.3. Use `--refresh-base` to update the cache, or `--snapshot YYYYMMDDTHHMMSSZ` to select Debian archive versions for a rebuild. A snapshot must contain the selected graphics baseline.
2. `mmdebstrap.sh` stages the application and builds the native helpers. `assemble.sh` configures the Couchmix user, system services, session, first boot and the updater. The source comes from Git-tracked files in the checkout. Staged and unstaged changes to tracked files produce a dirty build.
3. Each board's `image/boards/<board>/bsp.sh` installs its kernel and hardware support. ARM boards pin vendor inputs by version and SHA-256 in `bsp.lock`. On a cache miss, the builder tries the project's mirror, then the upstream URL. `--require-mirror` downloads and verifies every input from the mirror even on a warm cache. The BSP record identifies where each file came from. GitHub replaces `~` with `.` in mirror asset names. The lock retains the original Debian filenames and package versions. The builder checks userspace and BSP candidates against the signed Debian and vendor indexes after installing the local BSP packages. The PC uses Debian's kernel and firmware.
4. `pack.sh` produces role-specific OS slots and a flashable disk image. The ARM factory images boot A and reserve the inactive partitions for a verified update. The PC live image carries a pristine install payload. `.records/` captures the base checksum, complete installed package versions, APT sources, package policy and partition map. ARM builds also record each BSP input and its source. Package copyright files ship under `/usr/share/doc`.

## Flash and develop

```sh
couchmix flash --board pi5 --image ./couchmix-launcher-pi5.img.xz --system
couchmix flash --board rock5c --image ./couchmix-launcher-rock5c.img.xz
```

The two Rockchip boards share the MaskROM USB ID `2207:350b`. Select the board explicitly when [flashing over USB](../dev/README.md#flash-a-console-over-usb). On the ROCK 5C, attach an external IPEX antenna for Wi-Fi and Bluetooth and use a fixed 5 V supply rated for the board.

Pi 5 selects the root partition by label. Disconnect other disks with a `ROOT_A` or `ROOT_B` partition before booting. RK3588, ARM64 UEFI boards and installed PCs select the root by partition UUID, so disconnect any byte-for-byte clones.

### Quiet boot

During normal startup the screen stays black until the launcher draws Home or first-time setup. Firmware and early bootloader messages can still appear. The [shared kernel arguments](families/lib.sh) keep `tty1` free for the silent Couchmix login and labwc. Linux sends console output to `tty3` on Pi and UEFI images, with an additional serial console on PCs. Rockchip boards keep `/dev/console` on serial. Filesystem checks and the existing reboot and rollback policies still run.

If a non-trial boot fails to finish cleanly, Couchmix reveals diagnostics automatically: on boards with an early framebuffer console (Pi 5, UEFI and PC), if the root device does not appear within 10 s in the initramfs, a status line is written to `tty1` (and cleared if root later appears); if systemd enters emergency mode, `getty@tty1` exhausts its retries, or `couchmix-launcher`/`couchmix-supervisor` crash-loop within 5 minutes of boot, `couchmix-boot-reveal.service` writes a diagnostic summary (board, version, slot, IP, failed units, `labwc.log` tail and recent errors) to `tty3` and switches the display there. Unconfirmed OTA trial boots skip the reveal and roll back instead. After recovering over SSH, switch back with `sudo busybox chvt 1` or reboot.

For diagnostics on a running console, use `journalctl -b` and `journalctl -k -b` with system access. For early bring-up on a spare image, change `console=tty3` to `console=tty1` and remove the quiet flags in `quiet_boot_args` before building. The boot configuration, login settings and transparent cursor ship in the OS update. On existing Rockchip cards, the shared FAT selector keeps its original boot messages until the card is reflashed.

### Developer access

First boot generates host keys and enables key-only SSH. Pair a computer on the TV or use `couchmix prepare-card` to provision it through the shared FAT volume. System access is required to develop the OS. After pairing, use `console/setup/deploy.sh`, `launcher/deploy.sh` or `system/deploy.sh` with the destination user and host. A deploy copies code into `/data/dev-override` and overlays it at `/opt/couchmix`. To return to the shipped application, run `sudo /usr/local/libexec/couchmix-dev-override disable` on the console.

## Hardware checks

[Claim the shared Pi](../console/README.md#sharing-the-pi) before testing it. Record the image checksum, firmware version, display mode and output of `couchmix-hw-check --json`. Run a [native game](../console/README.md#native-diagnostics), check display and sound, and pair a Bluetooth controller while Wi-Fi is busy. On the Pi, check [display scanout](../system/pi/check_display.py) and compare frame times with the same game and settings.

Keep a known save on DATA and verify it survives a failed trial boot, a successful update, rollback and repair. Follow the [A/B hardware procedure](spike/README.md#full-gated-candidate) on Pi 5 and ROCK 5C. On a PC, test [repair from the live USB](https://couchmix.gg/devices/x86-64/#repair).

## CI and releases

The default image matrix discovers release-enabled `board.conf` files and selects native ARM64 or AMD64 runners. Pull requests cache the Debian base by architecture and permitted BSP inputs by lock. Weekly builds, tagged releases and manual publication require verified downloads from the public BSP mirrors. Tagged releases call the image workflow and publish a matching `.records.zip` with package versions and source pointers for each image. Weekly snapshots retain the latest three prereleases.

Pull requests and manual `ab_candidate` builds sign OTA manifests with an ephemeral key. Before enabling [signed OTA releases](../.github/workflows/release.yml), complete the [hardware checks](#hardware-checks), replace the [signing placeholders](update-keys/update-signers) with distinct release and recovery public keys, and protect version tags. Set `COUCHMIX_UPDATE_SIGNING_KEY` in the protected `release` environment, keep the recovery key offline, then set the repository variable `COUCHMIX_AB_UPDATES` to `1`.

Orange Pi 5B ships unmodified Rockchip AP6275P Wi-Fi/Bluetooth firmware under `LICENSE.rockchip`. [Orange Pi 5B firmware provenance](boards/opi5b/provenance)
