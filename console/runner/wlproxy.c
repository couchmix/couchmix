/* Wayland stream proxy for a single game launch. Each display connection gets
 * its own upstream socket and object namespace. Unknown interfaces, including
 * buffer creation and GPU protocols, pass through without decoding.
 *
 * When --cap-height is active (Performance mode), the proxy scales fullscreen
 * xdg_toplevel surfaces via compositor wp_viewporter using borrowed object IDs
 * and rescales pointer/touch coordinates accordingly. Known limitation:
 * xdg_popup and wl_subsurface children of a capped toplevel are not individually
 * viewport-scaled (Couchmix games run fullscreen without OS popups/menus). */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

enum { CLIENT, SERVER, SIDES };
enum { MAX_CLIENTS = 32, BUCKETS = 257, MAX_OBJECTS = 16384,
       MAX_MESSAGE = 65532, BLOCK_SIZE = 8192, MAX_QUEUE = 4 << 20,
       MAX_RIGHTS = 253, MAX_QUEUED_FDS = 2 * MAX_RIGHTS, /* Linux SCM_MAX_FD is 253 per sendmsg */
       TEARDOWN_PING_MS = 200, MAX_TEARDOWN_PINGS = 8,
       PREPARE_FRAME_MS = 4, MAX_PREPARE_FRAMES = 256,
       DT_BUCKETS = 10, JITTER_BUCKETS = 8, IDLE_GAP_US = 200000,
       MAX_FRAME_TRACE_SAMPLES = 100000,
       MAX_TOUCH_POINTS = 16, BORROWED_ID_CAP = 4,
       CAP_HEIGHT_MIN = 120, CAP_HEIGHT_MAX = 4320 };
static const uint32_t SYNTHETIC_PING_BASE = 0xc0000000u;

struct rights {
    unsigned count;
    int fd[MAX_RIGHTS];
};

struct block {
    struct block *next;
    size_t capacity, allocated, used, sent, map_offset;
    uint64_t registry_generation;
    uint32_t global_name;
    unsigned nfds;
    uint8_t *data;
    int fds[];
};

struct endpoint {
    int fd;
    bool eof, shutdown;
    struct rights rights;
    size_t buffered, allocated;
    unsigned queued_fds, queued_globals;
    uint8_t input[MAX_MESSAGE];
    struct block *first, *last;
};

enum iface { OTHER, DISPLAY, REGISTRY, COMPOSITOR, SURFACE, WM_BASE,
             RETIRED_WM_BASE, XDG_SURFACE, TOPLEVEL, OUTPUT, SEAT, POINTER, KEYBOARD, TOUCH,
             RELATIVE_MANAGER, RELATIVE_POINTER, CURSOR_MANAGER, CURSOR_DEVICE,
             FRACTIONAL_MANAGER, FRACTIONAL,
             XDG_OUTPUT_MANAGER, XDG_OUTPUT, PROXY_VIEWPORTER, PROXY_VIEWPORT,
             FRAME_CB };

struct prepare_frame {
    struct prepare_frame *next;
    uint32_t cb_id, surface_id, buf_id;
    uint64_t due_at;
    bool committed, orphaned, server_done, server_deleted;
};

struct output {
    uint32_t (*modes)[4]; /* flags, width, height, refresh */
    size_t count, capacity;
    uint32_t scale, sent_scale;
    int32_t transform;
    bool fresh_modes, fresh_scale;
};

struct touch_point {
    bool active;
    int32_t id;
    uint32_t surface;
};

struct touch {
    struct touch_point points[MAX_TOUCH_POINTS];
};

struct ping {
    struct ping *next;
    uint32_t wm, serial;
    bool answered;
};

struct object {
    struct object *next;
    uint32_t id, surface, toplevel, pointer, version;
    uint32_t viewport_id, focus_surface;
    int32_t real_w, real_h, cap_w, cap_h;
    uint64_t pointer_generation; /* do not address a released or recycled wl_pointer */
    uint64_t registry_generation; /* isolate queued wl_registry.global blocks per registry */
    struct output *output;
    struct touch *touch;
    int32_t output_transform;
    enum iface type;
    uint32_t pending_buf, entered_output;
    bool attached, fullscreen, destroyed, capped, vp_dirty, vp_active;
};

struct connection {
    struct endpoint end[SIDES];
    struct object *objects[BUCKETS];
    unsigned count, num_pings, toplevels, teardown_pings, num_frames;
    uint64_t next_pointer, next_registry, teardown_at;
    uint32_t synthetic_ping;
    uint32_t registry_id, viewporter_global, viewporter_id;
    uint32_t borrowed_ids[BORROWED_ID_CAP];
    unsigned borrowed_count;
    bool had_toplevel, teardown_armed;
    struct ping *pings;
    struct prepare_frame *frames, *frames_tail;
};

struct frame_stats {
    uint64_t total_commits;
    uint64_t active_frames;
    uint64_t idle_intervals;
    uint64_t active_us;
    uint64_t dt_buckets[DT_BUCKETS];
    uint64_t jitter_buckets[JITTER_BUCKETS];
    uint64_t prev_us;
    uint64_t prev_dt_us;
    uint32_t refresh_mhz;
    bool have_prev;
    bool have_prev_dt;
    FILE *trace_fp;
    uint32_t trace_samples;
    bool trace_header_written;
};

static struct connection *clients[MAX_CLIENTS];
static struct sockaddr_un upstream = {.sun_family = AF_UNIX};
static int listener = -1, notify = -1, control = -1;
static volatile sig_atomic_t stopping;
static bool mapped, frozen, hide_cursor, hide_scale, fullscreen, prepare_mode;
static uint32_t cap_height;
static const char *app_id;
static const char *frame_trace_path;
static struct frame_stats frames;

static void stop(int sig) { (void)sig; stopping = 1; }

static uint64_t now_us(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return 0;
    return (uint64_t)ts.tv_sec * 1000000u + (uint64_t)ts.tv_nsec / 1000u;
}

static uint64_t now_ms(void)
{
    return now_us() / 1000u;
}

/* The launcher doesn't get the focused game's Wayland input. Report only
 * activity, never key codes or coordinates. The notification pipe is
 * nonblocking so a busy supervisor cannot stall the game. */
static void notify_activity(void)
{
    static uint64_t next_ms;
    uint64_t now = now_ms();
    if (now < next_ms) return;
    if (write(notify, "A\n", 2) == 2) next_ms = now + 1000;
}

static unsigned dt_bucket(uint64_t dt_us)
{
    static const uint64_t edges[DT_BUCKETS - 1] = {
        9000, 13000, 18000, 22000, 28000, 36000, 50000, 80000, IDLE_GAP_US + 1,
    };
    for (unsigned i = 0; i < DT_BUCKETS - 1; i++)
        if (dt_us < edges[i]) return i;
    return DT_BUCKETS - 1;
}

static unsigned jitter_bucket(uint64_t delta_us)
{
    static const uint64_t edges[JITTER_BUCKETS - 1] = {
        1000, 2000, 4000, 8000, 12000, 20000, 40000,
    };
    for (unsigned i = 0; i < JITTER_BUCKETS - 1; i++)
        if (delta_us < edges[i]) return i;
    return JITTER_BUCKETS - 1;
}

static void write_trace_header(void)
{
    if (!frames.trace_fp || frames.trace_header_written) return;
    if (frames.refresh_mhz > 0)
        fprintf(frames.trace_fp, "# v=1 refresh_hz=%.3f\n", (double)frames.refresh_mhz / 1000.0);
    else
        fputs("# v=1 refresh_hz=null\n", frames.trace_fp);
    frames.trace_header_written = true;
}

static void reset_frame_baseline(bool pause_marker)
{
    if (pause_marker && frames.have_prev && frames.trace_fp &&
        frames.trace_samples < MAX_FRAME_TRACE_SAMPLES) {
        write_trace_header();
        fputs("P\n", frames.trace_fp);
    }
    frames.have_prev = false;
    frames.have_prev_dt = false;
}

static void record_frame_commit(void)
{
    if (frozen) return;
    uint64_t t = now_us();
    frames.total_commits++;
    if (frames.have_prev && t >= frames.prev_us) {
        uint64_t dt = t - frames.prev_us;
        frames.dt_buckets[dt_bucket(dt)]++;
        if (dt <= IDLE_GAP_US) {
            frames.active_frames++;
            frames.active_us += dt;
            if (frames.have_prev_dt) {
                uint64_t delta = dt > frames.prev_dt_us ? dt - frames.prev_dt_us : frames.prev_dt_us - dt;
                frames.jitter_buckets[jitter_bucket(delta)]++;
            }
            frames.prev_dt_us = dt;
            frames.have_prev_dt = true;
        } else {
            frames.idle_intervals++;
            frames.have_prev_dt = false;
        }
        if (frames.trace_fp && frames.trace_samples < MAX_FRAME_TRACE_SAMPLES) {
            write_trace_header();
            fprintf(frames.trace_fp, "%.2f\n", (double)dt / 1000.0);
            frames.trace_samples++;
        }
    }
    frames.prev_us = t;
    frames.have_prev = true;
}

