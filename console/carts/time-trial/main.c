/* SDL3 local time trial. Each slot keeps its own lap while new players join.
 * jsmn.h is the unmodified MIT-licensed tokenizer from jsmn 1.1.0. */
#include <SDL3/SDL.h>
#include <SDL3_image/SDL_image.h>
#include <SDL3_ttf/SDL_ttf.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "jsmn.h"

enum { TAPS = 24, MAX_RECORDS = 8 };
typedef struct { char id[129], name[80]; int ms; } Record;
typedef struct {
    Record player;
    char prefs[192], device[64];
    SDL_Texture *avatar;
    SDL_Gamepad *pad;
    int paint, taps;
} Lane;

static Lane lanes[4];
static Record records[MAX_RECORDS];
static int count;
static char scores[512];
static const char *session;
static SDL_Renderer *r;
static TTF_Font *font;
static const SDL_Color white = {246,248,255,255}, lime = {225,255,93,255}, ink = {18,26,45,255};
static const SDL_Color colors[] = {{255,128,107,255}, {108,227,255,255}, {164,239,134,255},
                                   {244,188,255,255}, {255,217,91,255}};
static bool save_error;

/* Session objects and the sample's own files use printable UTF-8 strings.
 * The console writes non-ASCII characters directly. Only quotes and
 * backslashes need escapes. Skip unknown fields, including nested values. */
typedef struct { char data[16384]; jsmntok_t tokens[256]; int n; } Json;
static bool read_json(Json *j, const char *path) {
    FILE *f = fopen(path, "rb");
    if (!f) return false;
    size_t len = fread(j->data, 1, sizeof j->data, f);
    fclose(f);
    if (len == sizeof j->data) return false;
    j->data[len] = 0;
    jsmn_parser parser;
    jsmn_init(&parser);
    j->n = jsmn_parse(&parser, j->data, len, j->tokens, SDL_arraysize(j->tokens));
    return j->n > 0;
}

static int next(Json *j, int i) {
    int end = j->tokens[i++].end;
    while (i < j->n && j->tokens[i].start < end) ++i;
    return i;
}

static int field(Json *j, int object, const char *name) {
    if (j->tokens[object].type != JSMN_OBJECT) return -1;
    int end = next(j, object);
    for (int i = object + 1; i + 1 < end; i = next(j, i + 1)) {
        jsmntok_t t = j->tokens[i];
        if (t.type == JSMN_STRING && (int)strlen(name) == t.end - t.start &&
            !memcmp(j->data + t.start, name, strlen(name))) return i + 1;
    }
    return -1;
}

static int number(Json *j, int i, const char *key) {
    int n = field(j, i, key);
    if (n < 0 || j->tokens[n].type != JSMN_PRIMITIVE) return -1;
    int value = 0;
    for (int p = j->tokens[n].start; p < j->tokens[n].end; ++p) {
        int digit = j->data[p] - '0';
        if (digit < 0 || digit > 9 || value > (INT_MAX - digit) / 10) return -1;
        value = value * 10 + digit;
    }
    return value;
}

static void string(Json *j, int i, const char *key, char *out, size_t cap) {
    int n = field(j, i, key);
    if (n >= 0 && j->tokens[n].type == JSMN_STRING) {
        int end = j->tokens[n].end;
        for (int p = j->tokens[n].start; p < end && cap > 1; ++p, --cap) {
            if (j->data[p] == '\\' && p + 1 < end) ++p;
            *out++ = j->data[p];
        }
    }
    *out = 0;
}

static void quoted(FILE *f, const char *s) {
    fputc('"', f);
    for (; *s; ++s) {
        if (*s == '"' || *s == '\\') fputc('\\', f);
        fputc(*s, f);
    }
    fputc('"', f);
}

static void save(const char *path, Lane *prefs) {
    if (!*path) return; // Guest or desktop practice
    char temp[544];
    SDL_snprintf(temp, sizeof temp, "%s.new", path);
    FILE *f = fopen(temp, "w");
    if (!f) { save_error = true; return; }
    if (prefs) {
        fprintf(f, "{\"paint\":%d}\n", prefs->paint);
    } else {
        fputs("[", f);
        for (int i = 0; i < count; ++i) {
            fprintf(f, "%s{\"id\":", i ? "," : "");
            quoted(f, records[i].id);
            fputs(",\"name\":", f);
            quoted(f, records[i].name);
            fprintf(f, ",\"ms\":%d}", records[i].ms);
        }
        fputs("]\n", f);
    }
    int failed = ferror(f);
    save_error = fclose(f) || failed || rename(temp, path);
    if (save_error) remove(temp);
}

