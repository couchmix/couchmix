/* Optional crash traces for dynamically linked games. */
#define _GNU_SOURCE
#include <fcntl.h>
#include <link.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <ucontext.h>
#include <unistd.h>

#if defined(__aarch64__) || defined(__x86_64__)
static struct { uintptr_t begin, end, offset; } game_text[16];
static int game_text_count;
static int development;

static int executable_text(struct dl_phdr_info *info, size_t size, void *data)
{
    (void)size;
    (void)data;
    if (info->dlpi_name && *info->dlpi_name)
        return 0;
    for (int i = 0; i < info->dlpi_phnum && game_text_count < 16; i++) {
        const ElfW(Phdr) *p = &info->dlpi_phdr[i];
        if (p->p_type != PT_LOAD || !(p->p_flags & PF_X))
            continue;
        game_text[game_text_count].begin = info->dlpi_addr + p->p_vaddr;
        /* addr2line expects ELF virtual addresses. Store reports use file
         * offsets even for non-PIE executables with a fixed load address. */
        game_text[game_text_count].offset = development ? p->p_vaddr : p->p_offset;
        game_text[game_text_count++].end = info->dlpi_addr + p->p_vaddr + p->p_memsz;
    }
    return 1;
}

static int crash_log_fd = -1;
static dev_t crash_log_dev;
static ino_t crash_log_ino;
static char crash_prefix[2200];
static size_t crash_prefix_len;

static char *append_hex(char *out, uintptr_t offset)
{
    for (int shift = (int)sizeof(offset) * 8 - 4; shift >= 0; shift -= 4)
        *out++ = "0123456789abcdef"[(offset >> shift) & 15];
    return out;
}

static char *append_game_pc(char *out, uintptr_t pc)
{
    for (int i = 0; i < game_text_count; ++i) {
        if (pc < game_text[i].begin || pc >= game_text[i].end)
            continue;
        *out++ = ' ';
        return append_hex(out, pc - game_text[i].begin + game_text[i].offset);
    }
    return out;
}

/* Crash path: no stdio, allocator or dynamic loader lock. Read the kernel's
 * current mappings, including drivers dlopen'd after the constructor ran. */
static uintptr_t read_hex(const char **text)
{
    uintptr_t value = 0;
    for (;;) {
        char c = **text;
        if (c >= '0' && c <= '9')
            value = value * 16 + (c - '0');
        else if (c >= 'a' && c <= 'f')
            value = value * 16 + (c - 'a' + 10);
        else
            return value;
        (*text)++;
    }
}