static void emit_frame_summary(void)
{
    if (frames.total_commits == 0 || notify < 0) return;
    char hz[32];
    if (frames.refresh_mhz > 0)
        snprintf(hz, sizeof(hz), "%.3f", (double)frames.refresh_mhz / 1000.0);
    else
        strcpy(hz, "null");
    char buf[1024];
    int n = snprintf(
        buf, sizeof(buf),
        "P {\"v\":1,\"refresh_hz\":%s,\"total_commits\":%llu,\"active_frames\":%llu,"
        "\"idle_intervals\":%llu,\"active_ms\":%.2f,"
        "\"dt_buckets\":[%llu,%llu,%llu,%llu,%llu,%llu,%llu,%llu,%llu,%llu],"
        "\"jitter_buckets\":[%llu,%llu,%llu,%llu,%llu,%llu,%llu,%llu]}\n",
        hz,
        (unsigned long long)frames.total_commits,
        (unsigned long long)frames.active_frames,
        (unsigned long long)frames.idle_intervals,
        (double)frames.active_us / 1000.0,
        (unsigned long long)frames.dt_buckets[0], (unsigned long long)frames.dt_buckets[1],
        (unsigned long long)frames.dt_buckets[2], (unsigned long long)frames.dt_buckets[3],
        (unsigned long long)frames.dt_buckets[4], (unsigned long long)frames.dt_buckets[5],
        (unsigned long long)frames.dt_buckets[6], (unsigned long long)frames.dt_buckets[7],
        (unsigned long long)frames.dt_buckets[8], (unsigned long long)frames.dt_buckets[9],
        (unsigned long long)frames.jitter_buckets[0], (unsigned long long)frames.jitter_buckets[1],
        (unsigned long long)frames.jitter_buckets[2], (unsigned long long)frames.jitter_buckets[3],
        (unsigned long long)frames.jitter_buckets[4], (unsigned long long)frames.jitter_buckets[5],
        (unsigned long long)frames.jitter_buckets[6], (unsigned long long)frames.jitter_buckets[7]);
    if (n <= 0 || (size_t)n >= sizeof(buf)) return;
    size_t sent = 0;
    while (sent < (size_t)n) {
        ssize_t w = write(notify, buf + sent, (size_t)n - sent);
        if (w > 0) {
            sent += (size_t)w;
            continue;
        }
        if (w < 0 && errno == EINTR) continue;
        if (w < 0 && errno == EAGAIN) {
            struct pollfd p = {.fd = notify, .events = POLLOUT};
            if (poll(&p, 1, 200) > 0 && (p.revents & POLLOUT)) continue;
        }
        break;
    }
}

static struct object *find_wm_base(struct connection *c)
{
    for (unsigned i = 0; i < BUCKETS; i++)
        for (struct object *o = c->objects[i]; o; o = o->next)
            if (o->type == WM_BASE) return o;
    return NULL;
}

static bool has_ping(struct connection *c, uint32_t wm, uint32_t serial)
{
    for (struct ping *p = c->pings; p; p = p->next)
        if (p->wm == wm && p->serial == serial) return true;
    return false;
}

static void arm_teardown_ping(struct connection *c, uint64_t now)
{
    if (!c->had_toplevel || c->toplevels || c->teardown_pings >= MAX_TEARDOWN_PINGS ||
        !find_wm_base(c) || c->end[CLIENT].eof || c->end[SERVER].eof ||
        c->end[CLIENT].shutdown) {
        c->teardown_armed = false;
        return;
    }
    c->teardown_armed = true;
    c->teardown_at = now + TEARDOWN_PING_MS;
}

static uint32_t word(const uint8_t *p)
{
    uint32_t value;
    memcpy(&value, p, sizeof(value));
    return value;
}

static void set_word(uint8_t *p, uint32_t value)
{
    memcpy(p, &value, sizeof(value));
}

static int nonblocking(int fd)
{
    int flags = fcntl(fd, F_GETFL);
    return flags == -1 ? -1 : fcntl(fd, F_SETFL, flags | O_NONBLOCK);
}

static struct object *lookup(struct connection *c, uint32_t id)
{
    for (struct object *o = c->objects[id % BUCKETS]; o; o = o->next)
        if (o->id == id) return o;
    return NULL;
}

static struct object *create(struct connection *c, uint32_t id, enum iface type)
{
    if (!id || id >= 0xff000000u || c->count == MAX_OBJECTS || lookup(c, id))
        return NULL;
    struct object *o = calloc(1, sizeof(*o));
    if (o) {
        struct object **slot = &c->objects[id % BUCKETS];
        o->id = id;
        o->type = type;
        o->next = *slot;
        *slot = o;
        c->count++;
    }
    return o;
}

/* A client can retire the shell while a ping or its answer is in flight.
 * The server owns the numeric ID until delete_id and can then reissue it. */
static void retire_wm_base(struct connection *c, struct object *wm)
{
    for (struct ping **slot = &c->pings; *slot;) {
        struct ping *ping = *slot;
        if (ping->wm == wm->id) {
            *slot = ping->next;
            c->num_pings--;
            free(ping);
        } else {
            slot = &ping->next;
        }
    }
    wm->type = RETIRED_WM_BASE;
    if (c->teardown_armed && !find_wm_base(c)) c->teardown_armed = false;
}

static void remove_frame(struct connection *c, struct prepare_frame **slot,
                         struct prepare_frame *prev)
{
    struct prepare_frame *f = *slot;
    *slot = f->next;
    if (!*slot) c->frames_tail = prev;
    free(f);
    c->num_frames--;
}

static void cancel_buffer_releases(struct connection *c, uint32_t buf_id)
{
    if (!buf_id) return;
    for (unsigned i = 0; i < BUCKETS; i++)
        for (struct object *o = c->objects[i]; o; o = o->next)
            if (o->type == SURFACE && o->pending_buf == buf_id)
                o->pending_buf = 0;
    struct prepare_frame *prev = NULL;
    for (struct prepare_frame **slot = &c->frames; *slot;) {
        struct prepare_frame *f = *slot;
        if (f->buf_id == buf_id) {
            remove_frame(c, slot, prev);
        } else {
            prev = f;
            slot = &f->next;
        }
    }
}

static void abandon_surface_frames(struct connection *c, uint32_t surface_id)
{
    for (struct prepare_frame *f = c->frames; f; f = f->next) {
        if (f->surface_id != surface_id) continue;
        if (f->buf_id) {
            /* Surface destroyed with a committed buffer: release promptly. */
            f->due_at = 0;
        } else if (f->cb_id && !f->committed) {
            f->orphaned = true;
            f->due_at = 0;
        }
    }
}

static void clear_entered_output(struct connection *c, uint32_t output_id)
{
    for (unsigned i = 0; i < BUCKETS; i++)
        for (struct object *o = c->objects[i]; o; o = o->next)
            if (o->type == SURFACE && o->entered_output == output_id)
                o->entered_output = 0;
}

static uint32_t first_output(struct connection *c)
{
    for (unsigned i = 0; i < BUCKETS; i++)
        for (struct object *o = c->objects[i]; o; o = o->next)
            if (o->type == OUTPUT && !o->destroyed) return o->id;
    return 0;
}

static void forget(struct connection *c, uint32_t id)
{
    struct object **slot = &c->objects[id % BUCKETS];
    while (*slot) {
        struct object *o = *slot;
        if (o->id == id) {
            *slot = o->next;
            c->count--;
            if (o->type == WM_BASE) retire_wm_base(c, o);
            if (o->type == SURFACE) abandon_surface_frames(c, o->id);
            if (o->type == OUTPUT) clear_entered_output(c, o->id);
            if (o->type == TOPLEVEL && !o->destroyed) {
                o->destroyed = true;
                if (c->toplevels) c->toplevels--;
                if (!c->toplevels) {
                    reset_frame_baseline(false);
                    if (c->had_toplevel)
                        arm_teardown_ping(c, now_ms());
                }
            }
            if (o->output) {
                free(o->output->modes);
                free(o->output);
            }
            free(o->touch);
            free(o);
            return;
        }
        slot = &o->next;
    }
}

static void close_rights(int *fds, unsigned n)
{
    for (unsigned i = 0; i < n; ++i) close(fds[i]);
}

static void free_block(struct block *b)
{
    close_rights(b->fds, b->nfds);
    free(b);
}

/* FDs are a separate FIFO in Wayland. Attach them to the first forwarded
 * bytes available after receipt (potentially before their consuming message).
 * Start a fresh block for each new ancillary batch to preserve ordering.
 * Tagged wl_registry.global events also get dedicated blocks (without FDs)
 * so a matching global_remove can cancel them before any byte is sent. */