static void load_records(void) {
    const char *dir = SDL_getenv("COUCHMIX_SHARED_SAVE_DIR");
    if (!dir || !*dir) return;
    SDL_snprintf(scores, sizeof scores, "%s/records.json", dir);
    Json j;
    if (!read_json(&j, scores) || j.tokens[0].type != JSMN_ARRAY) return;
    for (int i = 1; i < j.n && count < MAX_RECORDS; i = next(&j, i)) {
        Record *p = &records[count];
        string(&j, i, "id", p->id, sizeof p->id);
        string(&j, i, "name", p->name, sizeof p->name);
        p->ms = number(&j, i, "ms");
        if (*p->id && p->ms >= 0) ++count;
    }
}

static void refresh(void) {
    Json j;
    if (!session) {
        SDL_strlcpy(lanes[0].player.name, "Practice", sizeof lanes[0].player.name);
        return;
    }
    if (!read_json(&j, session) || number(&j, 0, "version") != 1) return;
    int players = field(&j, 0, "players");
    if (players < 0 || j.tokens[players].type != JSMN_ARRAY) return;
    for (int i = players + 1; i < next(&j, players); i = next(&j, i)) {
        int slot = number(&j, i, "slot");
        if (slot < 0 || slot > 3) continue;
        Lane *l = &lanes[slot];
        if (*l->player.name) continue; // existing assignments never change
        string(&j, i, "name", l->player.name, sizeof l->player.name);
        if (!*l->player.name) continue;
        string(&j, i, "device", l->device, sizeof l->device);
        string(&j, i, "id", l->player.id, sizeof l->player.id);
        l->paint = slot;
        if (!*l->player.id) continue;
        char avatar[128], dir[160];
        string(&j, i, "avatar_path", avatar, sizeof avatar);
        if (*avatar) l->avatar = IMG_LoadTexture(r, avatar);
        string(&j, i, "save_dir", dir, sizeof dir);
        if (!*dir) continue;
        SDL_snprintf(l->prefs, sizeof l->prefs, "%s/prefs.json", dir);
        Json prefs;
        if (read_json(&prefs, l->prefs)) {
            int paint = number(&prefs, 0, "paint");
            if (paint >= 0 && paint < (int)SDL_arraysize(colors)) l->paint = paint;
        }
    }
}

static void connect_gamepad(SDL_JoystickID id) {
    refresh(); // session.json is replaced before eventN appears
    SDL_Gamepad *pad = SDL_OpenGamepad(id);
    if (!pad) return;
    const char *path = SDL_GetGamepadPath(pad);
    for (int i = 0; i < 4; ++i) {
        Lane *lane = &lanes[i];
        if (!*lane->player.name) continue;
        if (session && (!path || !*lane->device || strcmp(path, lane->device))) continue;
        if (lane->pad) {
            if (!session || SDL_GetGamepadID(lane->pad) == id) break;
            // A replacement can arrive before the old instance's removal.
            SDL_CloseGamepad(lane->pad);
        }
        lane->pad = pad;
        return;
    }
    SDL_CloseGamepad(pad);
}

static void action(Lane *l, int button) {
    if (button == SDL_GAMEPAD_BUTTON_EAST) {
        l->taps = l->player.ms = 0;
    } else if (button == SDL_GAMEPAD_BUTTON_DPAD_LEFT || button == SDL_GAMEPAD_BUTTON_DPAD_RIGHT) {
        int n = SDL_arraysize(colors);
        l->paint = (l->paint + (button == SDL_GAMEPAD_BUTTON_DPAD_LEFT ? -1 : 1) + n) % n;
        save(l->prefs, l);
    } else if (button == SDL_GAMEPAD_BUTTON_SOUTH && l->taps < TAPS && ++l->taps == TAPS && *l->player.id) {
        int i = 0;
        while (i < count && strcmp(records[i].id, l->player.id)) ++i;
        if (i < count && records[i].ms <= l->player.ms) return;
        if (i == MAX_RECORDS) {
            if (records[i-1].ms <= l->player.ms) return;
            --i;
        } else if (i == count) ++count;
        while (i > 0 && records[i-1].ms > l->player.ms) {
            records[i] = records[i-1];
            --i;
        }
        records[i] = l->player;
        save(scores, NULL);
    }
}

static void box(float x, float y, float w, float h, SDL_Color c) {
    SDL_SetRenderDrawColor(r, c.r, c.g, c.b, 255);
    SDL_RenderFillRect(r, &(SDL_FRect){x,y,w,h});
}

static void label(float x, float y, float height, float width, SDL_Color c, const char *text) {
    SDL_Surface *s = TTF_RenderText_Blended(font, text, 0, c);
    if (!s) return;
    SDL_Texture *t = SDL_CreateTextureFromSurface(r, s);
    SDL_RenderTexture(r, t, NULL, &(SDL_FRect){x,y,SDL_min(width, s->w * height / s->h),height});
    SDL_DestroyTexture(t);
    SDL_DestroySurface(s);
}

