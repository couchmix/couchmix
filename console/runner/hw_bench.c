/* Standalone hardware micro-benchmark for Couchmix console calibration.
 *
 * Measures three workloads with zero compile-time EGL/GLES header dependencies:
 *   1. GPU (GLES 3.0 offscreen ping-pong FBO: multi-tap texture bandwidth + FP32 ALU)
 *   2. CPU single-thread (branchy game-loop simulation + FP32 spatial math)
 *   3. CPU multi-thread (same kernel across min(4, online_cpus) pthreads)
 *
 * Raw scores are internal to Couchmix calibration and classification; they are
 * never exposed in the public game runtime contract.
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dlfcn.h>
#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define BENCH_VERSION 1
#define MAX_PASSES 32
#define MAX_CPUS 256
#define DEFAULT_FBO_SIZE 512
#define LAYERS_PER_DRAW 8
#define TEX_SIZE 1024
#define NUM_ENTITIES 4096
#define CPU_CHUNK_ITERS 8
#define TARGET_BATCH_MS 100.0
#define MAX_GPU_BATCH 8192
#define DEFAULT_MAX_CV_PCT 8.0
#define DEFAULT_MIN_CPU_UTIL_PCT 90.0
#define DEFAULT_MAX_OTHER_CPU_CORES 0.50
#define RETRY_SLEEP_US 300000

/* ── Minimal Khronos EGL 1.5 & OpenGL ES 3.0 ABI ───────────────────────── */

typedef void *EGLDisplay;
typedef void *EGLConfig;
typedef void *EGLSurface;
typedef void *EGLContext;
typedef void *EGLDeviceEXT;
typedef intptr_t EGLAttrib;
typedef unsigned int EGLBoolean;
typedef unsigned int EGLenum;
typedef int32_t EGLint;

typedef unsigned int GLenum;
typedef unsigned char GLboolean;
typedef int32_t GLint;
typedef int32_t GLsizei;
typedef uint32_t GLuint;
typedef float GLfloat;
typedef char GLchar;
typedef unsigned char GLubyte;

#define EGL_NO_DISPLAY ((EGLDisplay)0)
#define EGL_NO_SURFACE ((EGLSurface)0)
#define EGL_NO_CONTEXT ((EGLContext)0)
#define EGL_NONE 0x3038
#define EGL_SURFACE_TYPE 0x3033
#define EGL_PBUFFER_BIT 0x0001
#define EGL_RENDERABLE_TYPE 0x3040
#define EGL_OPENGL_ES3_BIT 0x0040
#define EGL_WIDTH 0x3057
#define EGL_HEIGHT 0x3056
#define EGL_EXTENSIONS 0x3055
#define EGL_CONTEXT_MAJOR_VERSION 0x3098
#define EGL_CONTEXT_MINOR_VERSION 0x30FB
#define EGL_OPENGL_ES_API 0x30A0
#define EGL_PLATFORM_DEVICE_EXT 0x313F
#define EGL_PLATFORM_SURFACELESS_MESA 0x31DD
#define EGL_DEVICE_EXT 0x322C
#define EGL_DRM_DEVICE_FILE_EXT 0x3233
#define EGL_DRM_RENDER_NODE_FILE_EXT 0x3377

#define GL_NO_ERROR 0
#define GL_TRIANGLES 0x0004
#define GL_UNSIGNED_BYTE 0x1401
#define GL_RGBA 0x1908
#define GL_RGBA8 0x8058
#define GL_VENDOR 0x1F00
#define GL_RENDERER 0x1F01
#define GL_VERSION 0x1F02
#define GL_TEXTURE_2D 0x0DE1
#define GL_TEXTURE0 0x84C0
#define GL_TEXTURE1 0x84C1
#define GL_TEXTURE2 0x84C2
#define GL_TEXTURE_MAG_FILTER 0x2800
#define GL_TEXTURE_MIN_FILTER 0x2801
#define GL_TEXTURE_WRAP_S 0x2802
#define GL_TEXTURE_WRAP_T 0x2803
#define GL_LINEAR 0x2601
#define GL_REPEAT 0x2901
#define GL_FRAGMENT_SHADER 0x8B30
#define GL_VERTEX_SHADER 0x8B31
#define GL_COMPILE_STATUS 0x8B81
#define GL_LINK_STATUS 0x8B82
#define GL_FRAMEBUFFER 0x8D40
#define GL_COLOR_ATTACHMENT0 0x8CE0
#define GL_FRAMEBUFFER_COMPLETE 0x8CD5
#define GL_COLOR_BUFFER_BIT 0x00004000
#define GL_DEPTH_TEST 0x0B71
#define GL_BLEND 0x0BE2
#define GL_CULL_FACE 0x0B44

struct egl_api {
    void *lib;
    EGLint (*get_error)(void);
    void *(*get_proc)(const char *);
    EGLDisplay (*get_display)(void *);
    EGLBoolean (*initialize)(EGLDisplay, EGLint *, EGLint *);
    EGLBoolean (*terminate)(EGLDisplay);
    EGLBoolean (*bind_api)(EGLenum);
    EGLBoolean (*choose_config)(EGLDisplay, const EGLint *, EGLConfig *, EGLint, EGLint *);
    EGLContext (*create_context)(EGLDisplay, EGLConfig, EGLContext, const EGLint *);
    EGLBoolean (*destroy_context)(EGLDisplay, EGLContext);
    EGLBoolean (*make_current)(EGLDisplay, EGLSurface, EGLSurface, EGLContext);
    EGLSurface (*create_pbuffer)(EGLDisplay, EGLConfig, const EGLint *);
    EGLBoolean (*destroy_surface)(EGLDisplay, EGLSurface);
    EGLDisplay (*get_platform_display)(EGLenum, void *, const EGLint *);
    EGLBoolean (*query_devices)(EGLint, EGLDeviceEXT *, EGLint *);
    const char *(*query_device_string)(EGLDeviceEXT, EGLint);
    EGLBoolean (*query_display_attrib)(EGLDisplay, EGLint, EGLAttrib *);
};

struct gl_api {
    void *lib;
    GLenum (*get_error)(void);
    const GLubyte *(*get_string)(GLenum);
    void (*viewport)(GLint, GLint, GLsizei, GLsizei);
    void (*disable)(GLenum);
    void (*clear_color)(GLfloat, GLfloat, GLfloat, GLfloat);
    void (*clear)(uint32_t);
    void (*gen_textures)(GLsizei, GLuint *);
    void (*delete_textures)(GLsizei, const GLuint *);
    void (*active_texture)(GLenum);
    void (*bind_texture)(GLenum, GLuint);
    void (*tex_parameteri)(GLenum, GLenum, GLint);
    void (*tex_image_2d)(GLenum, GLint, GLint, GLsizei, GLsizei, GLint, GLenum, GLenum, const void *);
    void (*gen_framebuffers)(GLsizei, GLuint *);
    void (*delete_framebuffers)(GLsizei, const GLuint *);
    void (*bind_framebuffer)(GLenum, GLuint);
    void (*framebuffer_texture_2d)(GLenum, GLenum, GLenum, GLuint, GLint);
    GLenum (*check_framebuffer_status)(GLenum);
    void (*invalidate_framebuffer)(GLenum, GLsizei, const GLenum *);
    GLuint (*create_shader)(GLenum);
    void (*delete_shader)(GLuint);
    void (*shader_source)(GLuint, GLsizei, const GLchar *const *, const GLint *);
    void (*compile_shader)(GLuint);
    void (*get_shaderiv)(GLuint, GLenum, GLint *);
    void (*get_shader_info_log)(GLuint, GLsizei, GLsizei *, GLchar *);
    GLuint (*create_program)(void);
    void (*delete_program)(GLuint);
    void (*attach_shader)(GLuint, GLuint);
    void (*link_program)(GLuint);
    void (*get_programiv)(GLuint, GLenum, GLint *);
    void (*get_program_info_log)(GLuint, GLsizei, GLsizei *, GLchar *);
    void (*use_program)(GLuint);
    GLint (*get_uniform_location)(GLuint, const GLchar *);
    void (*uniform1i)(GLint, GLint);
    void (*uniform1f)(GLint, GLfloat);
    void (*gen_vertex_arrays)(GLsizei, GLuint *);
    void (*delete_vertex_arrays)(GLsizei, const GLuint *);
    void (*bind_vertex_array)(GLuint);
    void (*draw_arrays)(GLenum, GLint, GLsizei);
    void (*finish)(void);
    void (*read_pixels)(GLint, GLint, GLsizei, GLsizei, GLenum, GLenum, void *);
};

/* ── Timing & statistics helpers ───────────────────────────────────────── */

static uint64_t now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static uint64_t thread_cpu_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_THREAD_CPUTIME_ID, &ts) != 0)
        return 0;
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static uint64_t process_cpu_ns(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &ts) != 0)
        return 0;
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

/* Read system-wide non-idle CPU jiffies (user + nice + system + irq + softirq
 * + steal) from /proc/stat. Guest fields are already included in user/nice. */
static bool read_sys_active_jiffies(uint64_t *out)
{
    FILE *f = fopen("/proc/stat", "r");
    if (!f)
        return false;
    char line[512];
    bool ok = false;
    if (fgets(line, sizeof(line), f)) {
        unsigned long long user = 0, nice = 0, sys = 0, idle = 0;
        unsigned long long iowait = 0, irq = 0, softirq = 0, steal = 0;
        int n = sscanf(line, "cpu %llu %llu %llu %llu %llu %llu %llu %llu",
                       &user, &nice, &sys, &idle, &iowait, &irq, &softirq, &steal);
        if (n >= 4) {
            *out = (uint64_t)(user + nice + sys + irq + softirq + steal);
            ok = true;
        }
    }
    fclose(f);
    return ok;
}

struct load_sample {
    bool has_sys;
    uint64_t sys_jiffies;
    uint64_t proc_ns;
    uint64_t wall_ns;
};

static struct load_sample load_begin(void)
{
    struct load_sample s = {0};
    s.wall_ns = now_ns();
    s.proc_ns = process_cpu_ns();
    s.has_sys = read_sys_active_jiffies(&s.sys_jiffies);
    return s;
}