static bool enqueue_tagged(struct endpoint *e, const uint8_t *data, size_t size,
                           struct rights *rights, bool map,
                           uint64_t registry_generation, uint32_t global_name)
{
    unsigned n = rights ? rights->count : 0;
    struct block *b = e->last;
    if (!b || n || registry_generation || b->registry_generation ||
        b->capacity - b->used < size) {
        /* A descriptor batch or cancellable global needs its own boundary,
         * even on a tiny message. Charge the whole allocation and size such
         * dedicated blocks exactly. */
        size_t capacity = n || registry_generation || size > BLOCK_SIZE ? size : BLOCK_SIZE;
        size_t allocated = sizeof(*b) + n * sizeof(int) + capacity;
        if (allocated > MAX_QUEUE - e->allocated || n > MAX_QUEUED_FDS - e->queued_fds) {
            fprintf(stderr, "wlproxy: connection exceeded its pending Wayland data limit\n");
            return false;
        }
        b = malloc(allocated);
        if (!b) return false;
        *b = (struct block){
            .capacity = capacity,
            .allocated = allocated,
            .registry_generation = registry_generation,
            .global_name = global_name,
            .nfds = n,
        };
        b->data = (uint8_t *)(b->fds + n);
        if (n) {
            memcpy(b->fds, rights->fd, n * sizeof(int));
            rights->count = 0;
        }
        if (e->last) e->last->next = b;
        else e->first = b;
        e->last = b;
        e->allocated += b->allocated;
        e->queued_fds += n;
        if (registry_generation) e->queued_globals++;
    }
    memcpy(b->data + b->used, data, size);
    b->used += size;
    if (map && !b->map_offset) b->map_offset = b->used;
    return true;
}

static bool enqueue(struct endpoint *e, const uint8_t *data, size_t size,
                    struct rights *rights, bool map)
{
    return enqueue_tagged(e, data, size, rights, map, 0, 0);
}

/* Suppress a wl_registry.global_remove when its matching announcement is still
 * completely unsent in the client queue. Globals that already started flushing
 * (or were sent before freeze) are left alone so the client still sees remove.
 * Merge the following plain block back into the preceding one when it fits so
 * interleaved events between cancelled announcements cannot fragment MAX_QUEUE. */
static bool cancel_global(struct endpoint *e, uint64_t registry_generation, uint32_t name)
{
    if (!e->queued_globals) return false;
    struct block *prev = NULL;
    for (struct block *b = e->first; b; prev = b, b = b->next) {
        if (b->sent || b->registry_generation != registry_generation || b->global_name != name)
            continue;
        struct block *next = b->next;
        if (prev) prev->next = next;
        else e->first = next;
        if (!next) e->last = prev;
        e->allocated -= b->allocated;
        e->queued_globals--;
        free_block(b);
        if (prev && next && !prev->registry_generation && !next->registry_generation &&
            !prev->nfds && !next->nfds && !next->sent && !next->map_offset &&
            next->used <= prev->capacity - prev->used) {
            memcpy(prev->data + prev->used, next->data, next->used);
            prev->used += next->used;
            prev->next = next->next;
            if (!next->next) e->last = prev;
            e->allocated -= next->allocated;
            free_block(next);
        }
        return true;
    }
    return false;
}

/* One bounded send per poll iteration, so a busy connection cannot starve
 * another. Once the first byte is accepted, the kernel owns a copy of all
 * SCM_RIGHTS, even when the send wrote only a prefix of the block. */
static bool flush(struct endpoint *e)
{
    struct block *b = e->first;
    struct iovec iov = {b->data + b->sent, b->used - b->sent};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(MAX_RIGHTS * sizeof(int))]; } ancillary = {.bytes = {0}};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1};
    if (b->nfds) {
        msg.msg_control = ancillary.bytes;
        msg.msg_controllen = CMSG_SPACE(b->nfds * sizeof(int));
        struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
        hdr->cmsg_level = SOL_SOCKET;
        hdr->cmsg_type = SCM_RIGHTS;
        hdr->cmsg_len = CMSG_LEN(b->nfds * sizeof(int));
        memcpy(CMSG_DATA(hdr), b->fds, b->nfds * sizeof(int));
    }
    ssize_t n = sendmsg(e->fd, &msg, MSG_NOSIGNAL);
    if (n <= 0) return n < 0 && (errno == EAGAIN || errno == EINTR);
    e->queued_fds -= b->nfds;
    close_rights(b->fds, b->nfds);
    b->nfds = 0;
    b->sent += (size_t)n;
    if (!mapped && b->map_offset && b->sent >= b->map_offset) {
        ssize_t written;
        do { written = write(notify, "M\n", 2); } while (written < 0 && errno == EINTR);
        if (written != 2) return false;
        mapped = true;
    }
    if (b->sent == b->used) {
        e->allocated -= b->allocated;
        if (b->registry_generation) e->queued_globals--;
        e->first = b->next;
        if (!e->first) e->last = NULL;
        free_block(b);
    }
    return true;
}

/* Both registry.global and registry.bind start with the global name and
 * interface string. Only bind carries a trailing new_id. */
static const struct {
    const char *name;
    enum iface type;
    uint32_t version;
} globals[] = {
    {"wl_compositor", COMPOSITOR, 6}, {"xdg_wm_base", WM_BASE, 6},
    {"wl_seat", SEAT, 9}, {"wl_output", OUTPUT, 4},
    {"zwp_relative_pointer_manager_v1", RELATIVE_MANAGER, 1},
    {"wp_cursor_shape_manager_v1", CURSOR_MANAGER, 1},
    {"wp_fractional_scale_manager_v1", FRACTIONAL_MANAGER, 1},
    {"zxdg_output_manager_v1", XDG_OUTPUT_MANAGER, 3},
};

static bool registry_message(struct connection *c, uint8_t *p, size_t size, bool bind, bool *drop)
{
    size_t fixed = bind ? 24 : 20;
    if (size < fixed + 4) return false;
    uint32_t len = word(p + 12);
    if (!len || len > size - fixed || ((len + 3u) & ~3u) != size - fixed ||
        p[16 + len - 1] || memchr(p + 16, 0, len - 1))
        return false;
    const char *iface = (const char *)p + 16;
    if (prepare_mode && !bind &&
        (!strcmp(iface, "wp_linux_drm_syncobj_manager_v1") ||
         !strcmp(iface, "zwp_linux_explicit_synchronization_v1") ||
         !strcmp(iface, "wp_fifo_manager_v1") ||
         !strcmp(iface, "wp_commit_timing_manager_v1") ||
         !strcmp(iface, "wp_presentation"))) {
        *drop = true;
        return true;
    }
    uint8_t *version = p + size - (bind ? 8 : 4);
    for (size_t i = 0; i < sizeof(globals)/sizeof(globals[0]); i++) {
        if (strcmp(iface, globals[i].name)) continue;
        if ((app_id || hide_cursor || hide_scale || fullscreen || prepare_mode || cap_height > 0) &&
            word(version) > globals[i].version)
            set_word(version, globals[i].version);
        if (!bind) break;
        struct object *o = create(c, word(p + size - 4), globals[i].type);
        if (!o) return false;
        o->version = word(version);
        if ((hide_scale || cap_height > 0) && o->type == OUTPUT && o->version >= 2) {
            o->output = calloc(1, sizeof(*o->output));
            if (!o->output) return false;
            o->output->scale = o->output->sent_scale = 1;
        }
        break;
    }
    return true;
}

static bool emit(struct endpoint *to, uint32_t id, unsigned op, const uint32_t *args,
                 size_t n, struct rights *rights)
{
    uint32_t m[8] = {id, ((n + 2) * 4u << 16) | op};
    if (n > 6) return false;
    if (n) memcpy(m + 2, args, n * 4);
    return enqueue(to, (const uint8_t *)m, (n + 2) * 4, rights, false);
}

static bool send_app_id(struct endpoint *to, uint32_t id)
{
    uint8_t m[268] = {0};
    size_t len = strlen(app_id) + 1;
    size_t size = 12 + ((len + 3) & ~3u);
    if (size > sizeof(m)) return false;
    set_word(m, id);
    set_word(m + 4, (uint32_t)(size << 16) | 3);
    set_word(m + 8, len);
    memcpy(m + 12, app_id, len);
    return enqueue(to, m, size, NULL, false);
}

static bool cap_size_pair(int32_t w, int32_t h, int32_t *out_w, int32_t *out_h)
{
    if (cap_height > 0 && w > 0 && h > 0 && h > (int32_t)cap_height) {
        uint64_t sw = ((uint64_t)(uint32_t)w * cap_height + (uint32_t)h / 2) / (uint32_t)h;
        *out_w = sw > 0 ? (int32_t)sw : 1;
        *out_h = (int32_t)cap_height;
        return true;
    }
    *out_w = w;
    *out_h = h;
    return false;
}

static void cap_output_mode_dims(uint32_t *w, uint32_t *h, int32_t transform)
{
    if (!cap_height) return;
    int32_t iw = (int32_t)*w, ih = (int32_t)*h;
    if (iw <= 0 || ih <= 0) return;
    bool rotated = (transform & 1) != 0;
    if (rotated) {
        int32_t cw, ch;
        if (cap_size_pair(ih, iw, &cw, &ch)) {
            *w = (uint32_t)ch;
            *h = (uint32_t)cw;
        }
    } else {
        int32_t cw, ch;
        if (cap_size_pair(iw, ih, &cw, &ch)) {
            *w = (uint32_t)cw;
            *h = (uint32_t)ch;
        }
    }
}

static int32_t scale_int32_dir(int32_t v, int32_t num, int32_t den, int dir)
{
    /* dir: -1 = floor, 0 = round nearest, +1 = ceil */
    if (den <= 0 || num <= 0 || v == INT32_MAX || v == INT32_MIN) return v;
    int64_t p = (int64_t)v * (int64_t)num;
    int64_t q;
    if (dir < 0) {
        q = p >= 0 ? p / den : -((-p + den - 1) / den);
    } else if (dir > 0) {
        q = p >= 0 ? (p + den - 1) / den : -((-p) / den);
    } else {
        q = p >= 0 ? (p + den / 2) / den : (p - den / 2) / den;
    }
    if (q > INT32_MAX) q = INT32_MAX;
    if (q < INT32_MIN) q = INT32_MIN;
    return (int32_t)q;
}

