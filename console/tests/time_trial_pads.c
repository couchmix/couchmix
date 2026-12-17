/* Exercise the sample's SDL3 event loop with virtual gamepads. Like the web
 * runtime's SDL2 test, supply the evdev paths missing from virtual devices. */
#include <SDL3/SDL.h>
#include <assert.h>
#include <stdio.h>

static SDL_Joystick *pads[3];

static const char *device_path(SDL_Gamepad *pad) {
    static const char *paths[] = {"/dev/input/event0", "/dev/input/event1", "/dev/input/event2"};
    for (int i = 0; i < 3; ++i)
        if (pads[i] == SDL_GetGamepadJoystick(pad)) return paths[i];
    return NULL;
}

static void connect_pad(int slot) {
    SDL_VirtualJoystickDesc desc;
    SDL_INIT_INTERFACE(&desc);
    desc.type = SDL_JOYSTICK_TYPE_GAMEPAD;
    desc.naxes = SDL_GAMEPAD_AXIS_COUNT;
    desc.nbuttons = SDL_GAMEPAD_BUTTON_COUNT;
    SDL_JoystickID id = SDL_AttachVirtualJoystick(&desc);
    assert(id && SDL_IsGamepad(id));
    pads[slot] = SDL_OpenJoystick(id);
    assert(pads[slot]);
}

static bool next_event(SDL_Event *event) {
    if (SDL_PollEvent(event)) return true;
    static int frame;
    bool team = SDL_getenv("TEST_TEAM") != NULL;
    if (frame == 0) {
        connect_pad(0);
        if (team) connect_pad(2);
    }
    if (team && frame == 8) {
        assert(rename("joined.json", "session.json") == 0);
        connect_pad(1);
    }
    // A new instance of the same device arrives before the old one goes.
    if (team && frame == 21) connect_pad(0);
    for (int i = 0; i < 3; ++i) {
        int tick = frame - (i == 1 ? 10 : 2);
        if (!pads[i] || tick < 0 || tick >= 50) continue;
        int button = tick < 2 ? SDL_GAMEPAD_BUTTON_DPAD_RIGHT : SDL_GAMEPAD_BUTTON_SOUTH;
        assert(SDL_SetJoystickVirtualButton(pads[i], button, tick % 2 == 0));
    }
    if (++frame == 62) {
        *event = (SDL_Event){.type = SDL_EVENT_QUIT};
        return true;
    }
    return false;
}

#define SDL_GetGamepadPath device_path
#define SDL_PollEvent next_event
#include "../carts/time-trial/main.c"