/* Average CPU cores consumed by other processes over [start, now]. Returns -1
 * if /proc/stat could not be read. */
static double load_end_other_cores(struct load_sample start)
{
    uint64_t sys1 = 0;
    bool has_sys1 = start.has_sys && read_sys_active_jiffies(&sys1);
    uint64_t proc1 = process_cpu_ns();
    uint64_t wall1 = now_ns();
    if (!has_sys1 || wall1 <= start.wall_ns)
        return -1.0;
    long tck = sysconf(_SC_CLK_TCK);
    if (tck <= 0)
        return -1.0;
    double wall_s = (double)(wall1 - start.wall_ns) * 1e-9;
    double sys_s = sys1 >= start.sys_jiffies ? (double)(sys1 - start.sys_jiffies) / (double)tck : 0.0;
    double proc_s = proc1 >= start.proc_ns ? (double)(proc1 - start.proc_ns) * 1e-9 : 0.0;
    double other_s = sys_s - proc_s;
    return other_s > 0.0 ? other_s / wall_s : 0.0;
}

static int cmp_double(const void *a, const void *b)
{
    double da = *(const double *)a, db = *(const double *)b;
    return (da > db) - (da < db);
}

struct stats {
    double best;
    double median;
    double mean;
    double cv_pct;
};

static struct stats summarize(const double *passes, int n)
{
    struct stats s = {0};
    if (n <= 0)
        return s;
    double sorted[MAX_PASSES];
    double sum = 0.0;
    for (int i = 0; i < n; i++) {
        sorted[i] = passes[i];
        sum += passes[i];
    }
    qsort(sorted, (size_t)n, sizeof(double), cmp_double);
    s.best = sorted[n - 1];
    s.median = (n & 1) ? sorted[n / 2] : 0.5 * (sorted[n / 2 - 1] + sorted[n / 2]);
    s.mean = sum / (double)n;
    if (n > 1 && s.mean > 0.0) {
        double var = 0.0;
        for (int i = 0; i < n; i++) {
            double d = passes[i] - s.mean;
            var += d * d;
        }
        s.cv_pct = 100.0 * sqrt(var / (double)n) / s.mean;
    }
    return s;
}

static void json_escape(FILE *out, const char *s)
{
    fputc('"', out);
    for (const unsigned char *p = (const unsigned char *)(s ? s : ""); *p; p++) {
        if (*p == '"' || *p == '\\') {
            fputc('\\', out);
            fputc(*p, out);
        } else if (*p < 0x20) {
            fprintf(out, "\\u%04x", *p);
        } else {
            fputc(*p, out);
        }
    }
    fputc('"', out);
}

static bool contains_ci(const char *haystack, const char *needle)
{
    if (!haystack || !needle)
        return false;
    size_t nlen = strlen(needle);
    for (const char *p = haystack; *p; p++) {
        size_t i = 0;
        while (i < nlen && p[i] && tolower((unsigned char)p[i]) == tolower((unsigned char)needle[i]))
            i++;
        if (i == nlen)
            return true;
    }
    return false;
}

static bool is_software_renderer(const char *renderer)
{
    return contains_ci(renderer, "llvmpipe")
        || contains_ci(renderer, "softpipe")
        || contains_ci(renderer, "swrast")
        || contains_ci(renderer, "swiftshader");
}

static bool parse_gles_version(const char *ver, int *major, int *minor)
{
    if (!ver)
        return false;
    const char *p = ver;
    while (*p && !isdigit((unsigned char)*p))
        p++;
    if (!*p)
        return false;
    char *end = NULL;
    long maj = strtol(p, &end, 10);
    if (end == p || *end != '.')
        return false;
    char *end2 = NULL;
    long min = strtol(end + 1, &end2, 10);
    if (end2 == end + 1 || maj < 0 || min < 0)
        return false;
    *major = (int)maj;
    *minor = (int)min;
    return true;
}

/* ── CPU workload (branchy entity simulation + FP32 spatial math) ──────── */

struct entity {
    float px, py, pz;
    float vx, vy, vz;
    float radius;
    uint32_t state;
    uint32_t next;
    uint32_t pad[3];
};

static uint32_t xorshift32(uint32_t *s)
{
    uint32_t x = *s;
    x ^= x << 13;
    x ^= x >> 17;
    x ^= x << 5;
    *s = x;
    return x;
}

static void init_entities(struct entity *ents, uint32_t seed)
{
    uint32_t s = seed ? seed : 0x12345678u;
    for (int i = 0; i < NUM_ENTITIES; i++) {
        ents[i].px = (float)(xorshift32(&s) & 0xFFFFu) * (1.0f / 2048.0f) - 16.0f;
        ents[i].py = (float)(xorshift32(&s) & 0xFFFFu) * (1.0f / 2048.0f) - 16.0f;
        ents[i].pz = (float)(xorshift32(&s) & 0xFFFFu) * (1.0f / 2048.0f) - 16.0f;
        ents[i].vx = (float)(xorshift32(&s) & 0xFFFFu) * (1.0f / 16384.0f) - 2.0f;
        ents[i].vy = (float)(xorshift32(&s) & 0xFFFFu) * (1.0f / 16384.0f) - 2.0f;
        ents[i].vz = (float)(xorshift32(&s) & 0xFFFFu) * (1.0f / 16384.0f) - 2.0f;
        ents[i].radius = 0.25f + (float)(xorshift32(&s) & 0xFFu) * (1.0f / 512.0f);
        ents[i].state = xorshift32(&s);
        ents[i].next = xorshift32(&s) & (NUM_ENTITIES - 1);
    }
}

/* One deterministic simulation chunk over NUM_ENTITIES entities. Mixes
 * indirect neighbor lookups (L1/L2 latency + branch prediction), FP32 3D
 * collision response, and integer state updates. */
static uint64_t run_cpu_chunk(struct entity *ents)
{
    const float dt = 0.016f;
    uint64_t acc = 0;
    for (int iter = 0; iter < CPU_CHUNK_ITERS; iter++) {
        uint32_t idx = (uint32_t)(iter * 997) & (NUM_ENTITIES - 1);
        for (int i = 0; i < NUM_ENTITIES; i++) {
            struct entity *a = &ents[idx];
            uint32_t j = a->next;
            struct entity *b = &ents[j];

            /* Integrate velocity and position with toroidal bounds (constant density,
             * zero damping so floats never decay into subnormals). */
            a->px += a->vx * dt;
            a->py += a->vy * dt;
            a->pz += a->vz * dt;
            if (a->px > 16.0f) { a->px -= 32.0f; a->state ^= 0x9e3779b9u; }
            else if (a->px < -16.0f) { a->px += 32.0f; a->state ^= 0x9e3779b9u; }
            if (a->py > 16.0f) { a->py -= 32.0f; a->state += 0x7f4a7c15u; }
            else if (a->py < -16.0f) { a->py += 32.0f; a->state += 0x7f4a7c15u; }
            if (a->pz > 16.0f) { a->pz -= 32.0f; a->state ^= 0x85ebca6bu; }
            else if (a->pz < -16.0f) { a->pz += 32.0f; a->state ^= 0x85ebca6bu; }

            /* Branchy sphere-sphere distance check + energy-preserving scatter. */
            float dx = b->px - a->px;
            float dy = b->py - a->py;
            float dz = b->pz - a->pz;
            float dist2 = dx * dx + dy * dy + dz * dz + 0.01f;
            float rsum = a->radius + b->radius;
            if (dist2 < rsum * rsum * 6.0f) {
                float inv = 1.0f / sqrtf(dist2);
                float nx = dx * inv, ny = dy * inv, nz = dz * inv;
                float rvx = b->vx - a->vx, rvy = b->vy - a->vy, rvz = b->vz - a->vz;
                float vn = rvx * nx + rvy * ny + rvz * nz;
                if (vn < 0.0f) {
                    a->vx -= vn * nx;
                    a->vy -= vn * ny;
                    a->vz -= vn * nz;
                    a->state = (a->state * 1664525u + 1013904223u) ^ (uint32_t)(dist2 * 1024.0f);
                } else {
                    a->state = (a->state >> 3) ^ (a->state << 5) ^ j;
                }
            } else {
                float pull = 0.02f / (dist2 + 1.0f);
                a->vx += dx * pull;
                a->vy += dy * pull;
                a->vz += dz * pull;
                a->state = a->state * 2246822519u + 3266489917u;
            }

            /* Keep speed in a healthy non-subnormal range. */
            float v2 = a->vx * a->vx + a->vy * a->vy + a->vz * a->vz;
            if (v2 > 16.0f || v2 < 0.04f) {
                float scale = (v2 > 16.0f) ? 0.5f : 2.0f;
                a->vx = a->vx * scale + 0.1f;
                a->vy = a->vy * scale - 0.07f;
                a->vz = a->vz * scale + 0.05f;
            }

            a->next = (a->state ^ b->state) & (NUM_ENTITIES - 1);
            idx = (idx + 1u + (a->state & 7u)) & (NUM_ENTITIES - 1);
        }
        uint32_t bits = 0;
        memcpy(&bits, &ents[iter & (NUM_ENTITIES - 1)].px, sizeof(bits));
        acc = (acc * 1315423911ull) ^ bits ^ ents[(iter * 131) & (NUM_ENTITIES - 1)].state;
    }
    return acc;
}

struct cpu_info {
    int cpu;
    long capacity;
    long max_freq;
    int core_key;
};

static long read_sysfs_long(const char *path)
{
    FILE *f = fopen(path, "r");
    if (!f)
        return -1;
    long v = -1;
    if (fscanf(f, "%ld", &v) != 1)
        v = -1;
    fclose(f);
    return v;
}

/* Parse the lowest CPU id from topology/thread_siblings_list (e.g. "0,8" or
 * "0-1") as a canonical physical-core key. Works on both SMT x86 and
 * multi-cluster ARM where topology/core_id resets per cluster. */