static int32_t scale_int32(int32_t v, int32_t num, int32_t den, bool ceil_pos)
{
    return scale_int32_dir(v, num, den, ceil_pos ? 1 : 0);
}

static bool can_cap(const struct connection *c)
{
    return !prepare_mode && cap_height > 0 && (c->viewporter_global != 0 || c->viewporter_id != 0);
}

static uint32_t scale_fixed(uint32_t raw, int32_t num, int32_t den)
{
    if (den <= 0 || num <= 0) return raw;
    int64_t v = (int32_t)raw;
    int64_t scaled = v * (int64_t)num;
    if (scaled >= 0) scaled = (scaled + den / 2) / den;
    else scaled = (scaled - den / 2) / den;
    if (scaled > INT32_MAX) scaled = INT32_MAX;
    if (scaled < INT32_MIN) scaled = INT32_MIN;
    return (uint32_t)(int32_t)scaled;
}

static bool bind_viewporter(struct connection *c, uint32_t id)
{
    static const char iface[] = "wp_viewporter";
    uint32_t slen = (uint32_t)sizeof(iface);
    uint32_t pad = (slen + 3u) & ~3u;
    uint32_t size = 24u + pad;
    uint8_t m[64] = {0};
    if (size > sizeof(m)) return false;
    set_word(m, c->registry_id);
    set_word(m + 4, (size << 16) | 0u);
    set_word(m + 8, c->viewporter_global);
    set_word(m + 12, slen);
    memcpy(m + 16, iface, slen);
    set_word(m + 16 + pad, 1u); /* wp_viewporter version 1 */
    set_word(m + 20 + pad, id);
    if (!create(c, id, PROXY_VIEWPORTER)) return false;
    c->viewporter_id = id;
    return enqueue(&c->end[SERVER], m, size, NULL, false);
}

static bool sync_surface_viewport(struct connection *c, struct object *surface)
{
    if (!cap_height || !surface || !surface->toplevel) return true;
    if (surface->capped) {
        if (!c->viewporter_id && c->viewporter_global && c->registry_id && c->borrowed_count > 0) {
            uint32_t id = c->borrowed_ids[--c->borrowed_count];
            if (!bind_viewporter(c, id)) return false;
        }
        if (c->viewporter_id && !surface->viewport_id && c->borrowed_count > 0) {
            uint32_t vp_id = c->borrowed_ids[--c->borrowed_count];
            if (!create(c, vp_id, PROXY_VIEWPORT)) return false;
            if (!emit(&c->end[SERVER], c->viewporter_id, 1,
                      (uint32_t[]){vp_id, surface->id}, 2, NULL))
                return false;
            surface->viewport_id = vp_id;
            surface->vp_dirty = true;
        }
        if (surface->viewport_id && surface->vp_dirty) {
            if (!emit(&c->end[SERVER], surface->viewport_id, 2,
                      (uint32_t[]){(uint32_t)surface->real_w, (uint32_t)surface->real_h}, 2, NULL))
                return false;
            surface->vp_dirty = false;
            surface->vp_active = true;
        }
    } else if (surface->viewport_id && surface->vp_dirty) {
        if (!emit(&c->end[SERVER], surface->viewport_id, 2,
                  (uint32_t[]){(uint32_t)-1, (uint32_t)-1}, 2, NULL))
            return false;
        surface->vp_dirty = false;
        surface->vp_active = false;
    }
    return true;
}

static bool destroy_surface_viewport(struct connection *c, struct object *surface)
{
    if (!surface || !surface->viewport_id) return true;
    uint32_t vp_id = surface->viewport_id;
    surface->viewport_id = 0;
    surface->vp_dirty = false;
    surface->vp_active = false;
    return emit(&c->end[SERVER], vp_id, 0, NULL, 0, NULL);
}

static void touch_set(struct touch *t, int32_t tid, uint32_t surface)
{
    if (!t) return;
    int free_idx = -1;
    for (unsigned i = 0; i < MAX_TOUCH_POINTS; i++) {
        if (t->points[i].active && t->points[i].id == tid) {
            t->points[i].surface = surface;
            return;
        }
        if (!t->points[i].active && free_idx < 0) free_idx = (int)i;
    }
    if (free_idx >= 0) {
        t->points[free_idx] = (struct touch_point){.active = true, .id = tid, .surface = surface};
    }
}

static uint32_t touch_find(struct touch *t, int32_t tid)
{
    if (!t) return 0;
    for (unsigned i = 0; i < MAX_TOUCH_POINTS; i++)
        if (t->points[i].active && t->points[i].id == tid)
            return t->points[i].surface;
    return 0;
}

static void touch_clear_id(struct touch *t, int32_t tid)
{
    if (!t) return;
    for (unsigned i = 0; i < MAX_TOUCH_POINTS; i++)
        if (t->points[i].active && t->points[i].id == tid)
            t->points[i].active = false;
}

static void touch_clear_all(struct touch *t)
{
    if (!t) return;
    memset(t->points, 0, sizeof(t->points));
}

/* wl_output may announce modes before scale. Keep the physical modes across
 * done events so a later scale-only change also updates the visible size. */
static bool output_event(struct connection *c, struct object *o, unsigned op, const uint8_t *p, size_t size,
                         struct endpoint *to, struct rights *rights)
{
    struct output *out = o->output;
    if (op == 0) { /* geometry: last word is wl_output_transform */
        if (size < 36) return false;
        out->transform = (int32_t)word(p + size - 4);
        return enqueue(to, p, size, rights, false);
    }
    if (op == 1) {
        if (size != 24) return false;
        if (!out->fresh_modes) out->count = 0;
        if (out->count == out->capacity) {
            size_t capacity = out->capacity ? out->capacity * 2 : 4;
            if (capacity > 1024) return false;
            void *modes = realloc(out->modes, capacity * sizeof(*out->modes));
            if (!modes) return false;
            out->modes = modes;
            out->capacity = capacity;
        }
        memcpy(out->modes[out->count++], p + 8, sizeof(*out->modes));
        out->fresh_modes = true;
        return true;
    }
    if (op == 3) {
        if (size != 12) return false;
        int32_t scale = (int32_t)word(p + 8);
        out->scale = scale > 1 ? (uint32_t)scale : 1;
        out->fresh_scale = true;
        return true;
    }
    if (size != 8) return false; /* done */
    if (out->fresh_modes || (hide_scale && out->sent_scale != out->scale)) {
        for (size_t i = 0; i < out->count; i++) {
            uint32_t m[4];
            memcpy(m, out->modes[i], sizeof(m));
            if (hide_scale) {
                m[1] /= out->scale;
                m[2] /= out->scale;
            }
            if (can_cap(c))
                cap_output_mode_dims(&m[1], &m[2], out->transform);
            if (!emit(to, o->id, 1, m, 4, rights)) return false;
        }
    }
    if (out->fresh_scale) {
        uint32_t s = hide_scale ? 1u : out->scale;
        if (!emit(to, o->id, 3, &s, 1, rights)) return false;
    }
    out->sent_scale = out->scale;
    out->fresh_modes = out->fresh_scale = false;
    return enqueue(to, p, size, rights, false);
}

/* Handle the race where a ping was already on its way to the game when
 * freeze arrived. Reply once on its behalf and consume its delayed pong. */
static bool answer(struct connection *c, uint32_t wm, uint32_t serial)
{
    return emit(&c->end[SERVER], wm, 3, &serial, 1, NULL);
}

static void disconnect(unsigned index);

static void freeze_clients(void)
{
    frozen = true;
    reset_frame_baseline(true);
    for (unsigned i = 0; i < MAX_CLIENTS; i++) {
        struct connection *c = clients[i];
        if (!c) continue;
        for (struct ping *p = c->pings; p; p = p->next) {
            if (!p->answered && !answer(c, p->wm, p->serial)) {
                disconnect(i);
                break;
            }
            p->answered = true;
        }
    }
}

static bool consume_pong(struct connection *c, uint32_t wm, uint32_t serial)
{
    struct ping **slot = &c->pings;
    while (*slot) {
        struct ping *p = *slot;
        if (p->wm == wm && p->serial == serial) {
            bool answered = p->answered;
            *slot = p->next;
            free(p);
            c->num_pings--;
            return answered;
        }
        slot = &p->next;
    }
    return true; /* No live ping with this serial on this object. */
}

static struct prepare_frame *find_frame(struct connection *c, uint32_t cb_id)
{
    for (struct prepare_frame *f = c->frames; f; f = f->next)
        if (f->cb_id == cb_id) return f;
    return NULL;
}

static bool add_prepare_frame(struct connection *c, uint32_t surface_id, uint32_t cb_id,
                              uint32_t buf_id, bool committed, uint64_t due_at)
{
    if (c->num_frames >= MAX_PREPARE_FRAMES) return false;
    struct prepare_frame *f = calloc(1, sizeof(*f));
    if (!f) return false;
    *f = (struct prepare_frame){
        .cb_id = cb_id,
        .surface_id = surface_id,
        .buf_id = buf_id,
        .due_at = due_at,
        .committed = committed,
        .server_done = cb_id == 0,
        .server_deleted = cb_id == 0,
    };
    if (c->frames_tail) c->frames_tail->next = f;
    else c->frames = f;
    c->frames_tail = f;
    c->num_frames++;
    return true;
}

