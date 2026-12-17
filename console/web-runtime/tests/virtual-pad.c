/* Exercise the real helper with SDL's virtual controller in P4. Virtual
 * devices have no evdev path, so supply only that missing piece. */
#include <SDL2/SDL.h>
#include <assert.h>

static int joined = -1;

static const char *path_for_index(int index)
{
    if (index == joined)
        return "/dev/input/event2";
    return SDL_JoystickIsVirtual(index) ? "/dev/input/event3" : NULL;
}

#define SDL_GameControllerPathForIndex path_for_index
#define main helper_main
#include "../pads.c"
#undef main

static int vibrated;
static Uint16 motor_low, motor_high;

static int motors(void *unused, Uint16 low, Uint16 high)
{
    (void)unused;
    motor_low = low;
    motor_high = high;
    if (low == 65535 && high == 32768)
        vibrated = 1;
    return 0;
}

int main(void)
{
    assert(player("/dev/input/event0") == 0);
    assert(player("/dev/input/event4") < 0);
    assert(player("/dev/input/event10") < 0);
    assert(player(NULL) < 0);
    assert(!SDL_Init(SDL_INIT_GAMECONTROLLER));
    SDL_VirtualJoystickDesc desc = {
        .version = SDL_VIRTUAL_JOYSTICK_DESC_VERSION,
        .type = SDL_JOYSTICK_TYPE_GAMECONTROLLER,
        .naxes = SDL_CONTROLLER_AXIS_MAX,
        .nbuttons = SDL_CONTROLLER_BUTTON_MAX,
        .Rumble = motors,
    };
    int idx = SDL_JoystickAttachVirtualEx(&desc);
    assert(idx >= 0);
    SDL_Joystick *js = SDL_JoystickOpen(idx);
    assert(js);
    SDL_GameController *gc = SDL_GameControllerOpen(idx);
    assert(gc);
    SDL_JoystickSetVirtualAxis(js, SDL_CONTROLLER_AXIS_LEFTX, -32768);
    SDL_JoystickSetVirtualAxis(js, SDL_CONTROLLER_AXIS_LEFTY, 32767);
    SDL_JoystickSetVirtualAxis(js, SDL_CONTROLLER_AXIS_TRIGGERLEFT, 32767);
    SDL_JoystickSetVirtualButton(js, SDL_CONTROLLER_BUTTON_A, 1);
    SDL_JoystickSetVirtualButton(js, SDL_CONTROLLER_BUTTON_START, 1);
    SDL_JoystickSetVirtualButton(js, SDL_CONTROLLER_BUTTON_DPAD_UP, 1);
    update();
    fflush(stdout);
    char line[96];
    /* A bad command bypassing the preload must still stop both motors. */
    snprintf(line, sizeof(line), "3 %d 200 300 5000", pads[3].id);
    rumble(line);
    assert(motor_low == 200 && motor_high == 300);
    snprintf(line, sizeof(line), "3 %d 600 700 0", pads[3].id);
    rumble(line);
    assert(!motor_low && !motor_high);
    while (fgets(line, sizeof(line), stdin)) {
        rumble(line);
        if (motor_low == 32768 && motor_high == 65535 && joined == -1) {
            joined = SDL_JoystickAttachVirtualEx(&desc);
            assert(joined >= 0);
            update();
            fflush(stdout);
        }
        if (vibrated) {
            SDL_GameControllerClose(gc);
            SDL_JoystickClose(js);
            assert(!SDL_JoystickDetachVirtual(idx));
            update();
            fflush(stdout);
            vibrated = 0;
        }
    }
    SDL_Quit();
    return 0;
}