static int read_core_key(int cpu)
{
    char path[128];
    snprintf(path, sizeof(path),
             "/sys/devices/system/cpu/cpu%d/topology/thread_siblings_list", cpu);
    FILE *f = fopen(path, "r");
    if (!f)
        return cpu;
    char buf[256];
    int best = cpu;
    if (fgets(buf, sizeof(buf), f)) {
        const char *p = buf;
        while (*p) {
            while (*p && !isdigit((unsigned char)*p))
                p++;
            if (!*p)
                break;
            char *end = NULL;
            long v = strtol(p, &end, 10);
            if (end > p && v >= 0 && v < best)
                best = (int)v;
            p = end > p ? end : p + 1;
        }
    }
    fclose(f);
    return best;
}

static int cmp_cpu_info_desc(const void *a, const void *b)
{
    const struct cpu_info *ca = (const struct cpu_info *)a;
    const struct cpu_info *cb = (const struct cpu_info *)b;
    if (ca->capacity != cb->capacity)
        return (cb->capacity > ca->capacity) ? 1 : -1;
    if (ca->max_freq != cb->max_freq)
        return (cb->max_freq > ca->max_freq) ? 1 : -1;
    return (ca->cpu > cb->cpu) - (ca->cpu < cb->cpu);
}

static int collect_sorted_cpus(struct cpu_info *out, int max_out)
{
    cpu_set_t allowed;
    CPU_ZERO(&allowed);
    if (sched_getaffinity(0, sizeof(allowed), &allowed) != 0)
        return 0;

    int n = 0;
    for (int cpu = 0; cpu < CPU_SETSIZE && n < max_out; cpu++) {
        if (!CPU_ISSET(cpu, &allowed))
            continue;
        char path[128];
        snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpu_capacity", cpu);
        long cap = read_sysfs_long(path);
        snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpufreq/cpuinfo_max_freq", cpu);
        long freq = read_sysfs_long(path);
        if (freq < 0) {
            snprintf(path, sizeof(path), "/sys/devices/system/cpu/cpu%d/cpufreq/scaling_max_freq", cpu);
            freq = read_sysfs_long(path);
        }
        out[n++] = (struct cpu_info){
            .cpu = cpu,
            .capacity = cap,
            .max_freq = freq,
            .core_key = read_core_key(cpu),
        };
    }
    if (n > 1)
        qsort(out, (size_t)n, sizeof(*out), cmp_cpu_info_desc);
    return n;
}

struct start_gate {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    int state; /* 0 = waiting, 1 = go, -1 = abort */
};

struct cpu_worker_args {
    int tid;
    int passes;
    uint64_t warmup_ns;
    uint64_t pass_ns;
    bool has_affinity;
    cpu_set_t affinity;
    struct start_gate *gate;
    pthread_barrier_t *barrier;
    struct entity *ents;
    uint64_t *pass_chunks;
    uint64_t *pass_elapsed_ns;
    uint64_t *pass_cpu_ns;
    uint64_t checksum;
};

static void *cpu_worker(void *arg)
{
    struct cpu_worker_args *w = (struct cpu_worker_args *)arg;
    pthread_mutex_lock(&w->gate->mu);
    while (w->gate->state == 0)
        pthread_cond_wait(&w->gate->cv, &w->gate->mu);
    int go = w->gate->state;
    pthread_mutex_unlock(&w->gate->mu);
    if (go < 0)
        return NULL;

    if (w->has_affinity)
        (void)sched_setaffinity(0, sizeof(w->affinity), &w->affinity);
    struct entity *ents = w->ents;
    init_entities(ents, 0xA5A50001u + (uint32_t)w->tid * 7919u);

    /* Untimed warmup to ramp CPU clocks and populate per-core caches. */
    pthread_barrier_wait(w->barrier);
    uint64_t warm_end = now_ns() + w->warmup_ns;
    uint64_t chk = 0;
    do {
        chk ^= run_cpu_chunk(ents);
    } while (now_ns() < warm_end);

    for (int p = 0; p < w->passes; p++) {
        init_entities(ents, 0xA5A50001u + (uint32_t)w->tid * 7919u);
        pthread_barrier_wait(w->barrier);
        uint64_t t0 = now_ns();
        uint64_t c0 = thread_cpu_ns();
        uint64_t target = t0 + w->pass_ns;
        uint64_t chunks = 0;
        do {
            chk = (chk * 1315423911ull) ^ run_cpu_chunk(ents);
            chunks++;
        } while (now_ns() < target);
        uint64_t c1 = thread_cpu_ns();
        uint64_t t1 = now_ns();
        w->pass_chunks[p] = chunks;
        w->pass_elapsed_ns[p] = t1 > t0 ? (t1 - t0) : 1;
        w->pass_cpu_ns[p] = c1 > c0 ? (c1 - c0) : 0;
    }
    w->checksum = chk;
    return NULL;
}

struct cpu_result {
    int threads;
    int passes;
    int attempts;
    int pinned_cpus[MAX_CPUS];
    int pinned_count;
    double pass_rates[MAX_PASSES];
    double cpu_util_pct;
    double other_cpu_cores;
    struct stats stats;
    uint64_t checksum;
    bool ok;
    bool stable;
    char unstable_reason[192];
    char error[256];
};

static struct cpu_result bench_cpu_once(int threads, int passes, double warmup_ms, double pass_ms,
                                        double max_cv_pct, double min_cpu_util_pct,
                                        double max_other_cpu_cores)
{
    struct cpu_result res = {0};
    res.threads = threads;
    res.passes = passes;
    res.attempts = 1;
    res.other_cpu_cores = -1.0;

    cpu_set_t orig_affinity;
    CPU_ZERO(&orig_affinity);
    bool have_orig_affinity = (sched_getaffinity(0, sizeof(orig_affinity), &orig_affinity) == 0);

    struct cpu_info sorted[MAX_CPUS];
    int n_sorted = collect_sorted_cpus(sorted, MAX_CPUS);

    struct start_gate gate = {
        .mu = PTHREAD_MUTEX_INITIALIZER,
        .cv = PTHREAD_COND_INITIALIZER,
        .state = 0,
    };
    pthread_barrier_t barrier;
    if (pthread_barrier_init(&barrier, NULL, (unsigned)threads) != 0) {
        snprintf(res.error, sizeof(res.error), "pthread_barrier_init failed");
        return res;
    }

    struct cpu_worker_args *workers = calloc((size_t)threads, sizeof(*workers));
    struct entity *ents_buf = calloc((size_t)threads * (size_t)NUM_ENTITIES, sizeof(*ents_buf));
    uint64_t *chunks_buf = calloc((size_t)(threads * passes), sizeof(uint64_t));
    uint64_t *elapsed_buf = calloc((size_t)(threads * passes), sizeof(uint64_t));
    uint64_t *cpu_buf = calloc((size_t)(threads * passes), sizeof(uint64_t));
    pthread_t *tids = calloc((size_t)threads, sizeof(*tids));
    if (!workers || !ents_buf || !chunks_buf || !elapsed_buf || !cpu_buf || !tids) {
        snprintf(res.error, sizeof(res.error), "out of memory");
        goto cleanup;
    }

    for (int i = 0; i < threads; i++) {
        workers[i] = (struct cpu_worker_args){
            .tid = i,
            .passes = passes,
            .warmup_ns = (uint64_t)(warmup_ms * 1e6),
            .pass_ns = (uint64_t)(pass_ms * 1e6),
            .gate = &gate,
            .barrier = &barrier,
            .ents = &ents_buf[(size_t)i * (size_t)NUM_ENTITIES],
            .pass_chunks = &chunks_buf[i * passes],
            .pass_elapsed_ns = &elapsed_buf[i * passes],
            .pass_cpu_ns = &cpu_buf[i * passes],
        };
    }

    /* Pin workers to the highest-capability CPUs:
     * - 1T: mask of all CPUs tied for top (cpu_capacity, cpuinfo_max_freq) so
     *   heterogeneous ARM/Intel chips always run on their prime/big cores while
     *   homogeneous x86 keeps CPPC preferred-core selection intact.
     * - N-T: one dedicated physical core (deduplicated by thread_siblings_list)
     *   per worker, falling back to SMT siblings only if physical cores < N. */
    if (n_sorted > 0) {
        if (threads == 1) {
            CPU_ZERO(&workers[0].affinity);
            long top_cap = sorted[0].capacity;
            long top_freq = sorted[0].max_freq;
            for (int i = 0; i < n_sorted; i++) {
                if (sorted[i].capacity == top_cap && sorted[i].max_freq == top_freq) {
                    CPU_SET(sorted[i].cpu, &workers[0].affinity);
                    if (res.pinned_count < MAX_CPUS)
                        res.pinned_cpus[res.pinned_count++] = sorted[i].cpu;
                }
            }
            workers[0].has_affinity = (res.pinned_count > 0 && res.pinned_count < n_sorted);
        } else {
            bool used_idx[MAX_CPUS] = {0};
            int picked = 0;
            /* Pass 1: distinct physical cores in descending capability order. */
            for (int i = 0; i < n_sorted && picked < threads; i++) {
                bool dup_core = false;
                for (int j = 0; j < i; j++) {
                    if (used_idx[j] && sorted[j].core_key == sorted[i].core_key) {
                        dup_core = true;
                        break;
                    }
                }
                if (dup_core)
                    continue;
                used_idx[i] = true;
                CPU_ZERO(&workers[picked].affinity);
                CPU_SET(sorted[i].cpu, &workers[picked].affinity);
                workers[picked].has_affinity = true;
                if (res.pinned_count < MAX_CPUS)
                    res.pinned_cpus[res.pinned_count++] = sorted[i].cpu;
                picked++;
            }
            /* Pass 2: if fewer physical cores than threads, allow SMT siblings. */
            for (int i = 0; i < n_sorted && picked < threads; i++) {
                if (used_idx[i])
                    continue;
                used_idx[i] = true;
                CPU_ZERO(&workers[picked].affinity);
                CPU_SET(sorted[i].cpu, &workers[picked].affinity);
                workers[picked].has_affinity = true;
                if (res.pinned_count < MAX_CPUS)
                    res.pinned_cpus[res.pinned_count++] = sorted[i].cpu;
                picked++;
            }
        }
    }

    struct load_sample load0 = load_begin();
    for (int i = 1; i < threads; i++) {
        if (pthread_create(&tids[i], NULL, cpu_worker, &workers[i]) != 0) {
            snprintf(res.error, sizeof(res.error), "pthread_create failed");
            pthread_mutex_lock(&gate.mu);
            gate.state = -1;
            pthread_cond_broadcast(&gate.cv);
            pthread_mutex_unlock(&gate.mu);
            for (int j = 1; j < i; j++)
                pthread_join(tids[j], NULL);
            goto cleanup;
        }
    }
    pthread_mutex_lock(&gate.mu);
    gate.state = 1;
    pthread_cond_broadcast(&gate.cv);
    pthread_mutex_unlock(&gate.mu);
    cpu_worker(&workers[0]);
    for (int i = 1; i < threads; i++)
        pthread_join(tids[i], NULL);
    res.other_cpu_cores = load_end_other_cores(load0);

    uint64_t total_chk = 0;
    for (int i = 0; i < threads; i++)
        total_chk ^= workers[i].checksum;
    res.checksum = total_chk;

    /* Aggregate throughput across all threads and check spread, thread CPU
     * utilization, and system-wide background load (/proc/stat). */
    int best_idx = 0;
    double pass_util_pct[MAX_PASSES] = {0};
    for (int p = 0; p < passes; p++) {
        double rate = 0.0;
        double sum_cpu = 0.0, sum_wall = 0.0;
        for (int i = 0; i < threads; i++) {
            double wall = (double)workers[i].pass_elapsed_ns[p];
            rate += (double)workers[i].pass_chunks[p] / (wall * 1e-9);
            sum_cpu += (double)workers[i].pass_cpu_ns[p];
            sum_wall += wall;
        }
        res.pass_rates[p] = rate;
        double util = sum_wall > 0.0 ? 100.0 * (sum_cpu / sum_wall) : 0.0;
        if (util > 100.0)
            util = 100.0;
        pass_util_pct[p] = util;
        if (rate > res.pass_rates[best_idx])
            best_idx = p;
    }
    res.stats = summarize(res.pass_rates, passes);
    res.cpu_util_pct = pass_util_pct[best_idx];

    bool cv_bad = (passes > 1 && res.stats.cv_pct > max_cv_pct);
    bool util_bad = (res.cpu_util_pct < min_cpu_util_pct);
    bool other_bad = (res.other_cpu_cores >= 0.0 && res.other_cpu_cores > max_other_cpu_cores);
    res.stable = !cv_bad && !util_bad && !other_bad;

    size_t pos = 0;
    if (cv_bad)
        pos += (size_t)snprintf(res.unstable_reason + pos, sizeof(res.unstable_reason) - pos,
                                "cv %.2f%% > %.1f%%", res.stats.cv_pct, max_cv_pct);
    if (util_bad)
        pos += (size_t)snprintf(res.unstable_reason + pos, sizeof(res.unstable_reason) - pos,
                                "%scpu_util %.1f%% < %.1f%%", pos ? "; " : "",
                                res.cpu_util_pct, min_cpu_util_pct);
    if (other_bad)
        snprintf(res.unstable_reason + pos, sizeof(res.unstable_reason) - pos,
                 "%sother_cpu %.2f cores > %.2f", pos ? "; " : "",
                 res.other_cpu_cores, max_other_cpu_cores);
    res.ok = true;

cleanup:
    if (have_orig_affinity)
        (void)sched_setaffinity(0, sizeof(orig_affinity), &orig_affinity);
    free(tids);
    free(cpu_buf);
    free(elapsed_buf);
    free(chunks_buf);
    free(ents_buf);
    free(workers);
    pthread_barrier_destroy(&barrier);
    pthread_cond_destroy(&gate.cv);
    pthread_mutex_destroy(&gate.mu);
    return res;
}