static bool filter_toplevel_configure(uint8_t *p, size_t size, struct endpoint *to,
                                      struct rights *rights)
{
    /* xdg_toplevel.configure(int width, int height, array states): strip SUSPENDED (9). */
    if (size < 20) return false;
    uint32_t arr_len = word(p + 16);
    if (arr_len % 4 != 0 || arr_len > size - 20u || 20u + arr_len != size) return false;
    uint8_t out[256];
    if (size > sizeof(out)) return enqueue(to, p, size, rights, false);
    memcpy(out, p, 16);
    uint32_t new_len = 0;
    for (uint32_t off = 0; off < arr_len; off += 4) {
        uint32_t st = word(p + 20 + off);
        if (st == 9u) continue; /* XDG_TOPLEVEL_STATE_SUSPENDED */
        set_word(out + 20 + new_len, st);
        new_len += 4;
    }
    size_t new_size = 20u + new_len;
    set_word(out + 4, (uint32_t)(new_size << 16) | (word(p + 4) & 0xffffu));
    set_word(out + 16, new_len);
    return enqueue(to, out, new_size, rights, false);
}

static bool message(struct connection *c, int from, uint8_t *p, size_t size,
                    bool *client_activity)
{
    struct endpoint *to = &c->end[1 - from];
    struct object *o = lookup(c, word(p));
    unsigned op = word(p + 4) & 0xffff;
    enum iface type = o ? o->type : OTHER;
    struct rights *rights = &c->end[from].rights;
    bool map = false;
    if (from == SERVER && mapped && !frozen &&
        ((type == KEYBOARD && op == 3 && size == 24 &&  /* key, but not KEY_POWER: */
          word(p + 16) != 116) ||                    /* the launcher reads that itself */
         (type == POINTER && op >= 2 && op <= 4) ||  /* motion, button, axis */
         (type == RELATIVE_POINTER && op == 0) ||    /* motion with a captured mouse */
         (type == TOUCH && op <= 2)))                /* down, up, motion */
        notify_activity();
    if (from == CLIENT) {
        if (!((type == WM_BASE || type == RETIRED_WM_BASE) && op == 3))
            *client_activity = true;
        if (prepare_mode && type == OTHER && op == 0 && size == 8)
            cancel_buffer_releases(c, word(p));
        if (type == DISPLAY && op == 1) {
            if (size != 12) return false;
            struct object *reg = create(c, word(p + 8), REGISTRY);
            if (!reg) return false;
            reg->registry_generation = ++c->next_registry;
            if (!c->registry_id) c->registry_id = reg->id;
        } else if (type == REGISTRY && op == 0) {
            bool drop = false;
            if (!registry_message(c, p, size, true, &drop)) return false;
        } else if (type == COMPOSITOR && op == 0) {
            if (size != 12 || !create(c, word(p + 8), SURFACE)) return false;
        } else if (type == WM_BASE && op == 0) {
            retire_wm_base(c, o);
        } else if (type == RETIRED_WM_BASE && op == 3) {
            return true;
        } else if (type == WM_BASE && op == 2) {
            if (size != 16) return false;
            struct object *xdg = create(c, word(p + 8), XDG_SURFACE);
            if (!xdg) return false;
            xdg->surface = word(p + 12);
        } else if (type == XDG_SURFACE && op == 1) {
            if (size != 12) return false;
            struct object *top = create(c, word(p + 8), TOPLEVEL);
            struct object *surface = lookup(c, o->surface);
            if (!top || !surface || surface->type != SURFACE) return false;
            surface->toplevel = top->id;
            top->surface = surface->id;
            c->toplevels++;
            c->had_toplevel = true;
            c->teardown_armed = false;
            c->teardown_pings = 0;
            if (app_id)
                return enqueue(to, p, size, rights, false) && send_app_id(to, top->id);
        } else if (type == XDG_SURFACE && op == 3 && cap_height > 0) {
            if (size != 24) return false;
            struct object *surface = lookup(c, o->surface);
            if (surface && surface->type == SURFACE && surface->capped) {
                int32_t x = (int32_t)word(p + 8), y = (int32_t)word(p + 12);
                int32_t w = (int32_t)word(p + 16), h = (int32_t)word(p + 20);
                set_word(p + 8, (uint32_t)scale_int32(x, surface->real_w, surface->cap_w, false));
                set_word(p + 12, (uint32_t)scale_int32(y, surface->real_h, surface->cap_h, false));
                set_word(p + 16, (uint32_t)scale_int32(w, surface->real_w, surface->cap_w, false));
                set_word(p + 20, (uint32_t)scale_int32(h, surface->real_h, surface->cap_h, false));
            }
        } else if (type == TOPLEVEL && op == 0) {
            if (size != 8) return false;
            struct object *surface = lookup(c, o->surface);
            if (surface && surface->toplevel == o->id) {
                if (!destroy_surface_viewport(c, surface)) return false;
                surface->toplevel = 0;
                surface->capped = false;
            }
            if (!o->destroyed) {
                o->destroyed = true;
                if (c->toplevels) c->toplevels--;
                if (!c->toplevels) reset_frame_baseline(false);
            }
        } else if (type == TOPLEVEL && op == 3 && app_id) {
            return true; /* the forced app ID was sent on creation */
        } else if (type == TOPLEVEL && (op == 7 || op == 8) && cap_height > 0) {
            if (size != 16) return false;
            struct object *surface = lookup(c, o->surface);
            if (surface && surface->type == SURFACE && surface->capped) {
                int32_t w = (int32_t)word(p + 8), h = (int32_t)word(p + 12);
                if (w > 0) set_word(p + 8, (uint32_t)scale_int32(w, surface->real_w, surface->cap_w, false));
                if (h > 0) set_word(p + 12, (uint32_t)scale_int32(h, surface->real_h, surface->cap_h, false));
            }
        } else if (type == TOPLEVEL && op == 11) {
            o->fullscreen = true;
        } else if (type == TOPLEVEL && op == 12 && fullscreen) {
            return true;
        } else if (type == OUTPUT && op == 0) {
            if (size != 8) return false;
            o->destroyed = true;
            clear_entered_output(c, o->id);
        } else if (type == WM_BASE && op == 3) {
            if (size != 12) return false;
            if (consume_pong(c, o->id, word(p + 8))) return true;
        } else if (type == SEAT && op == 0) {
            if (size != 12) return false;
            struct object *pointer = create(c, word(p + 8), POINTER);
            if (!pointer) return false;
            pointer->pointer_generation = ++c->next_pointer;
        } else if (type == SEAT && op == 1) {
            if (size != 12 || !create(c, word(p + 8), KEYBOARD)) return false;
        } else if (type == SEAT && op == 2) {
            if (size != 12) return false;
            struct object *touch = create(c, word(p + 8), TOUCH);
            if (!touch) return false;
            touch->touch = calloc(1, sizeof(*touch->touch));
            if (!touch->touch) return false;
        } else if (type == POINTER && op == 1) {
            o->pointer_generation = 0;
            o->focus_surface = 0;
        } else if (type == TOUCH && op == 0) {
            touch_clear_all(o->touch);
        } else if (type == RELATIVE_MANAGER && op == 1) {
            if (size != 16 || !create(c, word(p + 8), RELATIVE_POINTER)) return false;
        } else if (type == POINTER && op == 0 && hide_cursor) {
            if (size != 24) return false;
            memset(p + 12, 0, 12); /* NULL surface, zero hotspot */
        } else if (type == CURSOR_MANAGER && (op == 1 || op == 2)) {
            if (size != 16) return false;
            struct object *dev = create(c, word(p + 8), CURSOR_DEVICE);
            if (!dev) return false;
            if (op == 1) {
                struct object *pointer = lookup(c, word(p + 12));
                if (!pointer || pointer->type != POINTER) return false;
                dev->pointer = pointer->id;
                dev->pointer_generation = pointer->pointer_generation;
            }
        } else if (type == CURSOR_DEVICE && op == 1 && hide_cursor) {
            if (size != 16) return false;
            struct object *pointer = lookup(c, o->pointer);
            if (!pointer || !pointer->pointer_generation ||
                pointer->pointer_generation != o->pointer_generation) return true;
            return emit(to, o->pointer, 0, (uint32_t[]){word(p + 8), 0, 0, 0}, 4, rights);
        } else if (type == FRACTIONAL_MANAGER && op == 1) {
            if (size != 16 || !create(c, word(p + 8), FRACTIONAL)) return false;
        } else if (type == XDG_OUTPUT_MANAGER && op == 1) {
            if (size != 16 || !create(c, word(p + 8), XDG_OUTPUT)) return false;
        } else if (type == SURFACE && op == 0) {
            if (size != 8) return false;
            if (prepare_mode) {
                o->attached = false;
                o->pending_buf = 0;
                abandon_surface_frames(c, o->id);
            }
            if (!destroy_surface_viewport(c, o)) return false;
        } else if (type == SURFACE && op == 1) {
            if (size != 20) return false;
            uint32_t buf = word(p + 8);
            o->attached = buf != 0;
            if (prepare_mode) {
                /* Keep the toplevel unmapped on labwc (zero focus theft, zero
                 * occlusion) while releasing the client's buffer on commit. */
                o->pending_buf = buf;
                return true;
            }
        } else if (type == SURFACE && (op == 2 || op == 9) && prepare_mode) {
            /* Drop wl_surface.damage / damage_buffer for suppressed attaches. */
            if (size != 24) return false;
            return true;
        } else if (type == SURFACE && op == 2 && can_cap(c) && o->toplevel && o->capped) {
            if (size != 24) return false;
            int32_t x = (int32_t)word(p + 8), y = (int32_t)word(p + 12);
            int32_t w = (int32_t)word(p + 16), h = (int32_t)word(p + 20);
            int32_t sx0 = scale_int32_dir(x, o->real_w, o->cap_w, -1);
            int32_t sy0 = scale_int32_dir(y, o->real_h, o->cap_h, -1);
            int32_t sw = w;
            int32_t sh = h;
            if (w > 0 && w < INT32_MAX && (int64_t)x + (int64_t)w <= INT32_MAX) {
                int32_t sx1 = scale_int32_dir(x + w, o->real_w, o->cap_w, 1);
                sw = sx1 > sx0 ? sx1 - sx0 : 1;
            }
            if (h > 0 && h < INT32_MAX && (int64_t)y + (int64_t)h <= INT32_MAX) {
                int32_t sy1 = scale_int32_dir(y + h, o->real_h, o->cap_h, 1);
                sh = sy1 > sy0 ? sy1 - sy0 : 1;
            }
            set_word(p + 8, (uint32_t)sx0);
            set_word(p + 12, (uint32_t)sy0);
            set_word(p + 16, (uint32_t)sw);
            set_word(p + 20, (uint32_t)sh);
        } else if (type == SURFACE && op == 3 && prepare_mode) {
            /* Rewrite wl_surface.frame(cb) -> wl_display.sync(cb) so labwc
             * allocates cb sequentially in its wl_map (no ID gap) while we
             * control when wl_callback.done + delete_id are delivered back. */
            if (size != 12) return false;
            uint32_t cb = word(p + 8);
            if (!create(c, cb, FRAME_CB)) return false;
            if (!add_prepare_frame(c, o->id, cb, 0, false, 0)) return false;
            return emit(to, 1, 0, &cb, 1, rights);
        } else if (type == SURFACE && op == 5 && can_cap(c) && o->toplevel && o->capped) {
            if (size != 12) return false;
            /* Clear custom input_region (leave opaque_region untouched for occlusion) so
             * a capped 720p region never clips pointer/touch hits across the 1080p surface. */
            set_word(p + 8, 0u);
        } else if (type == SURFACE && op == 6) {
            if (size != 8) return false;
            if (fullscreen && o->toplevel) {
                struct object *top = lookup(c, o->toplevel);
                if (!top || top->type != TOPLEVEL) return false;
                if (!top->fullscreen) {
                    if (!emit(to, top->id, 11, (uint32_t[]){0}, 1, rights)) return false;
                    top->fullscreen = true;
                }
            }
            if (prepare_mode) {
                if (o->toplevel && !o->entered_output) {
                    uint32_t out_id = first_output(c);
                    if (out_id) {
                        if (!emit(&c->end[CLIENT], o->id, 0, &out_id, 1, NULL)) return false;
                        o->entered_output = out_id;
                    }
                }
                uint64_t due = now_ms() + PREPARE_FRAME_MS;
                for (struct prepare_frame *f = c->frames; f; f = f->next) {
                    if (f->surface_id == o->id && !f->committed && !f->orphaned) {
                        f->committed = true;
                        f->due_at = due;
                    }
                }
                if (o->attached) {
                    if (o->pending_buf &&
                        !add_prepare_frame(c, o->id, 0, o->pending_buf, true, due))
                        return false;
                    o->pending_buf = 0;
                    o->attached = false;
                    /* Drop buffer-carrying commit upstream so the toplevel
                     * stays unmapped on labwc. */
                    return true;
                }
            } else if (!sync_surface_viewport(c, o)) {
                return false;
            }
            if (o->attached && o->toplevel) record_frame_commit();
            map = !mapped && o->attached && o->toplevel;
            o->attached = false;
        }
    } else if (type == DISPLAY && op == 1) {
        if (size != 12) return false;
        uint32_t del_id = word(p + 8);
        if (prepare_mode) {
            cancel_buffer_releases(c, del_id);
            struct prepare_frame *f = find_frame(c, del_id);
            if (f) {
                f->server_deleted = true;
                /* Keep del_id in c->objects until delete_id is sent to client
                 * so a misbehaving client cannot reuse the ID early. */
                return true;
            }
            forget(c, del_id);
        } else {
            struct object *del_obj = lookup(c, del_id);
            enum iface del_type = del_obj ? del_obj->type : OTHER;
            forget(c, del_id);
            if (del_type == PROXY_VIEWPORTER) {
                if (c->viewporter_id == del_id) c->viewporter_id = 0;
                return true;
            }
            if (del_type == PROXY_VIEWPORT) {
                if (c->borrowed_count < BORROWED_ID_CAP) {
                    c->borrowed_ids[c->borrowed_count++] = del_id;
                    return true;
                }
                return enqueue(to, p, size, rights, false);
            }
            if (cap_height > 0 && del_id > 0 && del_id < 0xff000000u) {
                if (!c->viewporter_id && c->viewporter_global && c->registry_id) {
                    if (!bind_viewporter(c, del_id)) return false;
                    return true;
                }
                if (c->borrowed_count < BORROWED_ID_CAP) {
                    c->borrowed_ids[c->borrowed_count++] = del_id;
                    return true;
                }
            }
        }
    } else if (type == FRAME_CB && op == 0 && prepare_mode) {
        if (size != 12) return false;
        struct prepare_frame *f = find_frame(c, o->id);
        if (f) {
            f->server_done = true;
            return true; /* delivered after commit + timer */
        }
    } else if (type == TOPLEVEL && op == 0 && prepare_mode) {
        return filter_toplevel_configure(p, size, to, rights);
    } else if (type == REGISTRY && op == 0) {
        bool drop = false;
        if (!registry_message(c, p, size, false, &drop)) return false;
        if (drop) return true;
        if (!prepare_mode && cap_height > 0 && !strcmp((const char *)p + 16, "wp_viewporter")) {
            c->viewporter_global = word(p + 8);
            if (!c->viewporter_id && c->registry_id && c->borrowed_count > 0) {
                uint32_t id = c->borrowed_ids[--c->borrowed_count];
                if (!bind_viewporter(c, id)) return false;
            }
            return true; /* hide wp_viewporter from clients when proxy owns viewport scaling */
        }
        return enqueue_tagged(to, p, size, NULL, false,
                              o->registry_generation, word(p + 8));
    } else if (type == REGISTRY && op == 1) {
        if (size != 12) return false;
        uint32_t gname = word(p + 8);
        if (cap_height > 0 && c->viewporter_global && gname == c->viewporter_global) {
            return true; /* hidden on every registry, so hide its global_remove everywhere */
        }
        if (cancel_global(to, o->registry_generation, gname))
            return true;
    } else if (type == OUTPUT && op == 0 && !o->output && size >= 36) {
        o->output_transform = (int32_t)word(p + size - 4);
    } else if (type == OUTPUT && op == 1 && size == 24) {
        uint32_t flags = word(p + 8);
        int32_t refresh = (int32_t)word(p + 20);
        if ((flags & 1u) && refresh > 0)
            frames.refresh_mhz = (uint32_t)refresh;
        if (o->output) return output_event(c, o, op, p, size, to, rights);
        if (can_cap(c)) {
            uint32_t w = word(p + 12), h = word(p + 16);
            cap_output_mode_dims(&w, &h, o->output_transform);
            set_word(p + 12, w);
            set_word(p + 16, h);
        }
    } else if (type == OUTPUT && o->output && (op == 0 || op == 1 || op == 2 || op == 3)) {
        return output_event(c, o, op, p, size, to, rights);
    } else if (type == XDG_OUTPUT && op == 1 && can_cap(c)) {
        if (size != 16) return false;
        int32_t rw = (int32_t)word(p + 8), rh = (int32_t)word(p + 12);
        int32_t cw, ch;
        if (cap_size_pair(rw, rh, &cw, &ch)) {
            set_word(p + 8, (uint32_t)cw);
            set_word(p + 12, (uint32_t)ch);
        }
    } else if (type == TOPLEVEL && op == 0 && can_cap(c)) {
        if (size < 20) return false;
        int32_t rw = (int32_t)word(p + 8), rh = (int32_t)word(p + 12);
        struct object *surface = lookup(c, o->surface);
        if (rw > 0 && rh > 0) {
            int32_t cw, ch;
            bool capped = cap_size_pair(rw, rh, &cw, &ch);
            if (surface && surface->type == SURFACE) {
                if (surface->capped != capped || surface->real_w != rw || surface->real_h != rh)
                    surface->vp_dirty = true;
                surface->capped = capped;
                surface->real_w = rw;
                surface->real_h = rh;
                surface->cap_w = cw;
                surface->cap_h = ch;
            }
            if (capped) {
                set_word(p + 8, (uint32_t)cw);
                set_word(p + 12, (uint32_t)ch);
            }
        }
    } else if (type == TOPLEVEL && op == 2 && can_cap(c)) {
        /* xdg_toplevel.configure_bounds is event op 2; wm_capabilities is op 3. */
        if (size != 16) return false;
        int32_t rw = (int32_t)word(p + 8), rh = (int32_t)word(p + 12);
        int32_t cw, ch;
        if (cap_size_pair(rw, rh, &cw, &ch)) {
            set_word(p + 8, (uint32_t)cw);
            set_word(p + 12, (uint32_t)ch);
        }
    } else if (type == POINTER && op == 0 && size == 24) {
        o->focus_surface = word(p + 12);
        if (cap_height > 0) {
            struct object *surface = lookup(c, o->focus_surface);
            if (surface && surface->type == SURFACE && surface->vp_active) {
                set_word(p + 16, scale_fixed(word(p + 16), surface->cap_w, surface->real_w));
                set_word(p + 20, scale_fixed(word(p + 20), surface->cap_h, surface->real_h));
            }
        }
    } else if (type == POINTER && op == 1 && size == 16) {
        o->focus_surface = 0;
    } else if (type == POINTER && op == 2 && size == 20 && cap_height > 0) {
        struct object *surface = lookup(c, o->focus_surface);
        if (surface && surface->type == SURFACE && surface->vp_active) {
            set_word(p + 12, scale_fixed(word(p + 12), surface->cap_w, surface->real_w));
            set_word(p + 16, scale_fixed(word(p + 16), surface->cap_h, surface->real_h));
        }
    } else if (type == TOUCH && op == 0 && size == 32) {
        uint32_t sid = word(p + 16);
        int32_t tid = (int32_t)word(p + 20);
        touch_set(o->touch, tid, sid);
        if (cap_height > 0) {
            struct object *surface = lookup(c, sid);
            if (surface && surface->type == SURFACE && surface->vp_active) {
                set_word(p + 24, scale_fixed(word(p + 24), surface->cap_w, surface->real_w));
                set_word(p + 28, scale_fixed(word(p + 28), surface->cap_h, surface->real_h));
            }
        }
    } else if (type == TOUCH && op == 1 && size == 20) {
        touch_clear_id(o->touch, (int32_t)word(p + 16));
    } else if (type == TOUCH && op == 2 && size == 24 && cap_height > 0) {
        uint32_t sid = touch_find(o->touch, (int32_t)word(p + 12));
        struct object *surface = lookup(c, sid);
        if (surface && surface->type == SURFACE && surface->vp_active) {
            set_word(p + 16, scale_fixed(word(p + 16), surface->cap_w, surface->real_w));
            set_word(p + 20, scale_fixed(word(p + 20), surface->cap_h, surface->real_h));
        }
    } else if (type == TOUCH && op == 4 && size == 8) {
        touch_clear_all(o->touch);
    } else if (type == TOUCH && op == 5 && size == 20 && cap_height > 0) {
        uint32_t sid = touch_find(o->touch, (int32_t)word(p + 8));
        struct object *surface = lookup(c, sid);
        if (surface && surface->type == SURFACE && surface->vp_active) {
            set_word(p + 12, scale_fixed(word(p + 12), surface->cap_w, surface->real_w));
            set_word(p + 16, scale_fixed(word(p + 16), surface->cap_h, surface->real_h));
        }
    } else if (hide_scale && ((type == SURFACE && op == 2) || (type == FRACTIONAL && op == 0))) {
        if (size != 12) return false;
        set_word(p + 8, type == SURFACE ? 1 : 120);
    } else if (type == RETIRED_WM_BASE && op == 0) {
        return true; /* The server sent this ping before processing destroy. */
    } else if (type == WM_BASE && op == 0) {
        if (size != 12) return false;
        uint32_t serial = word(p + 8);
        if (frozen) return answer(c, o->id, serial);
        if (c->num_pings >= 256) return false;
        struct ping *ping = malloc(sizeof(*ping));
        if (!ping) return false;
        *ping = (struct ping){.next = c->pings, .wm = o->id, .serial = serial};
        c->pings = ping;
        c->num_pings++;
    }
    return enqueue(to, p, size, rights, map);
}

