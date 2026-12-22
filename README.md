# Couchmix

[Couchmix](https://couchmix.gg/) turns a single-board computer (SBC),
mini PC, or handheld into an open-source game console. Install games
straight from GitHub and play with an Xbox, PlayStation, or Switch Pro
controller. Build games in your favorite engine.

<picture>
  <source media="(prefers-reduced-motion: reduce) and (prefers-color-scheme: dark)" srcset="assets/launcher-midnight.png">
  <source media="(prefers-reduced-motion: reduce)" srcset="assets/launcher.png">
  <source media="(prefers-color-scheme: dark)" type="image/webp" srcset="assets/launcher-midnight.webp">
  <source type="image/webp" srcset="assets/launcher.webp">
  <img src="assets/launcher.gif" alt="Couchmix Home with game covers on the Paper waves background. A player browses the Library and opens Bento Club in Discover.">
</picture>

## Features

- Run on ARM and x86 hardware, including
  [Pi boards](https://couchmix.gg/devices/raspberry-pi-5/),
  [AYN](https://couchmix.gg/devices/ayn-odin-2-portal/), and
  [mini PCs](https://couchmix.gg/devices/x86-64/).
- Publish and install games through GitHub.
- Use your console as a dev kit.
- Play with Xbox, PlayStation, and Switch Pro controllers.
- Sell games on itch.io or accept tips through GitHub.
- Set parental controls for games and internet access.
- Build with your favorite native or web game engine.

## Devices

Couchmix runs on arm64 and x86. It's been tested on the following devices.

- [x86-64 PC](https://couchmix.gg/devices/x86-64/)
- [Raspberry Pi 5](https://couchmix.gg/devices/raspberry-pi-5/)
- [Radxa ROCK 5C](https://couchmix.gg/devices/rock-5c/)
- [Orange Pi 5B](https://couchmix.gg/devices/orange-pi-5b/)
- [Orange Pi 6](https://couchmix.gg/devices/orange-pi-6/)
- [AYN Odin 2 Portal](https://couchmix.gg/devices/ayn-odin-2-portal/)
- [AYN Odin 3](https://couchmix.gg/devices/ayn-odin-3/)

If you need hardware, [visit the Couchmix shop](https://couchmix.gg/devices/shop/)
to find a device that fits your budget.

## Setup

Follow the [setup guides](https://couchmix.gg/devices/guides/) to install
Couchmix on your device.

## Development

Install the [Couchmix dev kit](https://developer.couchmix.gg/) on Linux
or a Mac with Apple silicon.

```bash
curl -fsSL https://couchmix.gg/install.sh | sh
```

On Windows, use PowerShell 7.

```powershell
Invoke-WebRequest -UseBasicParsing https://couchmix.gg/install.ps1 -OutFile install.ps1
.\install.ps1
```

Create a new game.

```bash
couchmix new my-game && cd my-game
```

Turn on **Settings → About → Developer mode** on your console, then find
and [pair your console](https://developer.couchmix.gg/docs/start/pair/) on
your computer.

```bash
couchmix find && couchmix pair --development
```

Start Docker on your computer, then deploy your game to your console.

```bash
couchmix dev
```

See the [developer docs](https://developer.couchmix.gg/docs/) for more
information.

## License

Couchmix is open source under the [MIT License](LICENSE). It's provided
as is, without warranty. See the [Couchmix terms](https://couchmix.gg/terms/).

Couchmix and the Couchmix logo are trademarks of Weldloop LLC.
