# Orange Pi 6 bring-up

`opi6` targets the **standard Orange Pi 6** with the CIX P1 (CD8180) ARM64 SoC and Immortalis-G720 MC10 GPU. It is experimental and has no public image or OTA channel. Use the standard board's firmware. This target doesn’t support the Orange Pi 6 Plus. [Board specifications](http://www.orangepi.org/html/hardWare/computerAndMicrocontrollers/details/Orange-Pi-6.html) · [Orange Pi build target](https://github.com/orangepi-xunlong/orangepi-build/blob/next/external/config/boards/orangepi6.conf)

## Current status on BIOS 0.8

Use the [standalone development image](#build-a-standalone-development-image) for local testing. The stock kernel in the intermediate build restarted during boot. The working configuration uses Linux `7.0.14-couchmix-opi6` with hardware Mali-G720 MC10 acceleration (`panthor`, GLES 3.1 / Vulkan 1.4) and automatic software fallback when no Panthor render node is present. Leave updates off.

On one physical board with a 128 GB microSD card, the staged kernel and boot hooks brought up the TV at 1920×1080, 60 Hz. An 8BitDo Ultimate 2C Bluetooth (80NC) paired offline through the Intel AX210. With both radios enabled, the controller worked through Wi-Fi setup, joining the network, creating a player and reaching Home. Developer pairing from the TV also worked. The SDL3 moving-bar demo drew 708 frames in 12 seconds and returned to the launcher. This test measures a simple software-rendered scene. Games that require hardware graphics remain unverified.

The initial HDMI test clicked. At 48 kHz the hardware pointer moved in 1024-frame steps while PipeWire often had only 512–768 frames queued. Direct ALSA playback completed normally. The [Sky1 HDMI rule](../../boards/opi6/60-couchmix-opi6-hdmi.conf) uses 256-frame periods and 512 frames of headroom. Repeating the silent tests at the default, 256-frame and 128-frame stream settings showed no underruns. The listener confirmed both stereo voices clearly and the [transparent cursor](../../install-blank-cursor.py) removed the arrow. The rule targets the CIX HDMI sinks, leaving USB and Bluetooth audio alone. See [WirePlumber's ALSA buffering settings](https://pipewire.pages.freedesktop.org/wireplumber/daemon/configuration/alsa.html).

The board also passed a power-off and cold start with the working boot configuration saved on the card. Wi-Fi and the player profile came back. The 80NC reconnected after a controller-only power cycle with a single press of Home. The launcher now explains how to wake a saved controller. Automatic reconnection when the controller stays on across a cold start still needs a separate test. See the [physical board test results](hardware-test.md) for input, game, radio, storage and thermal measurements.

These hardware tests used an existing card with boot and user configuration applied in stages. The development image includes those settings. Repeat the [full first boot](#first-boot-on-a-tv) on fresh media before claiming out-of-box support.

## Earlier board tests

The first standard 6 with an AX210 reached the Linux console over HDMI using the microSD development image and CIX kernel `7.0.0-g972eaec2228c-1`. The Orange Pi logo returned, followed by the same early messages. DATA was still 128 MiB on the 128 GB card. First-boot expansion had not completed on that attempt.

A one-boot test with a locally patched CIX 7.0.14 kernel showed more text, lost HDMI and restarted about 30 seconds later. GRUB had cleared the test request. The systemd reporter left no file and DATA was still 128 MiB. GRUB clears the request before starting the test kernel, so the repeated `reg-fixed-voltage` messages after reset are from the original boot path. These observations do not establish what caused the reset.

The next test blocked the CIX display and Panthor modules and attempted to log from the initramfs. Its three checkpoints cover initial USB storage discovery, a read-only ROOT_A check without journal replay, and another 45 seconds of uptime. GRUB consumed this request too. The screen went dark, the board restarted and all three reserved log files were still empty. This test stops before systemd by design. It does not exercise the launcher or DATA expansion.

The firmware and storage trace on BIOS `OPI6BiosV0.8` (2026-04-27) saved two of three Linux logs. Firmware reported 1920×1080. Linux 7.0.14 found the USB microSD reader (`05e3:0761`), wrote to the EFI partition at 3.26 seconds and read ROOT_A on `/dev/sda2` at 4.56 seconds without replaying the journal. The SCMI messages on the TV appeared around 0.25 seconds, before both successful writes. The last checkpoint around 50 seconds is missing. Losing the picture and green LED does not establish a shutdown. The [Orange Pi 6 Linux manual, section 3.5](https://drive.google.com/file/d/1V0WYn3n5XFR7bhLpId4hC7BAi5dgL6hq/view) describes software control of green and hardware control of the blue power indicator.

This trace enabled the early EFI console, kept unused power domains on and skipped both the Sky1 PCIe controller and its PHY. It cannot tell us which change allowed storage to work. In this BIOS the ACPI tables link PCIe controller 4 to the `pcie_wifibt_power` supply. Even the USB Bluetooth function of the M.2 card may be absent when PCIe is skipped.

With staged display drivers, the board reached **Connect a controller** on the TV with no network. The Orange Pi logo appeared twice. The last boot's system journal confirmed the test kernel `7.0.14-couchmix-opi6`. All 13 samples survived. DP-4 connected at eight seconds and remained connected through 60 seconds. Panthor identified the Immortalis-G720 and exposed a render node, ALSA registered HDA and cixsky1, and DATA grew to 111.1 GiB. This confirms the display path and first-boot expansion. Verify repeatable cold boots, actual hardware rendering, HDMI audio and updates separately.

With PCIe skipped, the card's shared power supply reported disabled with zero users in every sample. The only USB peripheral detected was the SD reader. The Bluetooth manager was waiting for BlueZ even though the original pairing screen showed a search spinner.

Starting only the wireless PCIe host after sample five reproduced a panic at 12.87 seconds. The ACPI description of the shared PHY `CIXH2023:02` exposed three ports with one lane each. The driver rejected a total width of three, then `sky1_pcie_remove` accessed root port interrupt registers after PHY startup failed. The [experimental patch](kernel/split-phy.patch) selects the existing split PHY setup for this specific topology, keeps the advertised link widths and tracks successful initialization stages for cleanup. On the next combined radio test, the PCIe link came up at 13.08 seconds. Linux identified the AX210 (`8086:2725`), loaded `ty-a0-gf-a0-89.ucode` and created `wlp1s0`. USB Bluetooth loaded firmware and DDC data by 15.01 seconds. Neither radio was blocked. NetworkManager and BlueZ were active at 125 seconds.

**Bluetooth pairing and input passed offline** when the regulator was enabled without PCIe link training. The AX210 USB function `8087:0032` loaded the Intel firmware and DDC settings, and the 8BitDo Ultimate 2C Bluetooth (80NC) paired as a Switch Pro Controller. Couchmix assigned Player 1, received button and stick events, and advanced to Wi-Fi on A. The TV stayed on the controller screen. The kernel logged Panthor command stream timeouts at 108.64 seconds and a failed GPU reset at 112.94 seconds. The launcher continued processing input, including several presses of the Pi power button. The diagnostic double-press shutdown did not work on this board. Its firmware describes both an ACPI button and a separate GPIO power key (`PKEY`).

The GPU fault predates the recorded transition to Wi-Fi. Its trigger is unknown. The next boot disabled Panthor, selected Pixman and Qt software rendering, and reached automatic login with the TV still showing text. The system service report showed five Linlon display devices, with the TV on `card4-DP-4`. The last console line mentioned ACPI, but the system continued running for at least another 50 seconds. The compositor log was empty.

The [experimental login profile](kernel/overlay/opi6-profile) selects the DRM device with a connected display at login. This matters because the secondary GPU path in wlroots 0.18.2 requests DMA-BUF texture formats that Pixman cannot provide. The logic selected card 4 when tested against this board's connector list. A two-device ARM64 virtual machine displayed setup on either the first or the second device when tested separately. Connect the TV before boot. Switching to another display engine after login is unverified.

For early failures, keep the card intact. Firmware can read the microSD even when Linux cannot. Collect the BIOS version and ACPI hardware tables through EFI file services before handing control to Linux. Check which controller the firmware used for the reader and whether the kernel matched the board's ACPI IDs. A missing Linux log alone cannot distinguish an early reset from a failure to mount the boot volume. Keep hardware reports private as they can include device identifiers.

The `CIXH2020` resource conflict in the trace matches [CIX's PCIe ACPI fix](https://github.com/cixtech/cix-linux-main/blob/99c1300ff6f8a1a457d5055782dc21fd5705c780/patches-7.0/0030-disable-acpi-pcie-devices.patch). The pinned binary lacks the newer Sky1 ACPI PCIe driver and the dedicated CIX USB2 and USB3 PHY drivers in [CIX's updated configuration](https://github.com/cixtech/cix-linux-main/blob/99c1300ff6f8a1a457d5055782dc21fd5705c780/config/config-7.0.defconfig). Test those changes on hardware before attributing the reset to any of them.

## Rebuild the experimental wireless kernel

The [development build](kernel/build.sh) uses Linux 7.0.14, the CIX 7.0 series and six local patches (`pcie-initialization`, `sky1-probes`, `stage-hosts`, `split-phy`, `sky1-gpu`, `hda-dma-pool`). It lives outside the image build. The normal image still uses the signed archive package in [bsp.lock](../../boards/opi6/bsp.lock) and has not passed first boot on the board.

On Debian with Clang, LLVM and LLD 19, install the usual kernel build dependencies including make, bc, bison, flex, libelf-dev and libssl-dev, plus curl, patch, xz-utils and kmod. Run as an ordinary user in a fresh working directory. The script checks both input archives before extraction and stops if `build/` already exists inside the output directory.

```sh
JOBS=16 image/spike/opi6/kernel/build.sh "$HOME/.cache/couchmix-opi6-kernel"
```

The output under `build/stage` contains the ARM64 kernel `link.img` and the matching modules under `usr/lib/modules`. The [module list](kernel/modules.list) is limited to the development boot. Check the kernel, driver aliases, firmware and initramfs together before replacing any boot files. CIX's optional reboot logger is off because it faults when run in the ARM virtual machine.

For the radio experiment the kernel argument `sky1_stage_hosts` postpones binding the ACPI PCIe hosts. It labels a slot `sky1-radio-pending` only when controller 4 references the regulator named `pcie_wifibt_power`. The diagnostic initramfs waits for the system partition check and the display driver requests. It loads firmware from the read-only system partition, loads Bluetooth and Wi-Fi drivers, then changes the override on that one device to `sky1-pcie-cix` and requests a probe. A separate `sky1-radio-power` test can enable just the regulator to isolate USB Bluetooth from PCIe link training. Neither experiment qualifies Ethernet or NVMe.

## Build and verify without the board

Run from the repository root on Linux with an ARM64-capable container engine and privileged loop devices. The [builder](../../README.md#build-and-verify) uses Git-tracked files, including staged additions. Use a fresh output directory so the glob selects one build.

```sh
image/build.sh --board opi6 --out image/out/opi6
img=$(find image/out/opi6 -maxdepth 1 -name 'couchmix-launcher-opi6-*.img.xz' -print -quit)
image/check-rootfs.sh "$img"
image/test-firstboot.sh "$img"
image/test-arm64-uefi.sh "$img"
```

The static check verifies the disk layout, selector, APT pins, kernel, initramfs, graphics firmware, Mesa, ALSA profile, wireless firmware and controller drivers. Use a native ARM64 runner for the container test of systemd, provisioning and persistent state. Under x86-64 user-mode emulation, systemd credential setup can fail before the user session starts. The QEMU test needs the sibling `.slots/rootfs-b.img`, Python 3, `qemu-system-arm`, `qemu-efi-aarch64`, `fdisk`, `e2fsprogs`, `mtools` and `xz-utils`. Set `AAVMF_DIR` if the firmware files are outside `/usr/share/AAVMF`. Run it before removing the slots after OTA packaging.

QEMU boots the actual ARM64 EFI loader, kernel and initramfs on a generic virtual machine. The test adds a serial console and a test init to disposable copies of the roots. It checks USB and NVMe boot, DATA expansion and persistence, a one-shot B trial, fallback to A, confirmation of B and recovery after corrupting the primary selector. This leaves the board firmware, display, sound, radios and game performance to verify on hardware.

## Build a standalone development image

To exercise the CIX 7.0.14 wireless and software display changes together, start with the verified, unflashed `opi6` image above. The [development image tool](kernel/make-image.sh) needs Python 3, kmod, sfdisk, mtools, dosfstools, grub-common, cpio, zstd and xz-utils. It runs without root and creates a separate file. Keep the stock image and its checksum together. Use a new output path.

```sh
mkdir -p image/out/opi6/bringup
base="$img"
img=image/out/opi6/bringup/couchmix-launcher-opi6-tv.img.xz
image/spike/opi6/kernel/make-image.sh "$base" \
    "$HOME/.cache/couchmix-opi6-kernel/build/stage" \
    "$img"
```

The tool checks the staged modules and 12 PCIe and USB device IDs alongside the stock checksum, partition layout, board identifier, boot state and both GRUB menus. It changes only the EFI partition of a temporary copy. A normal boot of the original ROOT_A loads the experimental kernel (`cma=256M`), its modules and the startup hooks. Trial boots and ROOT_B retain the stock path. The hooks load `linlon_dp`, `trilin_dpsub`, and `panthor` (with automatic software fallback when no Panthor render node is present, such as in QEMU), bind only the wireless PCIe host and expose the matching modules in RAM. This image is for development. Leave updates off. It has no qualified fallback kernel, Ethernet or NVMe support. The static image tests above cover the stock image. Verify the development image separately on a fresh card.

In an offline ARM64 QEMU test with two virtual DRM devices and 128 GB of USB storage, the standalone development image expanded DATA, displayed controller setup, offered Wi-Fi setup, saved a local player and reached Home. Wi-Fi was skipped using the on-screen option. The VM kept the player on the next boot and completed clean power-menu shutdowns on both boots. The QEMU test used keyboard input and virtual displays.

## First boot on a TV

Use the same `opi6` image for every wireless adapter. The standard board needs a separate radio for wireless setup. With the power disconnected, fit the M.2 E-key card in the short slot between the two USB-C sockets on the underside, secure it and connect both antennas. A supported USB adapter can also provide Wi-Fi or Bluetooth. Some adapters provide only one of the two.

**Flashing erases the selected drive, including saves.** Use a spare microSD card of at least 32 GB with 512-byte logical sectors. In [Raspberry Pi Imager](https://www.raspberrypi.com/documentation/computers/imager.html), select **Use custom** on the OS tab and open the local `couchmix-launcher-opi6-*.img.xz`. Confirm the card's capacity, skip customisation, write and verify the card, then eject it.

Before release, run this test on a stock card with no saved network or developer key. Record any intervention required, even if setup succeeds afterward.

1. With the board off, insert the card and connect only HDMI and power. Orange Pi recommends a 100 W USB-C PD supply with a 20 V profile. Press the power button. Expect **Connect a controller** on the TV without entering firmware setup.
2. Put a Bluetooth gamepad in pairing mode. Pair before connecting to a network. Use the pad to continue, check the picture if prompted, join Wi-Fi using the on-screen keyboard and finish the player profile. Also test **Set up Wi-Fi later** offline.
3. Install and play a game, check HDMI sound, save and restart. The pad and network should reconnect, the save should survive and DATA should use the remaining space. Verify a signed update and recovery preserve that state before enabling public updates.

If setup needs Ethernet, a wired controller, a keyboard, shell commands or a driver download, record where it stopped before trying the developer instructions below.

### Radio coverage

Orange Pi lists the AX210 and RTL8852BE for its Debian image. The image checks use representative PCI and USB IDs to verify that the installed kernel matches each device to the expected driver. They also check for firmware, package notices and the upstream-signed wireless regulatory database required by the CIX kernel. **Only the AX210 has been tested on the standard 6.** Wi-Fi and the Bluetooth controller worked together during TV setup. Chip revisions, USB IDs, antennas and board-specific calibration data matter. [Orange Pi 6 Linux manual, §§2.1–2.9 and 3.7](https://drive.google.com/file/d/1V0WYn3n5XFR7bhLpId4hC7BAi5dgL6hq/view)

| Family | Examples covered by driver and firmware checks |
| --- | --- |
| Intel | AX210 PCIe Wi-Fi and USB Bluetooth |
| Realtek | RTL8852BE and RTL8852BU Wi-Fi, RTL8852BU and RTL8761BU Bluetooth |
| MediaTek | MT7921 PCIe and USB, MT7922 PCIe, MT7961 and MT7922 Bluetooth firmware |
| Qualcomm/Atheros | QCA6174 PCIe, AR9271 USB, QCA USB Bluetooth firmware |
| Broadcom | BCM4356 PCIe and BCM43143 USB Wi-Fi, selected BCM USB Bluetooth patches |

### Developer flashing and recovery

Use the devkit to provision the computer's Couchmix public key if remote diagnostics are needed. Keep the matching `.img.xz.sha256` beside the image. Identify the whole card with `lsblk -o NAME,SIZE,MODEL,TRAN,LOG-SEC,MOUNTPOINTS` on Linux or `diskutil list` on macOS. A built-in Mac reader can appear as internal. Check `diskutil info /dev/diskN` for the expected capacity, removable media and Secure Digital protocol. Replace `/dev/sdX` below with the whole card's path. The devkit asks before erasing it.

```sh
dev/couchmix-dev flash --board opi6 --device /dev/sdX --image "$img"
```

For a development card only, `--wifi "Network name"` prompts for a password and `--system` grants passwordless sudo on the console.

If automatic startup fails, press F2 or Esc on a USB keyboard at power-on. Record the BIOS version. Under **CIX System Manager → System Table Selection**, choose **ACPI**. Save changes with F10, confirm and restart. Choose the TF card in **Boot Manager**. It can appear as **UEFI USB Storage**. Disconnect other boot drives. The EFI loader is unsigned, so firmware that enforces Secure Boot will reject it. The image leaves SPI firmware alone. [Orange Pi 6 BIOS manual, §§3.6–3.7](https://drive.google.com/file/d/13YnRLvSusQuzuocngREJ-W8DIqrGyf6t/view)

For a black screen, try the provisioned console's Ethernet address and capture the debug log from the board's 3.3 V UART2 at 115200 baud. For an independent baseline, boot the [standard 6 vendor Debian image](https://drive.google.com/drive/folders/1SP68Q74vuvpcH2wsAkMJ-KTtLaer--q-) on another card using the same firmware and TV.

## Collect evidence on the first boot

Run the [read-only probes](collect.sh) from the machine used to prepare the card. Use the console's actual address if local name resolution is unavailable. Review the report before sharing it, since it can contain display names and Bluetooth addresses.

```sh
ssh -i "${XDG_CONFIG_HOME:-$HOME/.config}/couchmix-dev/id_ed25519" couchmix@couchmix.local \
  'bash -s' < image/spike/opi6/collect.sh > opi6-report.txt
```

Record the PCB revision, RAM, radio model, power supply, TV and image checksum with the report. Then check these items.

- **Boot and storage.** Confirm UEFI and ACPI, the selected root, DATA expansion, cold boot, reboot, power button and clean poweroff. The microSD reader is USB-attached. Qualify NVMe separately. The [shared GRUB backend](../../families/arm64-uefi/slot.py) uses GPT partition UUIDs on the boot disk. The factory layout is a 128 MiB FAT32 COUCHMIX ESP, two 4 GiB root slots and DATA. B starts empty.
- **Graphics.** Look for a Panthor render node, a connected display at 1080p60 and hardware GLES and Vulkan. Run [hello-gl and probe](../../../console/README.md#native-diagnostics) and the [WebGL2 probe](../../../console/web-runtime/README.md#reproducing-the-probe). Check actual presentation, input, save persistence and frame times. Keep the existing game tier until the measurements justify changing it.
- **TV sound.** Listen for distinct stereo channels over HDMI, then power-cycle the TV and repeat. The HDMI jack uses a PS185 DisplayPort bridge. The vendor Linux 6.6 manual calls the route `i2s9-dp4`. On the CIX kernel the [UCM profile](../../boards/opi6/ucm2/HiFi.conf) discovers ALSA jacks dynamically. If silent, compare `aplay -l`, `/proc/asound/pcm`, `amixer -c CARD controls` and `wpctl status` using the actual card ID. CIX still lists DP sound as unfinished. [CIX driver status](https://github.com/cixtech/cix-linux-main#support-status) · [Orange Pi 6 Linux manual, §3.13.3](https://drive.google.com/file/d/1V0WYn3n5XFR7bhLpId4hC7BAi5dgL6hq/view)
- **Network and controllers.** Test both RTL8125 ports, reconnect a controller during a game, then repeat under Wi-Fi traffic if a radio is installed.
- **Recovery.** Use a disposable test key and matching candidate image for the [A/B hardware procedure](../README.md#full-gated-candidate). Verify successful and failed updates and a signed offline repair through the reader with a known save on DATA.

## Build inputs and publication

The [BSP](../../boards/opi6/bsp.sh) pins CIX Linux 7.0 from its signed trixie archive. It loads USB storage, NVMe, `linlon_dp`, `trilin_dpsub` and Panthor early. Debian supplies Mesa and the [GPU and wireless firmware](https://packages.debian.org/source/trixie-backports/firmware-nonfree). The image check verifies representative Wi-Fi and Bluetooth files, package notices and kernel drivers. [Ubuntu's CIX changelog](https://discourse.ubuntu.com/t/ubuntu-concept-goes-cix-p1/82213) describes the early display driver requirement.

`RELEASE=0` keeps this target out of automatic builds and publication. The manual image workflow can verify it. Before enabling distribution, finish hardware qualification, verify corresponding source and redistribution terms for the exact kernel package, and mirror the locked inputs. See [provenance](../../boards/opi6/provenance) and [sources](../../boards/opi6/sources).