static struct cpu_result bench_cpu(int threads, int passes, double warmup_ms, double pass_ms,
                                   double max_cv_pct, double min_cpu_util_pct,
                                   double max_other_cpu_cores, int retries)
{
    struct cpu_result best = {0};
    for (int attempt = 1; attempt <= 1 + retries; attempt++) {
        struct cpu_result cur = bench_cpu_once(threads, passes, warmup_ms, pass_ms,
                                               max_cv_pct, min_cpu_util_pct, max_other_cpu_cores);
        cur.attempts = attempt;
        if (!cur.ok)
            return cur;
        if (cur.stable)
            return cur;
        if (attempt == 1 || cur.stats.cv_pct < best.stats.cv_pct) {
            best = cur;
            best.attempts = attempt;
        } else {
            best.attempts = attempt;
        }
        if (attempt <= retries)
            usleep(RETRY_SLEEP_US);
    }
    return best;
}

/* ── GPU workload (GLES 3.0 offscreen ping-pong FBO) ───────────────────── */

static const char *VS_SRC =
    "#version 300 es\n"
    "out vec2 v_uv;\n"
    "void main() {\n"
    "    vec2 p = vec2((gl_VertexID & 1) * 4 - 1, (gl_VertexID & 2) * 2 - 1);\n"
    "    v_uv = p * 0.5 + 0.5;\n"
    "    gl_Position = vec4(p, 0.0, 1.0);\n"
    "}\n";

/* Balanced 3D-like fragment pass:
 *   - 1 feedback sample from the ping-pong FBO (defeats cross-bind culling)
 *   - 8 in-shader material/lighting layers per pixel, amortizing the FBO
 *     ping-pong barrier without introducing TBDR-vs-IMR blend-cache skew
 *   - Each layer samples two 1024x1024 textures at a constant texel stride per
 *     pixel (independent of FBO size) + PBR-ish 3-light ALU math
 */
static const char *FS_SRC =
    "#version 300 es\n"
    "precision highp float;\n"
    "in vec2 v_uv;\n"
    "uniform sampler2D u_prev;\n"
    "uniform sampler2D u_tex0;\n"
    "uniform sampler2D u_tex1;\n"
    "uniform float u_phase;\n"
    "out vec4 o_color;\n"
    "void main() {\n"
    "    vec4 prev = texture(u_prev, v_uv);\n"
    "    vec3 V = normalize(vec3(v_uv * 2.0 - 1.0, 1.4));\n"
    "    vec3 running = prev.rgb;\n"
    "    for (int layer = 0; layer < 8; layer++) {\n"
    "        float ph = u_phase + float(layer) * 0.25;\n"
    "        vec2 shift = vec2(sin(ph + running.r * 6.2831), cos(ph * 0.7 + running.g * 6.2831)) * 0.017;\n"
    "        vec2 uv0 = gl_FragCoord.xy * (1.37 / 1024.0) + shift;\n"
    "        vec2 uv1 = gl_FragCoord.xy * (2.13 / 1024.0) - shift.yx;\n"
    "        vec4 a0 = texture(u_tex0, uv0);\n"
    "        vec4 a1 = texture(u_tex0, uv0 + vec2(0.0039, 0.0019));\n"
    "        vec4 a2 = texture(u_tex0, uv0 + vec2(-0.0029, 0.0041));\n"
    "        vec4 a3 = texture(u_tex0, uv0 + vec2(0.0053, -0.0031));\n"
    "        vec4 b0 = texture(u_tex1, uv1);\n"
    "        vec4 b1 = texture(u_tex1, uv1 + vec2(0.0047, -0.0023));\n"
    "        vec4 b2 = texture(u_tex1, uv1 + vec2(-0.0037, -0.0043));\n"
    "        vec4 b3 = texture(u_tex1, uv1 + vec2(0.0019, 0.0059));\n"
    "        vec3 albedo = (a0.rgb + a1.rgb + a2.rgb + a3.rgb) * 0.25;\n"
    "        vec3 nraw = (b0.rgb + b1.rgb + b2.rgb + b3.rgb) * 0.5 - 1.0;\n"
    "        vec3 N = normalize(nraw + vec3(0.0, 0.0, 0.65));\n"
    "        float rough = clamp(0.15 + 0.7 * b0.a, 0.15, 0.95);\n"
    "        float shininess = mix(48.0, 6.0, rough);\n"
    "        vec3 acc = albedo * 0.12;\n"
    "        for (int i = 0; i < 3; i++) {\n"
    "            float ang = ph * 0.5 + float(i) * 2.0944;\n"
    "            vec3 L = normalize(vec3(cos(ang) * 0.75, sin(ang) * 0.75, 0.65 + 0.1 * float(i)));\n"
    "            vec3 H = normalize(L + V);\n"
    "            float ndl = max(dot(N, L), 0.0);\n"
    "            float ndh = max(dot(N, H), 1e-4);\n"
    "            float spec = pow(ndh, shininess) * (0.25 + 0.5 * a0.a);\n"
    "            vec3 lcol = vec3(0.9 + 0.1 * cos(ang), 0.85 + 0.1 * sin(ang), 0.8);\n"
    "            acc += (albedo * ndl + vec3(spec)) * lcol * 0.45;\n"
    "        }\n"
    "        vec3 mapped = acc / (acc + vec3(1.0));\n"
    "        running = mix(running, mapped, 0.35);\n"
    "    }\n"
    "    o_color = vec4(running, 1.0);\n"
    "}\n";

#define LOAD_SYM(lib, field, name) do { \
    *(void **)&(field) = dlsym((lib), (name)); \
    if (!(field)) { snprintf(err, err_sz, "missing symbol %s", (name)); return false; } \
} while (0)