static bool receive_messages(struct connection *c, int from)
{
    struct endpoint *e = &c->end[from];
    struct iovec iov = {e->input + e->buffered, sizeof(e->input) - e->buffered};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(MAX_RIGHTS * sizeof(int))]; } ancillary = {.bytes = {0}};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1,
                         .msg_control = ancillary.bytes, .msg_controllen = sizeof(ancillary.bytes)};
    ssize_t n = recvmsg(e->fd, &msg, MSG_CMSG_CLOEXEC);
    if (n < 0) return errno == EAGAIN || errno == EINTR;
    if (!n) {
        e->eof = true;
        return !e->buffered && !e->rights.count;
    }
    bool valid = !(msg.msg_flags & MSG_CTRUNC);
    for (struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg); hdr; hdr = CMSG_NXTHDR(&msg, hdr)) {
        if (hdr->cmsg_type != SCM_RIGHTS || hdr->cmsg_level != SOL_SOCKET) continue;
        size_t count = (hdr->cmsg_len - CMSG_LEN(0)) / sizeof(int);
        if (count > MAX_RIGHTS - e->rights.count) {
            close_rights((int *)CMSG_DATA(hdr), count);
            valid = false;
        } else {
            memcpy(e->rights.fd + e->rights.count, CMSG_DATA(hdr), count * sizeof(int));
            e->rights.count += count;
        }
    }
    if (!valid) return false;
    e->buffered += n;
    size_t pos = 0;
    bool client_activity = false;
    while (e->buffered - pos >= 8) {
        uint8_t *p = e->input + pos;
        size_t size = word(p + 4) >> 16;
        if (size < 8 || size % 4) return false;
        if (size > e->buffered - pos) break;
        if (!message(c, from, p, size, &client_activity)) return false;
        pos += size;
    }
    e->buffered -= pos;
    memmove(e->input, e->input + pos, e->buffered);
    if (pos && c->had_toplevel && !c->toplevels &&
        ((from == SERVER && c->teardown_armed) || (from == CLIENT && client_activity)))
        arm_teardown_ping(c, now_ms());
    return true;
}