static void draw(int elapsed) {
    box(0, 0, 1280, 720, ink);
    label(54, 32, 68, 540, white, "TIME TRIAL");
    label(883, 55, 30, 300, lime, "FAMILY BESTS");
    int y = 130;
    char text[80];
    for (int i = 0; i < 4; ++i) {
        Lane *l = &lanes[i];
        if (!*l->player.name) continue;
        if (l->taps && l->taps < TAPS) l->player.ms += SDL_min(100, elapsed);
        SDL_Color paint = colors[l->paint];
        box(54,y,764,108,(SDL_Color){36,49,76,255});
        box(54,y,6,108,paint);
        if (l->avatar) SDL_RenderTexture(r, l->avatar, NULL, &(SDL_FRect){79,y+8,46,46});
        SDL_snprintf(text, sizeof text, "P%d", i + 1);
        label(142,y+14,32,55,paint,text);
        label(204,y+14,32,390,white,l->player.name);
        SDL_snprintf(text, sizeof text, "%.2f s", l->player.ms / 1000.);
        label(665,y+14,32,135,l->taps == TAPS ? lime : white,text);
        for (int x = 78; x < 750; x += 30)
            box(x,y+76,16,3,(SDL_Color){83,97,126,255});
        for (int k = 0; k < 8; ++k)
            box(768 + (k%2)*9,y+58+(k/2)*9,9,9,((k+k/2)%2) ? white : ink);
        int x = 78 + 669 * l->taps / TAPS;
        box(x,y+64,46,25,paint);
        box(x+10,y+67,20,19,ink);
        box(x+29,y+67,4,19,white);
        y += 124;
    }
    if (!count) label(883,136,28,300,white,"No times yet");
    for (int i = 0; i < count; ++i) {
        label(883,136+58*i,26,185,white,records[i].name);
        SDL_snprintf(text, sizeof text, "%.2f s", records[i].ms / 1000.);
        label(1082,136+58*i,26,140,lime,text);
    }
    label(54,650,29,1160,save_error ? lime : white,
          save_error ? "Save unavailable" : "A   Tap 24 times to sprint       B   Reset lane       Left / Right   Paint");
    SDL_RenderPresent(r);
}

int main(void) {
    SDL_Window *window;
    if (!SDL_Init(SDL_INIT_GAMEPAD | SDL_INIT_VIDEO) || !TTF_Init() ||
        !SDL_CreateWindowAndRenderer("Time Trial", 1280, 720, SDL_WINDOW_RESIZABLE, &window, &r)) return 1;
    font = TTF_OpenFont("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 42);
    if (!font) return 1;
    SDL_SetRenderLogicalPresentation(r, 1280, 720, SDL_LOGICAL_PRESENTATION_LETTERBOX);
    SDL_SetRenderVSync(r, 1);
    session = SDL_getenv("COUCHMIX_SESSION_FILE");
    if (session && !*session) session = NULL;
    load_records();
    refresh();
    Uint64 last = SDL_GetTicks();
    bool running = true;
    while (running) {
        SDL_Event e;
        while (SDL_PollEvent(&e)) {
            if (e.type == SDL_EVENT_QUIT) running = false;
            if (e.type == SDL_EVENT_GAMEPAD_ADDED) connect_gamepad(e.gdevice.which);
            for (int i = 0; i < 4; ++i) {
                Lane *l = &lanes[i];
                if (!l->pad) continue;
                if (e.type == SDL_EVENT_GAMEPAD_REMOVED && SDL_GetGamepadID(l->pad) == e.gdevice.which) {
                    SDL_CloseGamepad(l->pad);
                    l->pad = NULL;
                } else if (e.type == SDL_EVENT_GAMEPAD_BUTTON_DOWN && SDL_GetGamepadID(l->pad) == e.gbutton.which)
                    action(l, e.gbutton.button);
            }
            if (e.type == SDL_EVENT_KEY_DOWN && !e.key.repeat) {
                if (e.key.key == SDLK_ESCAPE) running = false;
                int i = 0;
                while (i < 4 && !*lanes[i].player.name) ++i;
                if (i == 4) continue;
                if (e.key.key == SDLK_SPACE) action(&lanes[i], SDL_GAMEPAD_BUTTON_SOUTH);
                if (e.key.key == SDLK_R) action(&lanes[i], SDL_GAMEPAD_BUTTON_EAST);
                if (e.key.key == SDLK_LEFT) action(&lanes[i], SDL_GAMEPAD_BUTTON_DPAD_LEFT);
                if (e.key.key == SDLK_RIGHT) action(&lanes[i], SDL_GAMEPAD_BUTTON_DPAD_RIGHT);
            }
        }
        Uint64 now = SDL_GetTicks();
        draw((int)(now - last));
        last = now;
        SDL_Delay(8);
    }
    TTF_CloseFont(font);
    TTF_Quit();
    SDL_Quit();
    return 0;
}