static bool load_egl(struct egl_api *e, char *err, size_t err_sz)
{
    e->lib = dlopen("libEGL.so.1", RTLD_LAZY | RTLD_LOCAL);
    if (!e->lib) {
        snprintf(err, err_sz, "dlopen libEGL.so.1 failed: %s", dlerror());
        return false;
    }
    LOAD_SYM(e->lib, e->get_error, "eglGetError");
    LOAD_SYM(e->lib, e->get_proc, "eglGetProcAddress");
    LOAD_SYM(e->lib, e->get_display, "eglGetDisplay");
    LOAD_SYM(e->lib, e->initialize, "eglInitialize");
    LOAD_SYM(e->lib, e->terminate, "eglTerminate");
    LOAD_SYM(e->lib, e->bind_api, "eglBindAPI");
    LOAD_SYM(e->lib, e->choose_config, "eglChooseConfig");
    LOAD_SYM(e->lib, e->create_context, "eglCreateContext");
    LOAD_SYM(e->lib, e->destroy_context, "eglDestroyContext");
    LOAD_SYM(e->lib, e->make_current, "eglMakeCurrent");
    LOAD_SYM(e->lib, e->create_pbuffer, "eglCreatePbufferSurface");
    LOAD_SYM(e->lib, e->destroy_surface, "eglDestroySurface");
    *(void **)&e->get_platform_display = e->get_proc("eglGetPlatformDisplayEXT");
    *(void **)&e->query_devices = e->get_proc("eglQueryDevicesEXT");
    *(void **)&e->query_device_string = e->get_proc("eglQueryDeviceStringEXT");
    *(void **)&e->query_display_attrib = e->get_proc("eglQueryDisplayAttribEXT");
    return true;
}

static bool load_gl(struct gl_api *g, char *err, size_t err_sz)
{
    g->lib = dlopen("libGLESv2.so.2", RTLD_LAZY | RTLD_LOCAL);
    if (!g->lib) {
        snprintf(err, err_sz, "dlopen libGLESv2.so.2 failed: %s", dlerror());
        return false;
    }
    LOAD_SYM(g->lib, g->get_error, "glGetError");
    LOAD_SYM(g->lib, g->get_string, "glGetString");
    LOAD_SYM(g->lib, g->viewport, "glViewport");
    LOAD_SYM(g->lib, g->disable, "glDisable");
    LOAD_SYM(g->lib, g->clear_color, "glClearColor");
    LOAD_SYM(g->lib, g->clear, "glClear");
    LOAD_SYM(g->lib, g->gen_textures, "glGenTextures");
    LOAD_SYM(g->lib, g->delete_textures, "glDeleteTextures");
    LOAD_SYM(g->lib, g->active_texture, "glActiveTexture");
    LOAD_SYM(g->lib, g->bind_texture, "glBindTexture");
    LOAD_SYM(g->lib, g->tex_parameteri, "glTexParameteri");
    LOAD_SYM(g->lib, g->tex_image_2d, "glTexImage2D");
    LOAD_SYM(g->lib, g->gen_framebuffers, "glGenFramebuffers");
    LOAD_SYM(g->lib, g->delete_framebuffers, "glDeleteFramebuffers");
    LOAD_SYM(g->lib, g->bind_framebuffer, "glBindFramebuffer");
    LOAD_SYM(g->lib, g->framebuffer_texture_2d, "glFramebufferTexture2D");
    LOAD_SYM(g->lib, g->check_framebuffer_status, "glCheckFramebufferStatus");
    LOAD_SYM(g->lib, g->invalidate_framebuffer, "glInvalidateFramebuffer");
    LOAD_SYM(g->lib, g->create_shader, "glCreateShader");
    LOAD_SYM(g->lib, g->delete_shader, "glDeleteShader");
    LOAD_SYM(g->lib, g->shader_source, "glShaderSource");
    LOAD_SYM(g->lib, g->compile_shader, "glCompileShader");
    LOAD_SYM(g->lib, g->get_shaderiv, "glGetShaderiv");
    LOAD_SYM(g->lib, g->get_shader_info_log, "glGetShaderInfoLog");
    LOAD_SYM(g->lib, g->create_program, "glCreateProgram");
    LOAD_SYM(g->lib, g->delete_program, "glDeleteProgram");
    LOAD_SYM(g->lib, g->attach_shader, "glAttachShader");
    LOAD_SYM(g->lib, g->link_program, "glLinkProgram");
    LOAD_SYM(g->lib, g->get_programiv, "glGetProgramiv");
    LOAD_SYM(g->lib, g->get_program_info_log, "glGetProgramInfoLog");
    LOAD_SYM(g->lib, g->use_program, "glUseProgram");
    LOAD_SYM(g->lib, g->get_uniform_location, "glGetUniformLocation");
    LOAD_SYM(g->lib, g->uniform1i, "glUniform1i");
    LOAD_SYM(g->lib, g->uniform1f, "glUniform1f");
    LOAD_SYM(g->lib, g->gen_vertex_arrays, "glGenVertexArrays");
    LOAD_SYM(g->lib, g->delete_vertex_arrays, "glDeleteVertexArrays");
    LOAD_SYM(g->lib, g->bind_vertex_array, "glBindVertexArray");
    LOAD_SYM(g->lib, g->draw_arrays, "glDrawArrays");
    LOAD_SYM(g->lib, g->finish, "glFinish");
    LOAD_SYM(g->lib, g->read_pixels, "glReadPixels");
    return true;
}

struct egl_session {
    EGLDisplay display;
    EGLSurface surface;
    EGLContext context;
    bool software;
    char renderer[256];
    char version[128];
    char drm_render_node[128];
};

static bool has_egl_ext(const char *exts, const char *name)
{
    if (!exts || !name)
        return false;
    size_t nlen = strlen(name);
    const char *p = exts;
    while ((p = strstr(p, name)) != NULL) {
        bool left_ok = (p == exts || p[-1] == ' ');
        bool right_ok = (p[nlen] == '\0' || p[nlen] == ' ');
        if (left_ok && right_ok)
            return true;
        p += nlen;
    }
    return false;
}

static void query_drm_node(struct egl_api *e, EGLDisplay dpy, EGLDeviceEXT dev,
                           char *out, size_t out_sz)
{
    out[0] = '\0';
    if (!e->query_device_string)
        return;
    if (!dev && e->query_display_attrib && dpy != EGL_NO_DISPLAY) {
        EGLAttrib attr = 0;
        if (e->query_display_attrib(dpy, EGL_DEVICE_EXT, &attr))
            dev = (EGLDeviceEXT)(uintptr_t)attr;
    }
    if (!dev)
        return;
    const char *exts = e->query_device_string(dev, EGL_EXTENSIONS);
    const char *node = NULL;
    if (has_egl_ext(exts, "EGL_EXT_device_drm_render_node"))
        node = e->query_device_string(dev, EGL_DRM_RENDER_NODE_FILE_EXT);
    if ((!node || node[0] != '/') && has_egl_ext(exts, "EGL_EXT_device_drm"))
        node = e->query_device_string(dev, EGL_DRM_DEVICE_FILE_EXT);
    if (node && node[0] == '/')
        snprintf(out, out_sz, "%s", node);
    (void)e->get_error();
}

static bool try_open_display(struct egl_api *e, struct gl_api *g, EGLDisplay dpy,
                             EGLDeviceEXT dev, bool dev_software, bool allow_software,
                             struct egl_session *out)
{
    if (dpy == EGL_NO_DISPLAY)
        return false;
    if (!e->initialize(dpy, NULL, NULL))
        return false;
    if (!e->bind_api(EGL_OPENGL_ES_API)) {
        e->terminate(dpy);
        return false;
    }

    const EGLint surface_bits[2] = {0, EGL_PBUFFER_BIT};
    for (int s = 0; s < 2; s++) {
        EGLint cfg_attrs[] = {
            EGL_SURFACE_TYPE, surface_bits[s],
            EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
            EGL_NONE
        };
        EGLConfig cfg = NULL;
        EGLint count = 0;
        if (!e->choose_config(dpy, cfg_attrs, &cfg, 1, &count) || count < 1)
            continue;
        EGLint ctx_attrs[] = {
            EGL_CONTEXT_MAJOR_VERSION, 3,
            EGL_CONTEXT_MINOR_VERSION, 0,
            EGL_NONE
        };
        EGLContext ctx = e->create_context(dpy, cfg, EGL_NO_CONTEXT, ctx_attrs);
        if (ctx == EGL_NO_CONTEXT)
            continue;
        EGLSurface surf = EGL_NO_SURFACE;
        if (surface_bits[s]) {
            EGLint pb_attrs[] = {EGL_WIDTH, 1, EGL_HEIGHT, 1, EGL_NONE};
            surf = e->create_pbuffer(dpy, cfg, pb_attrs);
            if (surf == EGL_NO_SURFACE) {
                e->destroy_context(dpy, ctx);
                continue;
            }
        }
        if (!e->make_current(dpy, surf, surf, ctx)) {
            if (surf != EGL_NO_SURFACE)
                e->destroy_surface(dpy, surf);
            e->destroy_context(dpy, ctx);
            continue;
        }

        const char *rend = (const char *)g->get_string(GL_RENDERER);
        const char *ver = (const char *)g->get_string(GL_VERSION);
        int maj = 0, min = 0;
        bool sw = dev_software || is_software_renderer(rend);
        if (rend && *rend && parse_gles_version(ver, &maj, &min) && maj >= 3
            && (allow_software || !sw)) {
            out->display = dpy;
            out->surface = surf;
            out->context = ctx;
            out->software = sw;
            snprintf(out->renderer, sizeof(out->renderer), "%s", rend);
            snprintf(out->version, sizeof(out->version), "%d.%d", maj, min);
            query_drm_node(e, dpy, dev, out->drm_render_node, sizeof(out->drm_render_node));
            return true;
        }
        e->make_current(dpy, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        if (surf != EGL_NO_SURFACE)
            e->destroy_surface(dpy, surf);
        e->destroy_context(dpy, ctx);
    }
    e->terminate(dpy);
    return false;
}

static bool open_gles3_session(struct egl_api *e, struct gl_api *g, bool allow_software,
                               struct egl_session *out, char *err, size_t err_sz)
{
    memset(out, 0, sizeof(*out));
    EGLDeviceEXT devices[16];
    EGLint ndev = 0;
    bool dev_sw[16] = {0};

