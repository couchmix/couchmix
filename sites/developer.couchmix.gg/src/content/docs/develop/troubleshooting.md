---
title: Troubleshoot a Couchmix game or console
description: Find the cause of a missing game file, an ARM64 alignment error or a blank screen. Check the USB connection when the dev kit cannot find a board.
---

Run `couchmix check` in your game folder first. If the check passes but the
game closes on the TV, run `couchmix logs --no-follow -n 100` in the same
folder and verify the game name at the top of the log.

## Why is a file missing when I can see it on disk?

For `the program 'bin/star-hop' is missing from the game directory`, check
the spelling and capitalization in `exec`. For
`the HTML entry 'index.html' is missing from the game directory`, check
`entry`. Both paths start at the root of the package.

When playing from your project, the kit respects Git’s ignore rules.
Run `git check-ignore -v bin/star-hop` with the missing path. If it prints
a rule, narrow that rule or [package a clean export](/docs/publish/package/#package-an-export-folder).
With `couchmix pack --dir dist --no-build`, the program belongs at
`dist/bin/star-hop`, and `exec` still names `bin/star-hop`.

## Why does the Pi 5 need 16 KiB alignment?

The Pi 5 uses 16 KiB memory pages. The kit checks every ARM64 package
so the same build also works there. If an error includes
`isn't aligned for 16 KiB pages` and `PT_LOAD`, relink the file named
in the error. With GCC or Clang, pass `-Wl,-z,max-page-size=16384` at
link time. A bundled library can fail this check even if the main
executable passes. [Check the native binaries](/docs/reference/runtime/#native-binaries)
again with `couchmix check --arch arm64`.

If the error says `is built for another machine`, check the
[CPU target](/docs/reference/hardware/#build-targets) instead. Use a separate
export folder for each CPU to keep old libraries out of the package.

## Why does a native game open on my desktop but show a blank screen on the TV?

Check the game log for an X11 or renderer initialization error. Couchmix
provides Wayland without an X server. Enable Wayland in the engine build and
check that it can select a renderer the console supports.

For example, `Needs Vulkan 1.2. This console supports OpenGL ES 3.1.`
means the declared graphics requirement blocks launch. If the game can also
run on GLES, test that path on the device before you add it to
[`hardware.graphics`](/docs/reference/hardware/#declare-requirements).
Listing a fallback in the manifest won't switch renderers for you.

## Why does a 2D web game say “Hardware WebGL2 is unavailable”?

The shared browser checks hardware WebGL2 before it loads the game, even
when the game uses a 2D canvas. Test on a console with accelerated WebGL2.
If the page loads but assets are missing, check the log for HTTP 404 errors,
then check relative URLs and capitalization in the [web package](/docs/build/web/).

## Why can't the kit find a board over USB?

For `no recovery board found`, use a USB data cable and follow the
procedure for your exact board. Disconnect power before changing connections.

- [Raspberry Pi 5](https://couchmix.gg/devices/raspberry-pi-5/) uses the power
  button to enter USB boot mode.
- [ROCK 5C](https://couchmix.gg/devices/rock-5c/) uses the upper blue USB-A
  port for data and USB-C for power. Check the MaskROM pin locations in the guide.
- [Orange Pi 5B](https://couchmix.gg/devices/orange-pi-5b/) uses the middle
  USB-C port for data and the outer USB-C port for power. Hold MaskROM while
  applying power. Android's USB ID `2207:0006` changes to `2207:350b` in MaskROM.

The two Rockchip boards share a recovery USB ID. Select `--board rock5c` or
`--board opi5b` explicitly. Verify the device and back up data before
[flashing](/docs/reference/cli/). Writing an image erases the selected storage.