/* Godot's WaylandThread::destroy() (upstream godot#123059 / PR #123946) joins
 * its event thread while that thread can remain blocked in poll(wl_fd, -1)
 * after losing a wl_display_roundtrip race. Sending a synthetic xdg_wm_base
 * ping once a previously mapped client has destroyed all toplevels and gone
 * quiet wakes that poll without forwarding any resulting pong upstream.
 * Real non-pong client traffic can re-arm up to MAX_TEARDOWN_PINGS times per
 * windowless cycle in case slow shutdown work pauses >200 ms before the
 * final roundtrip. */
static int service_teardown_pings(void)
{
    if (frozen) return -1;
    uint64_t now = 0;
    int timeout = -1;
    for (unsigned i = 0; i < MAX_CLIENTS; i++) {
        struct connection *c = clients[i];
        if (!c || !c->teardown_armed) continue;
        if (!now) now = now_ms();
        struct object *wm = find_wm_base(c);
        if (!wm || c->end[CLIENT].eof || c->end[SERVER].eof || c->end[CLIENT].shutdown) {
            c->teardown_armed = false;
            continue;
        }
        if (now >= c->teardown_at) {
            uint32_t serial = SYNTHETIC_PING_BASE + ++c->synthetic_ping;
            while (has_ping(c, wm->id, serial)) serial++;
            c->teardown_armed = false;
            c->teardown_pings++;
            if (!emit(&c->end[CLIENT], wm->id, 0, &serial, 1, NULL))
                disconnect(i);
            continue;
        }
        uint64_t rem = c->teardown_at - now;
        int wait = rem > (uint64_t)INT_MAX ? INT_MAX : (int)rem;
        if (timeout < 0 || wait < timeout) timeout = wait;
    }
    return timeout;
}

static void thaw_clients(void)
{
    frozen = false;
    reset_frame_baseline(false);
    uint64_t now = 0;
    for (unsigned i = 0; i < MAX_CLIENTS; i++) {
        struct connection *c = clients[i];
        if (!c || !c->teardown_armed) continue;
        if (!now) now = now_ms();
        arm_teardown_ping(c, now);
    }
}