static size_t library_name_length(const char *name)
{
    const char *version = NULL;
    size_t length = 0;
    for (; name[length]; ++length) {
        char c = name[length];
        if (length >= 96 || !((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                              (c >= '0' && c <= '9') || c == '_' || c == '+' || c == '-' || c == '.' || c == '~'))
            return 0;
        if (c == '.' && name[length + 1] == 's' && name[length + 2] == 'o')
            version = name + length + 3;
    }
    if (!version || name[0] == '.')
        return 0;
    while (*version) {
        if (*version++ != '.' || *version < '0' || *version > '9')
            return 0;
        while (*version >= '0' && *version <= '9')
            ++version;
    }
    return length;
}

static char *append_mapping(char *out, uintptr_t pc, const char *row)
{
    uintptr_t begin = read_hex(&row);
    if (*row++ != '-' || pc < begin || pc >= read_hex(&row))
        return out;
    /* End of address range, " r-xp ", file offset, device, inode, path. */
    if (strlen(row) < 7 || row[3] != 'x')
        return out;
    row += 6;
    uintptr_t offset = read_hex(&row);
    const char *slash = strrchr(row, '/');
    size_t length = slash ? library_name_length(slash + 1) : 0;
    if (!length)
        return out;
    static const char marker[] = "\ncouchmix-fault-lib: ";
    memcpy(out, marker, sizeof marker - 1);
    out += sizeof marker - 1;
    memcpy(out, slash + 1, length);
    out += length;
    *out++ = ' ';
    *out++ = '0';
    *out++ = 'x';
    return append_hex(out, pc - begin + offset);
}

static char *append_fault_lib(char *out, uintptr_t pc)
{
    int fd = open("/proc/self/maps", O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return out;
    char chunk[2048], row[1024];
    size_t used = 0;
    /* Bound reads even as other threads remap memory. Discard overlong rows
     * in full so a truncated pathname cannot be mistaken for a basename. */
    for (int pass = 0; pass < 2048; ++pass) {
        ssize_t n = read(fd, chunk, sizeof chunk);
        if (n <= 0)
            break;
        for (ssize_t i = 0; i < n; ++i) {
            if (chunk[i] != '\n') {
                if (used < sizeof row)
                    row[used++] = chunk[i];
                continue;
            }
            if (used < sizeof row) {
                row[used] = '\0';
                char *end = append_mapping(out, pc, row);
                if (end != out) {
                    close(fd);
                    return end;
                }
            }
            used = 0;
        }
    }
    close(fd);
    return out;
}

static void crash_trace(int signum, siginfo_t *info, void *context)
{
    (void)info;
    ucontext_t *ctx = context;
#if defined(__aarch64__)
    uintptr_t pc = ctx->uc_mcontext.pc, fp = ctx->uc_mcontext.regs[29], sp = ctx->uc_mcontext.sp;
    uintptr_t lr = ctx->uc_mcontext.regs[30];
#else
    uintptr_t pc = ctx->uc_mcontext.gregs[REG_RIP], fp = ctx->uc_mcontext.gregs[REG_RBP];
    uintptr_t sp = ctx->uc_mcontext.gregs[REG_RSP];
#endif
    /* Up to 25 PCs and a single library name + offset, in one log write. */
    char line[sizeof crash_prefix + 25 * 17 + 160];
    memcpy(line, crash_prefix, crash_prefix_len);
    char *start = line + crash_prefix_len;
    char *end = append_game_pc(start, pc);
    int library_fault = !development && end == start;
    uintptr_t recorded_lr = 0;
#if defined(__aarch64__)
    if (end == start && lr) {
        end = append_game_pc(end, lr - 1);
        if (end > start)
            recorded_lr = lr;
    }
#endif
    /* The kernel validates the source address on write. A corrupt frame or
     * a module without frame pointers ends the walk without another fault. */
    int fds[2];
    if (pipe2(fds, O_CLOEXEC) == 0) {
        for (int i = 0; i < 24 && fp && fp >= sp && fp - sp < (32u << 20) &&
                                fp % sizeof(uintptr_t) == 0; ++i) {
            uintptr_t frame[2];
            if (write(fds[1], (const void *)fp, sizeof frame) != sizeof frame ||
                read(fds[0], frame, sizeof frame) != sizeof frame)
                break;
            if (frame[1] && !(i == 0 && frame[1] == recorded_lr))
                end = append_game_pc(end, frame[1] - 1);  /* the calling instruction */
            if (frame[0] <= fp)
                break;
            fp = frame[0];
        }
        close(fds[0]);
        close(fds[1]);
    }
    if (library_fault)
        end = append_fault_lib(end, pc);
    if (end > start) {
        *end++ = '\n';
        /* An engine may have closed inherited descriptors and reused this
         * number for a save or socket. Pin what it denotes before checking. */
        int fd = fcntl(crash_log_fd, F_DUPFD_CLOEXEC, 3);
        if (fd >= 0) {
            struct stat status;
            if (fstat(fd, &status) == 0 && S_ISREG(status.st_mode) &&
                status.st_dev == crash_log_dev && status.st_ino == crash_log_ino)
                (void)!write(fd, line, (size_t)(end - line));
            close(fd);
        }
    }
    /* SA_RESETHAND only applies when the kernel invoked us directly. An
     * engine can also call us through its saved previous handler. */
    struct sigaction dfl = {.sa_handler = SIG_DFL};
    sigemptyset(&dfl.sa_mask);
    if (sigaction(signum, &dfl, NULL) < 0 || raise(signum) != 0)
        _exit(128 + signum);
}

static void identify_dev_executable(void)
{
    struct stat status;
    char executable[1024];
    ssize_t length = readlink("/proc/self/exe", executable, sizeof executable);
    int binary_fd = open("/proc/self/exe", O_RDONLY | O_CLOEXEC);
    if (binary_fd >= 0 && fstat(binary_fd, &status) == 0) {
        crash_prefix_len = snprintf(crash_prefix, sizeof crash_prefix,
                                    "\ncouchmix-executable: %llx %llx ",
                                    (unsigned long long)status.st_dev,
                                    (unsigned long long)status.st_ino);
        if (length > 5 && length < (ssize_t)sizeof executable && !memcmp(executable, "/app/", 5)) {
            for (ssize_t i = 5; i < length; ++i) {
                unsigned char byte = (unsigned char)executable[i];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte >> 4];
                crash_prefix[crash_prefix_len++] = "0123456789abcdef"[byte & 15];
            }
        }
    }
    if (binary_fd >= 0)
        close(binary_fd);
}

static void install_crash_trace(void)
{
    /* The supervisor appends to a regular run log. Keep that descriptor if
     * the game closes stderr or redirects it into a pipe with no reader. */
    struct stat status;
    if (fstat(STDERR_FILENO, &status) < 0 || !S_ISREG(status.st_mode))
        return;
    crash_log_fd = fcntl(STDERR_FILENO, F_DUPFD_CLOEXEC, 3);
    if (crash_log_fd < 0)
        return;
    crash_log_dev = status.st_dev;
    crash_log_ino = status.st_ino;
    if (development)
        identify_dev_executable();
    static const char marker[] = "\ncouchmix-backtrace:";
    memcpy(crash_prefix + crash_prefix_len, marker, sizeof marker - 1);
    crash_prefix_len += sizeof marker - 1;
    static char emergency_stack[64 * 1024];
    stack_t previous, emergency = {.ss_sp = emergency_stack, .ss_size = sizeof emergency_stack};
    if (sigaltstack(NULL, &previous) == 0 && (previous.ss_flags & SS_DISABLE))
        sigaltstack(&emergency, NULL);
    int fatal[] = {SIGSEGV, SIGBUS, SIGILL, SIGFPE, SIGABRT};
    struct sigaction action = {.sa_sigaction = crash_trace, .sa_flags = SA_SIGINFO | SA_RESETHAND | SA_ONSTACK};
    sigemptyset(&action.sa_mask);
    for (size_t i = 0; i < sizeof fatal / sizeof fatal[0]; ++i) {
        struct sigaction existing;
        if (sigaction(fatal[i], NULL, &existing) == 0 && existing.sa_handler == SIG_DFL)
            sigaction(fatal[i], &action, NULL);
    }
}
#endif

__attribute__((constructor)) static void shim_init(void)
{
    const char *dev = getenv("COUCHMIX_DEV_TRACE");
    int dev_trace = dev && strcmp(dev, "1") == 0;
    if (dev_trace)
        setvbuf(stdout, NULL, _IOLBF, 0);
#if defined(__aarch64__) || defined(__x86_64__)
    const char *trace = getenv("COUCHMIX_CRASH_TRACE");
    development = dev_trace;
    if (!development && (!trace || strcmp(trace, "1") != 0))
        return;
    dl_iterate_phdr(executable_text, NULL);
    install_crash_trace();
#endif
}