    if (e->get_platform_display && e->query_devices) {
        EGLint count = 0;
        if (e->query_devices(0, NULL, &count) && count > 0) {
            if (count > 16)
                count = 16;
            if (e->query_devices(count, devices, &ndev)) {
                for (EGLint i = 0; i < ndev; i++) {
                    const char *ext = e->query_device_string
                        ? e->query_device_string(devices[i], EGL_EXTENSIONS) : NULL;
                    dev_sw[i] = ext && strstr(ext, "EGL_MESA_device_software") != NULL;
                }
            }
        }
    }

    /* Pass 1: try hardware-only candidates first (even when allow_software is set). */
    for (int phase = 0; phase < (allow_software ? 2 : 1); phase++) {
        bool permit_sw = (phase == 1);
        for (EGLint i = 0; i < ndev; i++) {
            if (dev_sw[i] && !permit_sw)
                continue;
            EGLDisplay dpy = e->get_platform_display(EGL_PLATFORM_DEVICE_EXT, devices[i], NULL);
            if (try_open_display(e, g, dpy, devices[i], dev_sw[i], permit_sw, out))
                return true;
        }
        if (e->get_platform_display) {
            EGLDisplay dpy = e->get_platform_display(EGL_PLATFORM_SURFACELESS_MESA, NULL, NULL);
            if (try_open_display(e, g, dpy, NULL, false, permit_sw, out))
                return true;
        }
        EGLDisplay def = e->get_display(NULL);
        if (try_open_display(e, g, def, NULL, false, permit_sw, out))
            return true;
    }

    snprintf(err, err_sz, allow_software
             ? "could not initialize any OpenGL ES 3.0 context"
             : "no hardware OpenGL ES 3.0 GPU available (pass --allow-software to test software GL)");
    return false;
}

static GLuint compile_shader(struct gl_api *g, GLenum type, const char *src, char *err, size_t err_sz)
{
    GLuint sh = g->create_shader(type);
    if (!sh) {
        snprintf(err, err_sz, "glCreateShader failed");
        return 0;
    }
    g->shader_source(sh, 1, &src, NULL);
    g->compile_shader(sh);
    GLint ok = 0;
    g->get_shaderiv(sh, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[200] = {0};
        g->get_shader_info_log(sh, (GLsizei)sizeof(log) - 1, NULL, log);
        snprintf(err, err_sz, "shader compile failed: %s", log);
        g->delete_shader(sh);
        return 0;
    }
    return sh;
}

static GLuint make_noise_texture(struct gl_api *g, int size, uint32_t seed)
{
    uint8_t *buf = malloc((size_t)size * (size_t)size * 4u);
    if (!buf)
        return 0;
    uint32_t s = seed;
    for (int y = 0; y < size; y++) {
        for (int x = 0; x < size; x++) {
            uint32_t v = xorshift32(&s);
            size_t o = ((size_t)y * (size_t)size + (size_t)x) * 4u;
            buf[o + 0] = (uint8_t)((v >> 0) ^ (x & 0xFF));
            buf[o + 1] = (uint8_t)((v >> 8) ^ (y & 0xFF));
            buf[o + 2] = (uint8_t)(v >> 16);
            buf[o + 3] = (uint8_t)(v >> 24);
        }
    }
    GLuint tex = 0;
    g->gen_textures(1, &tex);
    g->bind_texture(GL_TEXTURE_2D, tex);
    g->tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    g->tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    g->tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
    g->tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);
    g->tex_image_2d(GL_TEXTURE_2D, 0, GL_RGBA8, size, size, 0, GL_RGBA, GL_UNSIGNED_BYTE, buf);
    free(buf);
    return tex;
}

static uint32_t run_gpu_batch(struct gl_api *g, const GLuint fbos[2], const GLuint fbo_tex[2],
                              int fbo_size, GLint u_phase, int batch, uint64_t *bind_counter)
{
    static const GLenum color_att = GL_COLOR_ATTACHMENT0;
    for (int i = 0; i < batch; i++) {
        uint64_t idx = (*bind_counter)++;
        int src = (int)(idx & 1u);
        int dst = src ^ 1;
        g->bind_framebuffer(GL_FRAMEBUFFER, fbos[dst]);
        /* Tell TBDR GPUs (V3D, Mali, Adreno) we overwrite every pixel so they
         * skip reloading old tiles from DRAM before shading. */
        g->invalidate_framebuffer(GL_FRAMEBUFFER, 1, &color_att);
        g->active_texture(GL_TEXTURE0);
        g->bind_texture(GL_TEXTURE_2D, fbo_tex[src]);
        g->uniform1f(u_phase, (float)(idx & 4095u) * 0.03125f);
        g->draw_arrays(GL_TRIANGLES, 0, 3);
    }
    g->finish();
    uint8_t px[4] = {0};
    g->read_pixels(fbo_size / 2, fbo_size / 2, 1, 1, GL_RGBA, GL_UNSIGNED_BYTE, px);
    return (uint32_t)px[0] | ((uint32_t)px[1] << 8) | ((uint32_t)px[2] << 16) | ((uint32_t)px[3] << 24);
}

struct gpu_result {
    bool ok;
    bool stable;
    bool software;
    char renderer[256];
    char version[128];
    char drm_render_node[128];
    int fbo_size;
    int batch_draws;
    int passes;
    int attempts;
    double other_cpu_cores;
    double pass_mpix_s[MAX_PASSES];
    struct stats stats;
    uint32_t checksum;
    char unstable_reason[192];
    char error[256];
};