static int service_prepare_frames(void)
{
    if (!prepare_mode || frozen) return -1;
    uint64_t now = 0;
    int timeout = -1;
    for (unsigned i = 0; i < MAX_CLIENTS; i++) {
        struct connection *c = clients[i];
        if (!c || !c->frames) continue;
        if (c->end[CLIENT].eof || c->end[CLIENT].shutdown) {
            while (c->frames) {
                if (c->frames->cb_id) forget(c, c->frames->cb_id);
                remove_frame(c, &c->frames, NULL);
            }
            continue;
        }
        if (!now) now = now_ms();
        /* Emit due wl_buffer.release events (pass 0) before wl_callback.done
         * (pass 1), each in FIFO order, so frame listeners always see their
         * committed buffer already released. */
        bool alive = true;
        for (int pass = 0; pass < 2 && alive; pass++) {
            struct prepare_frame *prev = NULL;
            for (struct prepare_frame **slot = &c->frames; *slot;) {
                struct prepare_frame *f = *slot;
                bool is_buf = f->buf_id != 0;
                if (is_buf != (pass == 0) ||
                    (!f->committed && !f->orphaned) || !f->server_done || !f->server_deleted) {
                    prev = f;
                    slot = &f->next;
                    continue;
                }
                if (f->orphaned || now >= f->due_at) {
                    bool ok = true;
                    uint32_t cb_id = f->cb_id;
                    if (is_buf)
                        ok = emit(&c->end[CLIENT], f->buf_id, 0, NULL, 0, NULL);
                    else if (f->orphaned)
                        ok = emit(&c->end[CLIENT], 1, 1, &cb_id, 1, NULL);
                    else {
                        uint32_t ts = (uint32_t)now;
                        ok = emit(&c->end[CLIENT], cb_id, 0, &ts, 1, NULL) &&
                             emit(&c->end[CLIENT], 1, 1, &cb_id, 1, NULL);
                    }
                    if (cb_id) forget(c, cb_id);
                    remove_frame(c, slot, prev);
                    if (!ok) {
                        disconnect(i);
                        alive = false;
                        break;
                    }
                    continue;
                }
                uint64_t rem = f->due_at - now;
                int wait = rem > (uint64_t)INT_MAX ? INT_MAX : (int)rem;
                if (timeout < 0 || wait < timeout) timeout = wait;
                prev = f;
                slot = &f->next;
            }
        }
    }
    return timeout;
}

static void disconnect(unsigned index)
{
    struct connection *c = clients[index];
    c->had_toplevel = false;
    c->teardown_armed = false;
    for (int side = 0; side < SIDES; side++) {
        struct endpoint *e = &c->end[side];
        close(e->fd);
        close_rights(e->rights.fd, e->rights.count);
        while (e->first) {
            struct block *b = e->first;
            e->first = b->next;
            free_block(b);
        }
    }
    for (unsigned i = 0; i < BUCKETS; i++)
        while (c->objects[i]) forget(c, c->objects[i]->id);
    while (c->pings) {
        struct ping *next = c->pings->next;
        free(c->pings);
        c->pings = next;
    }
    while (c->frames) {
        struct prepare_frame *next = c->frames->next;
        free(c->frames);
        c->frames = next;
    }
    c->frames_tail = NULL;
    free(c);
    clients[index] = NULL;
}

static void accept_one(void)
{
    int fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC | SOCK_NONBLOCK);
    if (fd < 0) return;
    unsigned i = 0;
    while (i < MAX_CLIENTS && clients[i]) i++;
    if (i == MAX_CLIENTS) { close(fd); return; }
    int server = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    if (server < 0 || connect(server, (struct sockaddr *)&upstream, sizeof(upstream)) < 0) {
        perror("wlproxy: upstream");
        if (server >= 0) close(server);
        close(fd);
        return;
    }
    struct connection *c = calloc(1, sizeof(*c));
    if (!c) { close(fd); close(server); return; }
    clients[i] = c;
    c->end[CLIENT].fd = fd;
    c->end[SERVER].fd = server;
    if (!create(c, 1, DISPLAY)) disconnect(i);
}

static bool service(struct connection *c, int side, short events)
{
    struct endpoint *e = &c->end[side];
    if (events & (POLLERR | POLLNVAL)) return false;
    if ((events & POLLOUT) && e->first && !(side == CLIENT && frozen) && !flush(e))
        return false;
    if (!e->eof && (events & (POLLIN | POLLHUP)) && !receive_messages(c, side))
        return false;
    return true;
}

static void finish_io(unsigned i)
{
    struct connection *c = clients[i];
    for (int s = 0; s < SIDES; s++) {
        struct endpoint *e = &c->end[s];
        if (c->end[1-s].eof && !e->first && !e->shutdown) {
            shutdown(e->fd, SHUT_WR);
            e->shutdown = true;
        }
    }
    if (c->end[CLIENT].shutdown && c->end[SERVER].shutdown) disconnect(i);
}

static int run(void)
{
    struct pollfd pfds[2 + MAX_CLIENTS * SIDES];
    while (!stopping) {
        int timeout = service_teardown_pings();
        int ftimeout = service_prepare_frames();
        if (ftimeout >= 0 && (timeout < 0 || ftimeout < timeout)) timeout = ftimeout;
        pfds[0] = (struct pollfd){.fd = control, .events = POLLIN};
        pfds[1] = (struct pollfd){.fd = listener, .events = POLLIN};
        for (unsigned i = 0; i < MAX_CLIENTS; i++) {
            struct connection *c = clients[i];
            for (int s = 0; s < SIDES; s++) {
                struct pollfd *p = &pfds[2 + i * SIDES + s];
                *p = (struct pollfd){.fd = -1};
                if (!c) continue;
                struct endpoint *e = &c->end[s];
                struct endpoint *dest = &c->end[1-s];
                /* Active consumers can drain the queue before another batch.
                 * A frozen client cannot: continue parsing compositor pings.
                 * If a stateful event cannot fit, enqueue reports the limit
                 * and closes this connection rather than stalling indefinitely. */
                bool can_buffer = dest->allocated < MAX_QUEUE / 2 && dest->queued_fds < MAX_RIGHTS;
                if (!e->eof && (can_buffer || (frozen && s == SERVER))) p->events |= POLLIN;
                if (e->first && !(s == CLIENT && frozen)) p->events |= POLLOUT;
                if (p->events) p->fd = e->fd;
            }
        }
        if (poll(pfds, sizeof(pfds) / sizeof(pfds[0]), timeout) < 0) {
            if (errno == EINTR) continue;
            return 1;
        }
        if (pfds[0].revents) {
            char commands[64];
            ssize_t n = read(control, commands, sizeof(commands));
            if (n == 0) break;
            for (ssize_t i = 0; i < n; ++i) {
                if (commands[i] == 'F') freeze_clients();
                if (commands[i] == 'T') thaw_clients();
            }
            if (n < 0 && errno != EAGAIN && errno != EINTR) return 1;
        }
        for (unsigned i = 0; i < MAX_CLIENTS; i++) {
            for (int s = 0; clients[i] && s < SIDES; s++) {
                if (!service(clients[i], s, pfds[2 + i * SIDES + s].revents)) {
                    disconnect(i);
                    break;
                }
            }
            if (clients[i]) finish_io(i);
        }
        if (pfds[1].revents & POLLIN) accept_one();
    }
    return 0;
}

static int fd_arg(const char *s)
{
    char *end;
    long value = strtol(s, &end, 10);
    return *s && !*end && value >= 0 && value <= INT_MAX ? (int)value : -1;
}

int main(int argc, char **argv)
{
    for (int i = 1; i < argc; i++) {
        const char *arg = argv[i];
        if (!strcmp(arg, "--hide-cursor")) { hide_cursor = true; continue; }
        if (!strcmp(arg, "--hide-scale")) { hide_scale = true; continue; }
        if (!strcmp(arg, "--fullscreen")) { fullscreen = true; continue; }
        if (!strcmp(arg, "--prepare")) { prepare_mode = true; continue; }
        if (++i == argc) return 2;
        if (!strcmp(arg, "--listen-fd")) listener = fd_arg(argv[i]);
        else if (!strcmp(arg, "--notify-fd")) notify = fd_arg(argv[i]);
        else if (!strcmp(arg, "--control-fd")) control = fd_arg(argv[i]);
        else if (!strcmp(arg, "--app-id") && *argv[i] && strlen(argv[i]) <= 255)
            app_id = argv[i];
        else if (!strcmp(arg, "--frame-trace") && *argv[i])
            frame_trace_path = argv[i];
        else if (!strcmp(arg, "--cap-height")) {
            int v = fd_arg(argv[i]);
            if (v < CAP_HEIGHT_MIN || v > CAP_HEIGHT_MAX) return 2;
            cap_height = (uint32_t)v;
            /* Performance capping always presents logical scale=1 so a native_scale
             * client on 4K@2x cannot render 2560x1440 inside a 1280x720 window. */
            hide_scale = true;
        }
        else if (!strcmp(arg, "--upstream") && strlen(argv[i]) < sizeof(upstream.sun_path))
            strcpy(upstream.sun_path, argv[i]);
        else return 2;
    }
    if (!upstream.sun_path[0] || (prepare_mode && cap_height > 0) ||
        nonblocking(listener) || nonblocking(notify) ||
        nonblocking(control)) return 2;
    if (frame_trace_path) {
        int tfd = open(frame_trace_path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0644);
        if (tfd >= 0) {
            frames.trace_fp = fdopen(tfd, "w");
            if (!frames.trace_fp) close(tfd);
        } else {
            fprintf(stderr, "wlproxy: cannot open frame trace %s: %s\n", frame_trace_path, strerror(errno));
        }
    }
    signal(SIGPIPE, SIG_IGN);
    struct sigaction sa = {.sa_handler = stop};
    sigemptyset(&sa.sa_mask);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGINT, &sa, NULL);
    int status = run();
    for (unsigned i = 0; i < MAX_CLIENTS; i++)
        if (clients[i]) disconnect(i);
    emit_frame_summary();
    if (frames.trace_fp) {
        fclose(frames.trace_fp);
        frames.trace_fp = NULL;
    }
    return status;
}
