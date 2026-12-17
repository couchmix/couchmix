---
title: Controllers and display
description: Couchmix assigns up to four controllers in player order. Read input with SDL or the browser Gamepad API and handle disconnects, pauses and display scaling.
---

Couchmix gives a game up to four controllers in player order. Make every
menu usable with a controller, including the first screen and any prompts
that appear after a player disconnects.

## Button positions

Native games use SDL’s gamepad API for input and rumble. Face buttons follow
their physical positions. A controller may have a different letter printed
on the same button.

| Position | SDL2 | SDL3 |
| --- | --- | --- |
| Bottom | A | `SDL_GAMEPAD_BUTTON_SOUTH` |
| Right | B | `SDL_GAMEPAD_BUTTON_EAST` |
| Left | X | `SDL_GAMEPAD_BUTTON_WEST` |
| Top | Y | `SDL_GAMEPAD_BUTTON_NORTH` |

**Home** belongs to the console. Pressing it opens RoomGlass, the Couchmix
launcher. Use a different button for an in-game pause menu.

## Players joining and leaving

Open each controller as it appears. In SDL3, handle
`SDL_EVENT_GAMEPAD_ADDED` and pass `event.gdevice.which` to
`SDL_OpenGamepad`. Keep the device ID alongside the player’s state. Handle
`SDL_EVENT_GAMEPAD_REMOVED` by closing the matching gamepad.

If a controller in use disconnects, the console pauses play. When a
controller joins or reconnects, check its device ID before assigning
it to a player. The starter’s
[`join` and `leave` functions](https://github.com/couchmix/couchmix/blob/main/dev/kit/starter/src/main.c)
show how to handle both events.

For [multi-profile sessions](/docs/build/multi-profile/), match
`SDL_GetGamepadPath(pad)` to the player’s `device` in the session file.
Slots can have gaps. A two-player game might get controllers at
`/dev/input/event0` and `/dev/input/event2`. Reopen the file whenever
you get `SDL_EVENT_GAMEPAD_ADDED`. An existing player who reconnects
keeps their slot and profile.

To try a second player without another controller, run these commands one
at a time on your computer while the starter is playing. Use a free slot.

```sh
couchmix input --pad 2 connect
couchmix input --pad 2 right:500ms a
couchmix input --pad 2 disconnect
```

The second character should move right for half a second and hop.
Disconnecting the controller should pause the game.

## Web controllers

Read `navigator.getGamepads()` each frame. Slots 0 through 3 correspond
to players 1 through 4. An empty slot is `null`. Listen for
`gamepadconnected` and `gamepaddisconnected` when players join or leave.

With multi-profile support, match `Gamepad.index` to `player.slot` in
`window.couchmix.players`. The runtime sends `playerschange` on
`window.couchmix` before `gamepadconnected` on `window` for a new player.

```js
const playerOne = navigator.getGamepads()[0]
const jumpHeld = playerOne?.buttons[0].pressed ?? false
```

Button 0 is the bottom face button. To vibrate a controller that supports
rumble, call `vibrationActuator.playEffect()` with strengths from 0 to 1
and a duration of up to 5,000 milliseconds.

```js
playerOne?.vibrationActuator?.playEffect("dual-rumble", {
  duration: 150,
  strongMagnitude: 0.6,
  weakMagnitude: 0.3
})
```

## Display and sound

For a native game, open a fullscreen Wayland window. The
[web runtime](/docs/reference/runtime/#web-runtime) opens one for you.
RoomGlass removes the launch screen when your first window appears. For
a slow load, draw a loading screen before you read large assets.

By default, games see a 1920 × 1080 surface on a 4K TV. Use the window’s
reported pixel dimensions when you create render targets. The
[SDL3 starter](/docs/build/sdl3/) draws at 640 × 360 and lets SDL scale the
picture to fit.

To let a game use the TV’s native scale, set `"native_scale": true` in
the game’s [manifest entry](/docs/reference/manifest/#game-fields). A
3840 × 2160 frame has four times as many pixels as a 1080p frame. Check
frame times on your slowest supported device before enabling this.

PipeWire handles sound through its PulseAudio interface. Use the default
playback device. Games have access to the PulseAudio socket only.

## Pause and resume

When a player presses **Home**, the console fades out the audio, mutes
rumble and freezes the game. **Resume** continues the same process.

Your clock may advance while the game is frozen. If a player spends
30 seconds in RoomGlass, the next frame could otherwise advance the
simulation by 30 seconds. The starter limits each update to 50 milliseconds.

```c
// Set last to SDL_GetTicksNS() before entering the game loop.
Uint64 now = SDL_GetTicksNS();
float dt = (float)(now - last) / 1e9f;
last = now;
if (dt > 0.05f) dt = 0.05f;
```

Try pausing mid-jump with sound playing. On resume, the character should
finish the jump and audio should return.

## Close game

In a native game, handle a window close request or the SDL quit event
(`SDL_EVENT_QUIT` in SDL3). The console normally allows three seconds
to exit. In a web game, [save progress during play](/docs/reference/storage/#web-saves)
so a player can close the window at any time. Relaunch the game to check
that it reads the last save.