static struct gpu_result bench_gpu(bool allow_software, int fbo_size, int passes,
                                   double warmup_ms, double pass_ms,
                                   double max_cv_pct, double max_other_cpu_cores, int retries)
{
    struct gpu_result res = {0};
    res.fbo_size = fbo_size;
    res.passes = passes;
    res.other_cpu_cores = -1.0;
    struct egl_api e = {0};
    struct gl_api g = {0};
    struct egl_session sess = {0};
    GLuint vs = 0, fs = 0, prog = 0, vao = 0;
    GLuint tex0 = 0, tex1 = 0, fbo_tex[2] = {0, 0}, fbos[2] = {0, 0};

    if (!load_egl(&e, res.error, sizeof(res.error)))
        goto done;
    if (!load_gl(&g, res.error, sizeof(res.error)))
        goto done;
    if (!open_gles3_session(&e, &g, allow_software, &sess, res.error, sizeof(res.error)))
        goto done;

    res.software = sess.software;
    snprintf(res.renderer, sizeof(res.renderer), "%s", sess.renderer);
    snprintf(res.version, sizeof(res.version), "%s", sess.version);
    snprintf(res.drm_render_node, sizeof(res.drm_render_node), "%s", sess.drm_render_node);

    vs = compile_shader(&g, GL_VERTEX_SHADER, VS_SRC, res.error, sizeof(res.error));
    fs = vs ? compile_shader(&g, GL_FRAGMENT_SHADER, FS_SRC, res.error, sizeof(res.error)) : 0;
    if (!vs || !fs)
        goto done;

    prog = g.create_program();
    g.attach_shader(prog, vs);
    g.attach_shader(prog, fs);
    g.link_program(prog);
    GLint linked = 0;
    g.get_programiv(prog, GL_LINK_STATUS, &linked);
    if (!linked) {
        char log[200] = {0};
        g.get_program_info_log(prog, (GLsizei)sizeof(log) - 1, NULL, log);
        snprintf(res.error, sizeof(res.error), "program link failed: %s", log);
        goto done;
    }

    tex0 = make_noise_texture(&g, TEX_SIZE, 0x11223344u);
    tex1 = make_noise_texture(&g, TEX_SIZE, 0x55667788u);
    if (!tex0 || !tex1) {
        snprintf(res.error, sizeof(res.error), "failed to allocate benchmark textures");
        goto done;
    }

    g.gen_textures(2, fbo_tex);
    g.gen_framebuffers(2, fbos);
    for (int i = 0; i < 2; i++) {
        g.bind_texture(GL_TEXTURE_2D, fbo_tex[i]);
        g.tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        g.tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        g.tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_REPEAT);
        g.tex_parameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_REPEAT);
        g.tex_image_2d(GL_TEXTURE_2D, 0, GL_RGBA8, fbo_size, fbo_size, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
        g.bind_framebuffer(GL_FRAMEBUFFER, fbos[i]);
        g.framebuffer_texture_2d(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, fbo_tex[i], 0);
        if (g.check_framebuffer_status(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) {
            snprintf(res.error, sizeof(res.error), "framebuffer incomplete");
            goto done;
        }
        g.clear_color(0.25f * (float)(i + 1), 0.35f, 0.45f, 1.0f);
        g.clear(GL_COLOR_BUFFER_BIT);
    }

    g.gen_vertex_arrays(1, &vao);
    g.bind_vertex_array(vao);
    g.viewport(0, 0, fbo_size, fbo_size);
    g.disable(GL_DEPTH_TEST);
    g.disable(GL_BLEND);
    g.disable(GL_CULL_FACE);
    g.use_program(prog);
    g.active_texture(GL_TEXTURE1);
    g.bind_texture(GL_TEXTURE_2D, tex0);
    g.active_texture(GL_TEXTURE2);
    g.bind_texture(GL_TEXTURE_2D, tex1);
    g.uniform1i(g.get_uniform_location(prog, "u_prev"), 0);
    g.uniform1i(g.get_uniform_location(prog, "u_tex0"), 1);
    g.uniform1i(g.get_uniform_location(prog, "u_tex1"), 2);
    GLint u_phase = g.get_uniform_location(prog, "u_phase");

    /* Prime the pipeline once so one-time shader/state compilation does not
     * skew the batch-size calibration below. */
    uint64_t bind_counter = 0;
    uint32_t chk = run_gpu_batch(&g, fbos, fbo_tex, fbo_size, u_phase, 1, &bind_counter);

    /* Adapt batch size (in FBO binds) so each glFinish sync takes ~100 ms
     * (capped to pass_ms / 3 so short --quick passes still run multiple batches). */
    double target_batch_ms = TARGET_BATCH_MS;
    if (pass_ms / 3.0 < target_batch_ms)
        target_batch_ms = pass_ms / 3.0;
    if (target_batch_ms < 10.0)
        target_batch_ms = 10.0;

    int batch = 1;
    for (;;) {
        uint64_t t0 = now_ns();
        chk ^= run_gpu_batch(&g, fbos, fbo_tex, fbo_size, u_phase, batch, &bind_counter);
        double dt_ms = (double)(now_ns() - t0) * 1e-6;
        if (dt_ms >= target_batch_ms * 0.85 || batch >= MAX_GPU_BATCH)
            break;
        int next = batch * 2;
        if (dt_ms > 0.25) {
            int est = (int)((double)batch * (target_batch_ms / dt_ms) + 0.5);
            if (est > batch)
                next = est;
        }
        if (next > MAX_GPU_BATCH)
            next = MAX_GPU_BATCH;
        batch = next;
    }

    /* Untimed warmup to finish shader compilation and ramp GPU clocks. */
    uint64_t warm_end = now_ns() + (uint64_t)(warmup_ms * 1e6);
    while (now_ns() < warm_end)
        chk ^= run_gpu_batch(&g, fbos, fbo_tex, fbo_size, u_phase, batch, &bind_counter);

    /* Re-check batch duration at hot boost clocks so a ramped GPU still stays
     * near target_batch_ms per glFinish sync. */
    if (batch < MAX_GPU_BATCH) {
        uint64_t t0 = now_ns();
        chk ^= run_gpu_batch(&g, fbos, fbo_tex, fbo_size, u_phase, batch, &bind_counter);
        double dt_ms = (double)(now_ns() - t0) * 1e-6;
        if (dt_ms > 0.25 && dt_ms < target_batch_ms * 0.5) {
            int est = (int)((double)batch * (target_batch_ms / dt_ms) + 0.5);
            if (est > MAX_GPU_BATCH)
                est = MAX_GPU_BATCH;
            if (est > batch)
                batch = est;
        }
    }
    res.batch_draws = batch;

    const double mpix_per_bind = ((double)fbo_size * (double)fbo_size) * 1e-6 * (double)LAYERS_PER_DRAW;
    struct stats best_stats = {0};
    double best_passes[MAX_PASSES] = {0};
    double best_other_cores = -1.0;
    uint32_t best_chk = 0;
    bool any_best = false;

    for (int attempt = 1; attempt <= 1 + retries; attempt++) {
        res.attempts = attempt;
        double cur_passes[MAX_PASSES] = {0};
        struct load_sample load0 = load_begin();
        for (int p = 0; p < passes; p++) {
            uint64_t t0 = now_ns();
            uint64_t target = t0 + (uint64_t)(pass_ms * 1e6);
            uint64_t binds = 0;
            do {
                chk = (chk * 1664525u + 1013904223u)
                    ^ run_gpu_batch(&g, fbos, fbo_tex, fbo_size, u_phase, batch, &bind_counter);
                binds += (uint64_t)batch;
            } while (now_ns() < target);
            double secs = (double)(now_ns() - t0) * 1e-9;
            cur_passes[p] = ((double)binds * mpix_per_bind) / (secs > 0.0 ? secs : 1e-9);
        }
        double other_cores = load_end_other_cores(load0);
        struct stats st = summarize(cur_passes, passes);
        bool cv_bad = (passes > 1 && st.cv_pct > max_cv_pct);
        bool other_bad = (other_cores >= 0.0 && other_cores > max_other_cpu_cores);
        bool stable = !cv_bad && !other_bad;
        if (stable || !any_best || st.cv_pct < best_stats.cv_pct) {
            best_stats = st;
            memcpy(best_passes, cur_passes, sizeof(best_passes));
            best_other_cores = other_cores;
            best_chk = chk;
            any_best = true;
            res.stable = stable;
        }
        if (stable)
            break;
        if (attempt <= retries)
            usleep(RETRY_SLEEP_US);
    }

    GLenum gl_err = g.get_error();
    if (gl_err != GL_NO_ERROR) {
        snprintf(res.error, sizeof(res.error), "GL error 0x%x during benchmark", gl_err);
        goto done;
    }
    memcpy(res.pass_mpix_s, best_passes, sizeof(res.pass_mpix_s));
    res.stats = best_stats;
    res.other_cpu_cores = best_other_cores;
    res.checksum = best_chk;
    if (!res.stable) {
        bool cv_bad = (passes > 1 && res.stats.cv_pct > max_cv_pct);
        bool other_bad = (res.other_cpu_cores >= 0.0 && res.other_cpu_cores > max_other_cpu_cores);
        size_t pos = 0;
        if (cv_bad)
            pos += (size_t)snprintf(res.unstable_reason + pos, sizeof(res.unstable_reason) - pos,
                                    "cv %.2f%% > %.1f%%", res.stats.cv_pct, max_cv_pct);
        if (other_bad)
            snprintf(res.unstable_reason + pos, sizeof(res.unstable_reason) - pos,
                     "%sother_cpu %.2f cores > %.2f", pos ? "; " : "",
                     res.other_cpu_cores, max_other_cpu_cores);
    }
    res.ok = true;

done:
    if (sess.display) {
        if (vao) g.delete_vertex_arrays(1, &vao);
        if (fbos[0] || fbos[1]) g.delete_framebuffers(2, fbos);
        if (fbo_tex[0] || fbo_tex[1]) g.delete_textures(2, fbo_tex);
        if (tex0) g.delete_textures(1, &tex0);
        if (tex1) g.delete_textures(1, &tex1);
        if (prog) g.delete_program(prog);
        if (vs) g.delete_shader(vs);
        if (fs) g.delete_shader(fs);
        e.make_current(sess.display, EGL_NO_SURFACE, EGL_NO_SURFACE, EGL_NO_CONTEXT);
        if (sess.surface != EGL_NO_SURFACE)
            e.destroy_surface(sess.display, sess.surface);
        if (sess.context != EGL_NO_CONTEXT)
            e.destroy_context(sess.display, sess.context);
        e.terminate(sess.display);
    }
    if (g.lib) dlclose(g.lib);
    if (e.lib) dlclose(e.lib);
    return res;
}

/* ── CLI & JSON output ─────────────────────────────────────────────────── */

static void print_passes(const double *passes, int n)
{
    putchar('[');
    for (int i = 0; i < n; i++) {
        if (i) fputs(", ", stdout);
        printf("%.2f", passes[i]);
    }
    putchar(']');
}

static void print_int_array(const int *vals, int n)
{
    putchar('[');
    for (int i = 0; i < n; i++) {
        if (i) fputs(", ", stdout);
        printf("%d", vals[i]);
    }
    putchar(']');
}

static bool parse_int_arg(const char *s, int min_v, int max_v, int *out)
{
    if (!s || !*s)
        return false;
    errno = 0;
    char *end = NULL;
    long v = strtol(s, &end, 10);
    if (errno || end == s || *end != '\0' || v < min_v || v > max_v)
        return false;
    *out = (int)v;
    return true;
}

static bool parse_double_arg(const char *s, double min_v, double max_v, double *out)
{
    if (!s || !*s)
        return false;
    errno = 0;
    char *end = NULL;
    double v = strtod(s, &end);
    if (errno || end == s || *end != '\0' || !isfinite(v) || v < min_v || v > max_v)
        return false;
    *out = v;
    return true;
}

static void usage(FILE *out)
{
    fprintf(out,
            "Usage: couchmix-hw-bench [options]\n"
            "  --allow-software         allow software GLES renderers (llvmpipe/softpipe)\n"
            "  --cpu-only               skip GPU benchmark\n"
            "  --gpu-only               skip CPU benchmarks\n"
            "  --quick                  fast smoke run (100ms warmup, 3 x 100ms passes, 0 retries)\n"
            "  --fbo-size N             GPU FBO dimension: 256, 512, 1024, or 2048 (default %d)\n"
            "  --passes N               timed passes per workload (1..%d, default 5)\n"
            "  --pass-ms N              target ms per pass (50..5000, default 500 gpu / 400 cpu)\n"
            "  --warmup-ms N            warmup ms per workload (50..5000, default 500 gpu / 400 cpu)\n"
            "  --max-cv-pct X           stability ceiling for pass CV%% (0..100, default %.1f)\n"
            "  --min-cpu-util-pct X     stability floor for thread CPU%% (0..100, default %.1f)\n"
            "  --max-other-cpu-cores X  stability ceiling for other processes' CPU cores (0..100, default %.2f)\n"
            "  --retries N              retry count per unstable workload (0..5, default 1)\n"
            "  --strict                 exit with status 3 if any workload remains unstable\n",
            DEFAULT_FBO_SIZE, MAX_PASSES, DEFAULT_MAX_CV_PCT, DEFAULT_MIN_CPU_UTIL_PCT,
            DEFAULT_MAX_OTHER_CPU_CORES);
}

int main(int argc, char **argv)
{
    bool allow_software = false, cpu_only = false, gpu_only = false, strict = false;
    int passes = 5, fbo_size = DEFAULT_FBO_SIZE, retries = 1;
    int gpu_warmup_ms = 500, gpu_pass_ms = 500;
    int cpu_warmup_ms = 400, cpu_pass_ms = 400;
    double max_cv_pct = DEFAULT_MAX_CV_PCT;
    double min_cpu_util_pct = DEFAULT_MIN_CPU_UTIL_PCT;
    double max_other_cpu_cores = DEFAULT_MAX_OTHER_CPU_CORES;

    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--allow-software")) {
            allow_software = true;
        } else if (!strcmp(argv[i], "--cpu-only")) {
            cpu_only = true;
        } else if (!strcmp(argv[i], "--gpu-only")) {
            gpu_only = true;
        } else if (!strcmp(argv[i], "--strict")) {
            strict = true;
        } else if (!strcmp(argv[i], "--quick")) {
            passes = 3;
            retries = 0;
            gpu_warmup_ms = gpu_pass_ms = 100;
            cpu_warmup_ms = cpu_pass_ms = 100;
        } else if (!strcmp(argv[i], "--fbo-size") && i + 1 < argc) {
            if (!parse_int_arg(argv[++i], 256, 2048, &fbo_size)
                || (fbo_size != 256 && fbo_size != 512 && fbo_size != 1024 && fbo_size != 2048)) {
                fprintf(stderr, "invalid --fbo-size (choose 256, 512, 1024, or 2048)\n");
                return 2;
            }
        } else if (!strcmp(argv[i], "--passes") && i + 1 < argc) {
            if (!parse_int_arg(argv[++i], 1, MAX_PASSES, &passes)) {
                fprintf(stderr, "invalid --passes\n");
                return 2;
            }
        } else if (!strcmp(argv[i], "--pass-ms") && i + 1 < argc) {
            int ms = 0;
            if (!parse_int_arg(argv[++i], 50, 5000, &ms)) {
                fprintf(stderr, "invalid --pass-ms\n");
                return 2;
            }
            gpu_pass_ms = cpu_pass_ms = ms;
        } else if (!strcmp(argv[i], "--warmup-ms") && i + 1 < argc) {
            int ms = 0;
            if (!parse_int_arg(argv[++i], 50, 5000, &ms)) {
                fprintf(stderr, "invalid --warmup-ms\n");
                return 2;
            }
            gpu_warmup_ms = cpu_warmup_ms = ms;
        } else if (!strcmp(argv[i], "--max-cv-pct") && i + 1 < argc) {
            if (!parse_double_arg(argv[++i], 0.0, 100.0, &max_cv_pct)) {
                fprintf(stderr, "invalid --max-cv-pct\n");
                return 2;
            }
        } else if (!strcmp(argv[i], "--min-cpu-util-pct") && i + 1 < argc) {
            if (!parse_double_arg(argv[++i], 0.0, 100.0, &min_cpu_util_pct)) {
                fprintf(stderr, "invalid --min-cpu-util-pct\n");
                return 2;
            }
        } else if (!strcmp(argv[i], "--max-other-cpu-cores") && i + 1 < argc) {
            if (!parse_double_arg(argv[++i], 0.0, 100.0, &max_other_cpu_cores)) {
                fprintf(stderr, "invalid --max-other-cpu-cores\n");
                return 2;
            }
        } else if (!strcmp(argv[i], "--retries") && i + 1 < argc) {
            if (!parse_int_arg(argv[++i], 0, 5, &retries)) {
                fprintf(stderr, "invalid --retries\n");
                return 2;
            }
        } else if (!strcmp(argv[i], "-h") || !strcmp(argv[i], "--help")) {
            usage(stdout);
            return 0;
        } else {
            fprintf(stderr, "unknown argument: %s\n", argv[i]);
            usage(stderr);
            return 2;
        }
    }

    if (cpu_only && gpu_only) {
        fprintf(stderr, "cannot combine --cpu-only and --gpu-only\n");
        return 2;
    }

    long ncpu = sysconf(_SC_NPROCESSORS_ONLN);
    int online_cpus = ncpu > 0 ? (int)ncpu : 1;
    int multi_threads = online_cpus < 4 ? online_cpus : 4;

    uint64_t t_start = now_ns();
    struct gpu_result gpu = {0};
    struct cpu_result cpu1 = {0}, cpu4 = {0};

    if (!cpu_only) {
        gpu = bench_gpu(allow_software, fbo_size, passes, (double)gpu_warmup_ms,
                        (double)gpu_pass_ms, max_cv_pct, max_other_cpu_cores, retries);
        if (!gpu.ok) {
            fprintf(stderr, "hw_bench gpu: %s\n", gpu.error);
            return 1;
        }
    }
    if (!gpu_only) {
        cpu1 = bench_cpu(1, passes, (double)cpu_warmup_ms, (double)cpu_pass_ms,
                         max_cv_pct, min_cpu_util_pct, max_other_cpu_cores, retries);
        if (!cpu1.ok) {
            fprintf(stderr, "hw_bench cpu_1t: %s\n", cpu1.error);
            return 1;
        }
        cpu4 = bench_cpu(multi_threads, passes, (double)cpu_warmup_ms, (double)cpu_pass_ms,
                         max_cv_pct, min_cpu_util_pct, max_other_cpu_cores, retries);
        if (!cpu4.ok) {
            fprintf(stderr, "hw_bench cpu_4t: %s\n", cpu4.error);
            return 1;
        }
    }

    double elapsed_s = (double)(now_ns() - t_start) * 1e-9;
    bool all_stable = (cpu_only || gpu.stable) && (gpu_only || (cpu1.stable && cpu4.stable));

    fputs("{\n", stdout);
    printf("  \"bench_version\": %d,\n", BENCH_VERSION);
    printf("  \"online_cpus\": %d,\n", online_cpus);
    printf("  \"elapsed_s\": %.3f,\n", elapsed_s);
    printf("  \"stable\": %s,\n", all_stable ? "true" : "false");
    fputs("  \"unstable_reasons\": [", stdout);
    bool need_comma = false;
    if (!cpu_only && !gpu.stable) {
        char buf[224];
        snprintf(buf, sizeof(buf), "gpu: %s", gpu.unstable_reason);
        json_escape(stdout, buf);
        need_comma = true;
    }
    if (!gpu_only && !cpu1.stable) {
        char buf[224];
        if (need_comma) fputs(", ", stdout);
        snprintf(buf, sizeof(buf), "cpu_1t: %s", cpu1.unstable_reason);
        json_escape(stdout, buf);
        need_comma = true;
    }
    if (!gpu_only && !cpu4.stable) {
        char buf[224];
        if (need_comma) fputs(", ", stdout);
        snprintf(buf, sizeof(buf), "cpu_4t: %s", cpu4.unstable_reason);
        json_escape(stdout, buf);
    }
    fputc(']', stdout);
    if (!cpu_only) {
        fputs(",\n  \"gpu\": {\n", stdout);
        fputs("    \"api\": \"gles\",\n", stdout);
        fputs("    \"version\": ", stdout); json_escape(stdout, gpu.version); fputs(",\n", stdout);
        fputs("    \"renderer\": ", stdout); json_escape(stdout, gpu.renderer); fputs(",\n", stdout);
        fputs("    \"drm_render_node\": ", stdout);
        if (gpu.drm_render_node[0])
            json_escape(stdout, gpu.drm_render_node);
        else
            fputs("null", stdout);
        fputs(",\n", stdout);
        printf("    \"software\": %s,\n", gpu.software ? "true" : "false");
        printf("    \"fbo_size\": %d,\n", gpu.fbo_size);
        printf("    \"layers_per_draw\": %d,\n", LAYERS_PER_DRAW);
        printf("    \"batch_draws\": %d,\n", gpu.batch_draws);
        printf("    \"attempts\": %d,\n", gpu.attempts);
        printf("    \"stable\": %s,\n", gpu.stable ? "true" : "false");
        if (gpu.other_cpu_cores >= 0.0)
            printf("    \"other_cpu_cores\": %.2f,\n", gpu.other_cpu_cores);
        printf("    \"best_mpix_s\": %.2f,\n", gpu.stats.best);
        printf("    \"median_mpix_s\": %.2f,\n", gpu.stats.median);
        printf("    \"cv_pct\": %.2f,\n", gpu.stats.cv_pct);
        fputs("    \"passes_mpix_s\": ", stdout); print_passes(gpu.pass_mpix_s, gpu.passes); fputs(",\n", stdout);
        printf("    \"checksum\": \"0x%08x\"\n", gpu.checksum);
        fputs("  }", stdout);
    }
    if (!gpu_only) {
        fputs(",\n  \"cpu_1t\": {\n", stdout);
        printf("    \"threads\": %d,\n", cpu1.threads);
        fputs("    \"pinned_cpus\": ", stdout); print_int_array(cpu1.pinned_cpus, cpu1.pinned_count); fputs(",\n", stdout);
        printf("    \"attempts\": %d,\n", cpu1.attempts);
        printf("    \"stable\": %s,\n", cpu1.stable ? "true" : "false");
        printf("    \"cpu_util_pct\": %.2f,\n", cpu1.cpu_util_pct);
        if (cpu1.other_cpu_cores >= 0.0)
            printf("    \"other_cpu_cores\": %.2f,\n", cpu1.other_cpu_cores);
        printf("    \"best_chunks_s\": %.2f,\n", cpu1.stats.best);
        printf("    \"median_chunks_s\": %.2f,\n", cpu1.stats.median);
        printf("    \"cv_pct\": %.2f,\n", cpu1.stats.cv_pct);
        fputs("    \"passes_chunks_s\": ", stdout); print_passes(cpu1.pass_rates, cpu1.passes); fputs(",\n", stdout);
        printf("    \"checksum\": \"0x%016llx\"\n", (unsigned long long)cpu1.checksum);
        fputs("  },\n", stdout);
        fputs("  \"cpu_4t\": {\n", stdout);
        printf("    \"threads\": %d,\n", cpu4.threads);
        fputs("    \"pinned_cpus\": ", stdout); print_int_array(cpu4.pinned_cpus, cpu4.pinned_count); fputs(",\n", stdout);
        printf("    \"attempts\": %d,\n", cpu4.attempts);
        printf("    \"stable\": %s,\n", cpu4.stable ? "true" : "false");
        printf("    \"cpu_util_pct\": %.2f,\n", cpu4.cpu_util_pct);
        if (cpu4.other_cpu_cores >= 0.0)
            printf("    \"other_cpu_cores\": %.2f,\n", cpu4.other_cpu_cores);
        printf("    \"best_chunks_s\": %.2f,\n", cpu4.stats.best);
        printf("    \"median_chunks_s\": %.2f,\n", cpu4.stats.median);
        printf("    \"cv_pct\": %.2f,\n", cpu4.stats.cv_pct);
        fputs("    \"passes_chunks_s\": ", stdout); print_passes(cpu4.pass_rates, cpu4.passes); fputs(",\n", stdout);
        printf("    \"checksum\": \"0x%016llx\"\n", (unsigned long long)cpu4.checksum);
        fputs("  }", stdout);
    }
    fputs("\n}\n", stdout);
    return (strict && !all_stable) ? 3 : 0;
}
