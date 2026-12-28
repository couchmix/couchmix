/* Exercise the actual proxy binary with independent Wayland wire endpoints. */
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <unistd.h>

#define HEADER(op, nwords) (((uint32_t)(nwords) * 4u << 16) | (op))

static int executable_child, client_listener, server_listener, notify_fd, control_fd;
static char dir[] = "/tmp/couchmix-wlproxy-XXXXXX";
static struct sockaddr_un client_addr = {.sun_family = AF_UNIX};
static struct sockaddr_un server_addr = {.sun_family = AF_UNIX};

static void write_all(int fd, const void *buf, size_t size)
{
    const char *p = buf;
    while (size) {
        ssize_t n = write(fd, p, size);
        assert(n > 0);
        p += n;
        size -= n;
    }
}

static void read_all(int fd, void *buf, size_t size)
{
    char *p = buf;
    while (size) {
        ssize_t n = read(fd, p, size);
        assert(n > 0);
        p += n;
        size -= n;
    }
}

static void expect(int fd, const void *buf, size_t size)
{
    uint8_t observed[65536];
    assert(size <= sizeof(observed));
    read_all(fd, observed, size);
    assert(!memcmp(observed, buf, size));
}

static void send_frame(int src, int dst, const uint32_t *message)
{
    size_t size = message[1] >> 16;
    write_all(src, message, size);
    expect(dst, message, size);
}

#define TRANSMIT(src, dst, ...) send_frame(src, dst, (uint32_t[]){__VA_ARGS__})
#define EMIT(src, ...) do { const uint32_t m[] = {__VA_ARGS__}; write_all(src, m, sizeof(m)); } while (0)

static void quiet(int fd)
{
    struct pollfd p = {.fd = fd, .events = POLLIN};
    assert(poll(&p, 1, 35) == 0);
}

static int make_listener(struct sockaddr_un *addr)
{
    int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    assert(fd >= 0);
    assert(!bind(fd, (struct sockaddr *)addr, sizeof(*addr)));
    assert(!listen(fd, 16));
    return fd;
}

static void start(const char *proxy, int policy)
{
    int notify[2], control[2];
    assert(pipe2(notify, O_CLOEXEC) == 0 && pipe2(control, O_CLOEXEC) == 0);
    client_listener = make_listener(&client_addr);
    server_listener = make_listener(&server_addr);
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        char l[16], n[16], c[16];
        assert(fcntl(client_listener, F_SETFD, 0) == 0);
        assert(fcntl(notify[1], F_SETFD, 0) == 0);
        assert(fcntl(control[0], F_SETFD, 0) == 0);
        snprintf(l, sizeof(l), "%d", client_listener);
        snprintf(n, sizeof(n), "%d", notify[1]);
        snprintf(c, sizeof(c), "%d", control[0]);
        if (policy == 3)
            execl(proxy, proxy, "--listen-fd", l, "--upstream", server_addr.sun_path,
                  "--control-fd", c, "--notify-fd", n, "--app-id", "couchmix-prepare",
                  "--hide-cursor", "--fullscreen", "--prepare", (char *)NULL);
        else if (policy)
            execl(proxy, proxy, "--listen-fd", l, "--upstream", server_addr.sun_path,
                  "--control-fd", c, "--notify-fd", n, "--app-id", "couchmix-game",
                  "--hide-cursor", "--fullscreen", policy == 2 ? NULL : "--hide-scale",
                  (char *)NULL);
        else execl(proxy, proxy, "--listen-fd", l, "--upstream", server_addr.sun_path,
              "--control-fd", c, "--notify-fd", n, (char *)NULL);
        _exit(127);
    }
    executable_child = pid;
    close(client_listener);
    close(notify[1]);
    close(control[0]);
    notify_fd = notify[0];
    control_fd = control[1];
}

static void pair(int *client, int *server)
{
    *client = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    assert(*client >= 0);
    assert(!connect(*client, (struct sockaddr *)&client_addr, sizeof(client_addr)));
    *server = accept4(server_listener, NULL, NULL, SOCK_CLOEXEC);
    assert(*server >= 0);
}

static void stop_proxy(void)
{
    int status;
    close(control_fd);
    assert(waitpid(executable_child, &status, 0) == executable_child);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    close(notify_fd);
    close(server_listener);
    assert(!unlink(client_addr.sun_path) && !unlink(server_addr.sun_path));
}

static void send_fds(int socket_fd, const void *bytes, size_t size, int fd, unsigned count)
{
    struct iovec iov = {(void *)bytes, size};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(253 * sizeof(int))]; } ancillary = {.bytes = {0}};
    assert(count && count <= 253);
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = &ancillary,
                         .msg_controllen = CMSG_SPACE(count * sizeof(int))};
    struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
    hdr->cmsg_level = SOL_SOCKET;
    hdr->cmsg_type = SCM_RIGHTS;
    hdr->cmsg_len = CMSG_LEN(count * sizeof(int));
    int *fds = (void *)CMSG_DATA(hdr);
    for (unsigned i = 0; i < count; i++) fds[i] = fd;
    assert(sendmsg(socket_fd, &msg, 0) == (ssize_t)size);
}

static void send_fd(int socket_fd, const void *bytes, size_t size, int fd)
{
    send_fds(socket_fd, bytes, size, fd, 1);
}

static void fd_roundtrip(int src, int dst)
{
    int pipefd[2], received;
    const uint32_t message[] = {100, HEADER(9, 3), 0x66666666};
    assert(pipe(pipefd) == 0);
    send_fd(src, message, 3, pipefd[1]);
    close(pipefd[1]);
    quiet(dst); /* the incomplete Wayland header is buffered */
    write_all(src, (const char *)message + 3, sizeof(message) - 3);
    uint32_t actual[3];
    struct iovec iov = {actual, sizeof(actual)};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } ancillary = {.bytes = {0}};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = &ancillary,
                         .msg_controllen = sizeof(ancillary)};
    assert(recvmsg(dst, &msg, MSG_WAITALL) == sizeof(actual));
    assert(!memcmp(actual, message, sizeof(actual)));
    struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
    assert(hdr && hdr->cmsg_level == SOL_SOCKET && hdr->cmsg_type == SCM_RIGHTS);
    assert(hdr->cmsg_len == CMSG_LEN(sizeof(received)) && !CMSG_NXTHDR(&msg, hdr));
    memcpy(&received, CMSG_DATA(hdr), sizeof(received));
    write_all(received, "fd", 2);
    close(received);
    expect(pipefd[0], "fd", 2);
    char byte;
    assert(read(pipefd[0], &byte, 1) == 0); /* proxy released its copy */
    close(pipefd[0]);
}

static void bind_global(int client, int server, uint32_t id, const char *name, unsigned version)
{
    uint32_t m[64] = {2, 0, id + 100, strlen(name) + 1};
    unsigned padded = (m[3] + 3) / 4;
    assert(6 + padded <= 64);
    memcpy(&m[4], name, m[3]);
    m[4 + padded] = version;
    m[5 + padded] = id;
    m[1] = HEADER(0, 6 + padded);
    send_frame(client, server, m);
}

static void registry(int client, int server)
{
    TRANSMIT(client, server, 1, HEADER(1, 3), 2);
    bind_global(client, server, 3, "wl_compositor", 6);
    bind_global(client, server, 4, "xdg_wm_base", 6);
}

static void map_test(int client, int server)
{
    registry(client, server);
    TRANSMIT(client, server, 3, HEADER(0, 3), 5);
    TRANSMIT(client, server, 3, HEADER(0, 3), 6);
    TRANSMIT(client, server, 4, HEADER(2, 4), 7, 5);
    TRANSMIT(client, server, 7, HEADER(1, 3), 8);
    TRANSMIT(client, server, 6, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 6, HEADER(6, 2)); /* cursor: no toplevel */
    TRANSMIT(client, server, 5, HEADER(6, 2)); /* initial configure */
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(1, 5), 0, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2)); /* attach replaced by NULL */
    quiet(notify_fd);
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));
    expect(notify_fd, "M\n", 2);
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));
    quiet(notify_fd);
    /* Actual input wakes the game. Keyboard focus, frames and keymaps
     * don't. The notification carries no key data and bursts coalesce. */
    bind_global(client, server, 10, "wl_seat", 7);
    TRANSMIT(client, server, 10, HEADER(1, 3), 11);
    TRANSMIT(server, client, 11, HEADER(1, 5), 1, 5, 0);
    quiet(notify_fd);
    TRANSMIT(server, client, 11, HEADER(3, 6), 2, 100, 30, 1);
    expect(notify_fd, "A\n", 2);
    TRANSMIT(server, client, 11, HEADER(3, 6), 3, 120, 30, 0);
    quiet(notify_fd);
    TRANSMIT(client, server, 8, HEADER(0, 2));
    TRANSMIT(server, client, 1, HEADER(1, 3), 8);
    TRANSMIT(client, server, 7, HEADER(1, 3), 8); /* recycled ID */
}

static void backpressure(int client, int server, int other_client, int other_server)
{
    /* Frames larger than a small send buffer, across enough messages to
     * fill even the proxy's queue. The other connection must keep working. */
    uint32_t frame[16383] = {99, HEADER(2, 16383)};
    int buffer = 4096;
    assert(!setsockopt(client, SOL_SOCKET, SO_SNDBUF, &buffer, sizeof(buffer)));
    pid_t writer = fork();
    assert(writer >= 0);
    if (!writer) {
        for (unsigned i = 0; i < 96; i++) {
            frame[2] = i;
            write_all(client, frame, sizeof(frame));
        }
        _exit(0);
    }
    fd_roundtrip(other_client, other_server);
    for (unsigned i = 0; i < 96; i++) {
        frame[2] = i;
        expect(server, frame, sizeof(frame));
    }
    int status;
    assert(waitpid(writer, &status, 0) == writer && status == 0);
}

static void policy_test(const char *proxy, int native)
{
    start(proxy, native ? 2 : 1);
    int a, b;
    pair(&a, &b);
    registry(a, b);
    /* Advertised versions and binds are clamped independently. */
    uint32_t global[8] = {2, HEADER(0, 8), 500, 10};
    memcpy(global + 4, "wl_output", 10);
    global[7] = 99;
    write_all(b, global, sizeof(global));
    global[7] = 4;
    expect(a, global, sizeof(global));
    uint32_t bind[9];
    memcpy(bind, global, sizeof(global));
    bind[1] = HEADER(0, 9);
    bind[7] = 99;
    bind[8] = 10;
    write_all(a, bind, sizeof(bind));
    bind[7] = 4;
    expect(b, bind, sizeof(bind));
    bind_global(a, b, 11, "wl_seat", 8);
    bind_global(a, b, 12, "wp_cursor_shape_manager_v1", 1);
    bind_global(a, b, 13, "wp_fractional_scale_manager_v1", 1);
    TRANSMIT(a, b, 3, HEADER(0, 3), 5);
    TRANSMIT(a, b, 4, HEADER(2, 4), 7, 5);
    TRANSMIT(a, b, 7, HEADER(1, 3), 8);
    uint32_t forced[7] = {8, HEADER(3, 7), 14};
    memcpy(forced + 3, "couchmix-game", 14);
    expect(b, forced, sizeof(forced));
    EMIT(a, 8, HEADER(3, 4), 2, 'x');
    EMIT(a, 8, HEADER(12, 2));
    EMIT(a, 5, HEADER(6, 2));
    expect(b, (uint32_t[]){8, HEADER(11, 3), 0, 5, HEADER(6, 2)}, 20);
    TRANSMIT(a, b, 5, HEADER(1, 5), 101, 0, 0);
    TRANSMIT(a, b, 5, HEADER(6, 2));
    expect(notify_fd, "M\n", 2);

    TRANSMIT(a, b, 11, HEADER(0, 3), 20);
    EMIT(a, 20, HEADER(0, 6), 234, 5, 12, 34);
    expect(b, (uint32_t[]){20, HEADER(0, 6), 234, 0, 0, 0}, 24);
    TRANSMIT(a, b, 12, HEADER(1, 4), 21, 20);
    EMIT(a, 21, HEADER(1, 4), 235, 4);
    expect(b, (uint32_t[]){20, HEADER(0, 6), 235, 0, 0, 0}, 24);
    TRANSMIT(a, b, 20, HEADER(1, 2)); /* released pointer */
    TRANSMIT(b, a, 1, HEADER(1, 3), 20);
    TRANSMIT(a, b, 11, HEADER(0, 3), 20); /* ID reused for a new pointer */
    EMIT(a, 21, HEADER(1, 4), 236, 4); /* the old device stays inert */
    TRANSMIT(a, b, 13, HEADER(1, 4), 22, 5);
    EMIT(b, 5, HEADER(2, 3), 2);
    expect(a, (uint32_t[]){5, HEADER(2, 3), native ? 2 : 1}, 12);
    EMIT(b, 22, HEADER(0, 3), 240);
    expect(a, (uint32_t[]){22, HEADER(0, 3), native ? 240 : 120}, 12);

    EMIT(b, 10, HEADER(1, 6), 3, 3840, 2160, 60000);
    EMIT(b, 10, HEADER(3, 3), 2);
    if (!native) quiet(a);
    EMIT(b, 10, HEADER(2, 2));
    expect(a, (uint32_t[]){10, HEADER(1, 6), 3, native ? 3840 : 1920,
                            native ? 2160 : 1080, 60000,
                            10, HEADER(3, 3), native ? 2 : 1, 10, HEADER(2, 2)}, 44);
    EMIT(b, 10, HEADER(3, 3), 1);
    EMIT(b, 10, HEADER(2, 2));
    if (!native) expect(a, (uint32_t[]){10, HEADER(1, 6), 3, 3840, 2160, 60000}, 24);
    expect(a, (uint32_t[]){10, HEADER(3, 3), 1, 10, HEADER(2, 2)}, 20);
    bind_global(a, b, 23, "wl_output", 1);
    TRANSMIT(b, a, 23, HEADER(1, 6), 3, 1280, 720, 60000); /* v1 has no done */
    /* A client-selected fullscreen output is respected, without a second request. */
    TRANSMIT(a, b, 3, HEADER(0, 3), 24);
    TRANSMIT(a, b, 4, HEADER(2, 4), 25, 24);
    TRANSMIT(a, b, 25, HEADER(1, 3), 26);
    forced[0] = 26;
    expect(b, forced, sizeof(forced));
    TRANSMIT(a, b, 26, HEADER(11, 3), 10);
    TRANSMIT(a, b, 24, HEADER(6, 2));

    bind_global(a, b, 27, "zwp_relative_pointer_manager_v1", 1);
    TRANSMIT(a, b, 27, HEADER(1, 4), 28, 20);
    TRANSMIT(a, b, 11, HEADER(2, 3), 29);

    /* The ping already delivered to the game is outstanding at freeze time.
     * During freeze the compositor receives pongs, while stateful events are
     * delivered to the game in their original order only after thaw. */
    TRANSMIT(b, a, 4, HEADER(0, 3), 101);
    write_all(control_fd, "F", 1);
    expect(b, (uint32_t[]){4, HEADER(3, 3), 101}, 12);
    EMIT(b, 28, HEADER(0, 8), 0, 100, 256, 0, 256, 0);
    EMIT(b, 7, HEADER(0, 3), 1234);
    EMIT(b, 4, HEADER(0, 3), 102);
    expect(b, (uint32_t[]){4, HEADER(3, 3), 102}, 12);
    EMIT(b, 1, HEADER(1, 3), 123);
    quiet(a);
    quiet(notify_fd);
    write_all(control_fd, "T", 1);
    expect(a, (uint32_t[]){28, HEADER(0, 8), 0, 100, 256, 0, 256, 0}, 32);
    expect(a, (uint32_t[]){7, HEADER(0, 3), 1234, 1, HEADER(1, 3), 123}, 24);
    TRANSMIT(a, b, 11, HEADER(1, 3), 30);
    TRANSMIT(b, a, 30, HEADER(3, 6), 1235, 110, 116, 1); /* KEY_POWER: the launcher's own */
    quiet(notify_fd); /* nor does replay count as fresh activity */
    if (native) {
        TRANSMIT(b, a, 28, HEADER(0, 8), 0, 120, 256, 0, 256, 0);
    } else {
        TRANSMIT(b, a, 29, HEADER(0, 8), 1, 120, 5, 1, 256, 256);
    }
    expect(notify_fd, "A\n", 2);
    EMIT(a, 4, HEADER(3, 3), 101);
    TRANSMIT(a, b, 7, HEADER(4, 3), 1234);
    TRANSMIT(b, a, 4, HEADER(0, 3), 103);
    TRANSMIT(a, b, 4, HEADER(3, 3), 103);
    close(a);
    close(b);
    stop_proxy();
}

static void retired_shell_test(const char *proxy)
{
    start(proxy, 1);
    int client, server;
    pair(&client, &server);
    registry(client, server);
    bind_global(client, server, 9, "xdg_wm_base", 1);

    TRANSMIT(server, client, 4, HEADER(0, 3), 123);
    TRANSMIT(client, server, 4, HEADER(0, 2)); /* destroy with a ping pending */
    write_all(control_fd, "F", 1);
    EMIT(server, 4, HEADER(0, 3), 124); /* ping crossed destroy in flight */
    EMIT(server, 9, HEADER(0, 3), 125);
    expect(server, (uint32_t[]){9, HEADER(3, 3), 125}, 12);
    EMIT(server, 1, HEADER(1, 3), 4);
    write_all(control_fd, "T", 1);
    expect(client, (uint32_t[]){1, HEADER(1, 3), 4}, 12);

    bind_global(client, server, 4, "xdg_wm_base", 1);
    EMIT(client, 4, HEADER(3, 3), 123); /* stale pong on a recycled ID */
    TRANSMIT(client, server, 1, HEADER(0, 3), 10); /* barrier after the stale pong */
    TRANSMIT(server, client, 4, HEADER(0, 3), 123);
    TRANSMIT(client, server, 4, HEADER(3, 3), 123);
    TRANSMIT(server, client, 4, HEADER(0, 3), 126);
    TRANSMIT(server, client, 1, HEADER(1, 3), 4);
    bind_global(client, server, 4, "wl_seat", 7);
    write_all(control_fd, "F", 1);
    EMIT(server, 9, HEADER(0, 3), 127);
    expect(server, (uint32_t[]){9, HEADER(3, 3), 127}, 12);
    close(client);
    close(server);
    stop_proxy();
}

static void frozen_queue_test(const char *proxy)
{
    start(proxy, 1);
    int client, server, other, other_server;
    pair(&client, &server);
    pair(&other, &other_server);
    registry(client, server);
    registry(other, other_server);
    TRANSMIT(server, client, 4, HEADER(0, 3), 21);
    write_all(control_fd, "F", 1);
    expect(server, (uint32_t[]){4, HEADER(3, 3), 21}, 12);

    /* Beyond the active-client backpressure threshold the proxy must still
     * reach pings. Preserve every queued message, in order, across thaw. */
    uint32_t event[16383] = {99, HEADER(1, 16383)};
    for (unsigned i = 0; i < 40; i++) {
        event[2] = i;
        write_all(server, event, sizeof(event));
    }
    EMIT(server, 4, HEADER(0, 3), 22);
    expect(server, (uint32_t[]){4, HEADER(3, 3), 22}, 12);
    quiet(client);
    write_all(control_fd, "T", 1);
    for (unsigned i = 0; i < 40; i++) {
        event[2] = i;
        expect(client, event, sizeof(event));
    }

    TRANSMIT(server, client, 4, HEADER(0, 3), 23);
    write_all(control_fd, "F", 1);
    expect(server, (uint32_t[]){4, HEADER(3, 3), 23}, 12);
    /* The 64th maximum-sized event and its metadata exceed 4 MiB. The
     * socket closes, without waiting for thaw, and the proxy keeps serving
     * other connections. Queued rights are released along with the bytes. */
    int pipefd[2];
    assert(!pipe(pipefd));
    const uint32_t small[] = {99, HEADER(1, 2)};
    send_fd(server, small, sizeof(small), pipefd[1]);
    close(pipefd[1]);
    for (unsigned i = 0; i < 64; i++) write_all(server, event, sizeof(event));
    char byte;
    assert(read(client, &byte, 1) == 0 && read(pipefd[0], &byte, 1) == 0);
    close(pipefd[0]);
    close(client);
    close(server);
    EMIT(other_server, 4, HEADER(0, 3), 24);
    expect(other_server, (uint32_t[]){4, HEADER(3, 3), 24}, 12);

    /* Even when a descriptor is attached to very few bytes, a frozen client
     * cannot retain unbounded kernel resources. Stay below the test process's
     * own OS limit so it is the proxy queue limit we exercise. */
    struct rlimit limit;
    assert(!getrlimit(RLIMIT_NOFILE, &limit));
    if (limit.rlim_cur >= 600) {
        assert(!pipe(pipefd));
        for (unsigned i = 0; i < 2; i++) {
            send_fds(other_server, small, sizeof(small), pipefd[1], 253);
            EMIT(other_server, 4, HEADER(0, 3), 25 + i);
            expect(other_server, (uint32_t[]){4, HEADER(3, 3), 25 + i}, 12);
        }
        send_fd(other_server, small, sizeof(small), pipefd[1]);
        close(pipefd[1]);
        assert(read(other, &byte, 1) == 0 && read(pipefd[0], &byte, 1) == 0);
        close(pipefd[0]);
    }
    close(other);
    close(other_server);
    stop_proxy();
}

static void freeze_sync(int server, int client, uint32_t serial)
{
    TRANSMIT(server, client, 4, HEADER(0, 3), serial);
    write_all(control_fd, "F", 1);
    expect(server, (uint32_t[]){4, HEADER(3, 3), serial}, 12);
    EMIT(client, 4, HEADER(3, 3), serial);
}

static void teardown_ping_test(const char *proxy)
{
    start(proxy, 1);
    int client, server;
    pair(&client, &server);
    registry(client, server);

    /* Two toplevels: destroying only one must never trigger a teardown ping. */
    TRANSMIT(client, server, 3, HEADER(0, 3), 20);
    TRANSMIT(client, server, 4, HEADER(2, 4), 21, 20);
    TRANSMIT(client, server, 21, HEADER(1, 3), 22);
    uint32_t forced[7] = {22, HEADER(3, 7), 14};
    memcpy(forced + 3, "couchmix-game", 14);
    expect(server, forced, sizeof(forced));
    TRANSMIT(client, server, 3, HEADER(0, 3), 23);
    TRANSMIT(client, server, 4, HEADER(2, 4), 24, 23);
    TRANSMIT(client, server, 24, HEADER(1, 3), 25);
    forced[0] = 25;
    expect(server, forced, sizeof(forced));
    TRANSMIT(client, server, 22, HEADER(0, 2));
    struct pollfd p = {.fd = client, .events = POLLIN};
    assert(poll(&p, 1, 260) == 0);

    /* Destroying the last toplevel and going quiet triggers a synthetic
     * xdg_wm_base.ping whose pong is swallowed before labwc and does not
     * re-arm another ping on its own. */
    TRANSMIT(client, server, 25, HEADER(0, 2));
    assert(poll(&p, 1, 600) == 1 && (p.revents & POLLIN));
    uint32_t ping[3];
    read_all(client, ping, sizeof(ping));
    assert(ping[0] == 4 && ping[1] == HEADER(0, 3) && ping[2] >= 0xc0000000u);
    uint32_t prev_serial = ping[2];
    EMIT(client, 4, HEADER(3, 3), prev_serial); /* pong must not reach server or re-arm */
    assert(poll(&p, 1, 260) == 0);

    /* Real non-pong client traffic (e.g. a delayed shutdown roundtrip on a
     * slower board) re-arms synthetic pings up to MAX_TEARDOWN_PINGS (8). */
    for (uint32_t i = 0; i < 7; i++) {
        TRANSMIT(client, server, 1, HEADER(0, 3), 77 + i); /* also proves prior pong was swallowed */
        assert(poll(&p, 1, 600) == 1 && (p.revents & POLLIN));
        read_all(client, ping, sizeof(ping));
        assert(ping[0] == 4 && ping[1] == HEADER(0, 3) && ping[2] != prev_serial);
        prev_serial = ping[2];
        EMIT(client, 4, HEADER(3, 3), prev_serial);
    }
    /* Once the per-cycle cap (8) is reached, further client traffic stops re-arming. */
    TRANSMIT(client, server, 1, HEADER(0, 3), 84);
    assert(poll(&p, 1, 260) == 0);

    /* Recreating a toplevel resets the cap and cancels an armed timer. Hold
     * freeze across destroy -> recreate so CI stalls cannot trigger the timer
     * before the second write. */
    TRANSMIT(client, server, 21, HEADER(1, 3), 26);
    forced[0] = 26;
    expect(server, forced, sizeof(forced));
    freeze_sync(server, client, 90);
    TRANSMIT(client, server, 26, HEADER(0, 2));
    TRANSMIT(client, server, 21, HEADER(1, 3), 27);
    forced[0] = 27;
    expect(server, forced, sizeof(forced));
    write_all(control_fd, "T", 1);
    assert(poll(&p, 1, 260) == 0);

    /* Freeze while windowless must suppress the ping until after thaw, and the
     * earlier new toplevel must have reset the per-cycle cap. Checking a 100 ms
     * quiet window right after thaw proves the ping was suppressed rather than
     * merely queued while frozen. */
    freeze_sync(server, client, 91);
    TRANSMIT(client, server, 27, HEADER(0, 2));
    assert(poll(&p, 1, 260) == 0);
    write_all(control_fd, "T", 1);
    assert(poll(&p, 1, 100) == 0);
    assert(poll(&p, 1, 600) == 1 && (p.revents & POLLIN));
    read_all(client, ping, sizeof(ping));
    assert(ping[0] == 4 && ping[1] == HEADER(0, 3) && ping[2] != prev_serial);
    EMIT(client, 4, HEADER(3, 3), ping[2]);

    /* Retiring xdg_wm_base after destroying the last toplevel disarms the ping.
     * Creating toplevel 28 first also proves the prior synthetic pong was swallowed. */
    TRANSMIT(client, server, 21, HEADER(1, 3), 28);
    forced[0] = 28;
    expect(server, forced, sizeof(forced));
    freeze_sync(server, client, 92);
    TRANSMIT(client, server, 28, HEADER(0, 2));
    TRANSMIT(client, server, 4, HEADER(0, 2)); /* xdg_wm_base.destroy */
    write_all(control_fd, "T", 1);
    assert(poll(&p, 1, 260) == 0);

    close(client);
    close(server);
    stop_proxy();
}

static size_t build_global(uint32_t *m, size_t max_words, uint32_t reg,
                           uint32_t name, const char *iface, uint32_t version)
{
    uint32_t len = (uint32_t)strlen(iface) + 1;
    uint32_t padded = (len + 3u) / 4u;
    size_t nwords = 5 + padded;
    assert(nwords <= max_words);
    memset(m, 0, nwords * sizeof(uint32_t));
    m[0] = reg;
    m[1] = HEADER(0, nwords);
    m[2] = name;
    m[3] = len;
    memcpy(&m[4], iface, len);
    m[4 + padded] = version;
    return nwords * sizeof(uint32_t);
}

static size_t build_bind(uint32_t *m, size_t max_words, uint32_t reg,
                         uint32_t name, const char *iface, uint32_t version, uint32_t id)
{
    uint32_t len = (uint32_t)strlen(iface) + 1;
    uint32_t padded = (len + 3u) / 4u;
    size_t nwords = 6 + padded;
    assert(nwords <= max_words);
    memset(m, 0, nwords * sizeof(uint32_t));
    m[0] = reg;
    m[1] = HEADER(0, nwords);
    m[2] = name;
    m[3] = len;
    memcpy(&m[4], iface, len);
    m[4 + padded] = version;
    m[5 + padded] = id;
    return nwords * sizeof(uint32_t);
}

static void emit_global(int server, uint32_t reg, uint32_t name,
                        const char *iface, uint32_t version)
{
    uint32_t m[64];
    size_t size = build_global(m, 64, reg, name, iface, version);
    write_all(server, m, size);
}

static void expect_global(int client, uint32_t reg, uint32_t name,
                          const char *iface, uint32_t version)
{
    uint32_t m[64];
    size_t size = build_global(m, 64, reg, name, iface, version);
    expect(client, m, size);
}

static void emit_global_remove(int server, uint32_t reg, uint32_t name)
{
    EMIT(server, reg, HEADER(1, 3), name);
}

static void expect_global_remove(int client, uint32_t reg, uint32_t name)
{
    expect(client, (uint32_t[]){reg, HEADER(1, 3), name}, 12);
}

static void expect_fd_frame(int fd, const void *expected, size_t size, int pipe_read_fd)
{
    uint8_t actual[256];
    assert(size <= sizeof(actual));
    struct iovec iov = {actual, size};
    union { struct cmsghdr align; char bytes[CMSG_SPACE(sizeof(int))]; } ancillary = {.bytes = {0}};
    struct msghdr msg = {.msg_iov = &iov, .msg_iovlen = 1, .msg_control = &ancillary,
                         .msg_controllen = sizeof(ancillary)};
    assert(recvmsg(fd, &msg, MSG_WAITALL) == (ssize_t)size);
    assert(!memcmp(actual, expected, size));
    struct cmsghdr *hdr = CMSG_FIRSTHDR(&msg);
    assert(hdr && hdr->cmsg_level == SOL_SOCKET && hdr->cmsg_type == SCM_RIGHTS);
    assert(hdr->cmsg_len == CMSG_LEN(sizeof(int)) && !CMSG_NXTHDR(&msg, hdr));
    int received;
    memcpy(&received, CMSG_DATA(hdr), sizeof(received));
    write_all(received, "ok", 2);
    close(received);
    expect(pipe_read_fd, "ok", 2);
    char byte;
    assert(read(pipe_read_fd, &byte, 1) == 0); /* proxy released its copy */
}

static void registry_coalesce_test(const char *proxy, int policy)
{
    start(proxy, policy);
    int client, server, other, other_server, drop, drop_server;
    pair(&client, &server);
    pair(&other, &other_server);
    pair(&drop, &drop_server);
    registry(client, server);
    registry(other, other_server);
    registry(drop, drop_server);

    uint32_t expected_out_ver = policy ? 4 : 99;
    /* Announce pre-freeze output 17 on client and other before freezing. */
    emit_global(server, 2, 17, "wl_output", 99);
    expect_global(client, 2, 17, "wl_output", expected_out_ver);
    emit_global(other_server, 2, 17, "wl_output", 99);
    expect_global(other, 2, 17, "wl_output", expected_out_ver);

    /* Exact reported sequence while frozen:
     *   remove 17 -> announce 19 -> remove 19 -> announce 20
     * Remove 17 must survive; 19 must be suppressed completely; 20 must survive
     * with policy version clamping intact. */
    freeze_sync(server, client, 200);
    emit_global_remove(server, 2, 17);
    emit_global(server, 2, 19, "wl_output", 99);
    EMIT(server, 4, HEADER(0, 3), 201); /* ping while frozen still answered */
    expect(server, (uint32_t[]){4, HEADER(3, 3), 201}, 12);
    emit_global_remove(server, 2, 19);
    emit_global(server, 2, 20, "wl_output", 99);
    /* Queue a tagged global on drop connection and disconnect it while frozen
     * to verify clean teardown without affecting live connections. */
    emit_global(drop_server, 2, 55, "wl_output", 4);
    close(drop);
    close(drop_server);
    quiet(client);
    write_all(control_fd, "T", 1);
    expect_global_remove(client, 2, 17);
    expect_global(client, 2, 20, "wl_output", expected_out_ver);
    quiet(client);

    /* Binding surviving output 20 keeps --hide-scale rewriting intact. */
    uint32_t bind[9];
    size_t gsize = build_global(bind, 9, 2, 20, "wl_output", 4);
    assert(gsize == 32);
    bind[1] = HEADER(0, 9);
    bind[8] = 31;
    send_frame(client, server, bind);
    EMIT(server, 31, HEADER(1, 6), 3, 3840, 2160, 60000);
    EMIT(server, 31, HEADER(3, 3), 2);
    EMIT(server, 31, HEADER(2, 2));
    expect(client, (uint32_t[]){31, HEADER(1, 6), 3, policy ? 1920 : 3840,
                                policy ? 1080 : 2160, 60000,
                                31, HEADER(3, 3), policy ? 1 : 2,
                                31, HEADER(2, 2)}, 44);

    /* Cycle 2: output 20 is now known to the client, so removing it must be
     * delivered. Also verify multi-monitor survivors, ordering when a new
     * output is announced before an old one is removed, interleaved events,
     * and non-wl_output dynamic globals. */
    freeze_sync(server, client, 202);
    EMIT(server, 7, HEADER(0, 3), 501);
    emit_global(server, 2, 21, "wl_output", 4);
    emit_global(server, 2, 22, "wl_output", 4);
    emit_global_remove(server, 2, 20);
    emit_global(server, 2, 23, "wl_output", 4);
    emit_global_remove(server, 2, 22);
    EMIT(server, 7, HEADER(0, 3), 502);
    emit_global(server, 2, 24, "wl_seat", 7);
    emit_global_remove(server, 2, 24);
    emit_global(server, 2, 25, "wl_seat", 7);
    quiet(client);
    write_all(control_fd, "T", 1);
    expect(client, (uint32_t[]){7, HEADER(0, 3), 501}, 12);
    expect_global(client, 2, 21, "wl_output", 4);
    expect_global_remove(client, 2, 20);
    expect_global(client, 2, 23, "wl_output", 4);
    expect(client, (uint32_t[]){7, HEADER(0, 3), 502}, 12);
    expect_global(client, 2, 25, "wl_seat", 7);
    quiet(client);

    /* Cycle 3: multiple registries on one connection (reg1=2 saw 21 already;
     * reg2=30 has not yet seen 21) plus a separate connection sharing numeric
     * registry ID 2. */
    TRANSMIT(client, server, 1, HEADER(1, 3), 30); /* wl_display.get_registry(30) */
    freeze_sync(server, client, 203);
    emit_global_remove(server, 2, 21);
    emit_global(server, 2, 26, "wl_output", 4);
    emit_global_remove(server, 2, 26);
    emit_global(server, 2, 27, "wl_output", 4);
    /* On reg2, 21 arrived only while frozen so both 21 and 26 cancel out. */
    emit_global(server, 30, 21, "wl_output", 4);
    emit_global_remove(server, 30, 21);
    emit_global(server, 30, 26, "wl_output", 4);
    emit_global_remove(server, 30, 26);
    emit_global(server, 30, 27, "wl_output", 4);
    /* On the other connection (same numeric registry ID 2), 26 survives while 28 cancels. */
    emit_global(other_server, 2, 26, "wl_output", 4);
    emit_global(other_server, 2, 28, "wl_output", 4);
    emit_global_remove(other_server, 2, 28);
    quiet(client);
    quiet(other);
    write_all(control_fd, "T", 1);
    expect_global_remove(client, 2, 21);
    expect_global(client, 2, 27, "wl_output", 4);
    expect_global(client, 30, 27, "wl_output", 4);
    quiet(client);
    expect_global(other, 2, 26, "wl_output", 4);
    quiet(other);

    /* Cycle 4: SCM_RIGHTS FDs sent alongside cancelled globals stay attached
     * to the following forwarded messages in exact FIFO order. */
    freeze_sync(server, client, 204);
    int pipe1[2], pipe2[2];
    assert(pipe(pipe1) == 0 && pipe(pipe2) == 0);
    uint32_t g40[64], g41[64];
    size_t s40 = build_global(g40, 64, 2, 40, "wl_output", 4);
    size_t s41 = build_global(g41, 64, 2, 41, "wl_output", 4);
    const uint32_t fd_msg1[3] = {100, HEADER(7, 3), 0x11111111};
    const uint32_t fd_msg2[3] = {100, HEADER(7, 3), 0x22222222};
    uint8_t batch1[256], batch2[256];
    memcpy(batch1, g40, s40);
    memcpy(batch1 + s40, fd_msg1, sizeof(fd_msg1));
    send_fd(server, batch1, s40 + sizeof(fd_msg1), pipe1[1]);
    close(pipe1[1]);
    emit_global_remove(server, 2, 40);

    const uint32_t rem41[3] = {2, HEADER(1, 3), 41};
    memcpy(batch2, g41, s41);
    memcpy(batch2 + s41, rem41, sizeof(rem41));
    memcpy(batch2 + s41 + sizeof(rem41), fd_msg2, sizeof(fd_msg2));
    send_fd(server, batch2, s41 + sizeof(rem41) + sizeof(fd_msg2), pipe2[1]);
    close(pipe2[1]);
    quiet(client);
    write_all(control_fd, "T", 1);
    expect_fd_frame(client, fd_msg1, sizeof(fd_msg1), pipe1[0]);
    expect_fd_frame(client, fd_msg2, sizeof(fd_msg2), pipe2[0]);
    close(pipe1[0]);
    close(pipe2[0]);
    quiet(client);

    /* Cycle 5: interleaved events between cancelled multi-registry globals
     * merge back into preceding blocks instead of fragmenting MAX_QUEUE.
     * 1000 cycles would require >8 MiB without merging (limit is 4 MiB). */
    freeze_sync(server, client, 205);
    for (uint32_t i = 0; i < 1000; i++) {
        emit_global(server, 2, 1000 + i, "wl_output", 4);
        emit_global(server, 30, 1000 + i, "wl_output", 4);
        EMIT(server, 7, HEADER(0, 3), 2000 + i);
        emit_global_remove(server, 2, 1000 + i);
        emit_global_remove(server, 30, 1000 + i);
    }
    emit_global(server, 2, 3000, "wl_output", 4);
    EMIT(server, 4, HEADER(0, 3), 206);
    expect(server, (uint32_t[]){4, HEADER(3, 3), 206}, 12);
    write_all(control_fd, "T", 1);
    for (uint32_t i = 0; i < 1000; i++)
        expect(client, (uint32_t[]){7, HEADER(0, 3), 2000 + i}, 12);
    expect_global(client, 2, 3000, "wl_output", 4);
    quiet(client);

    /* Cycle 6: recycling a registry ID while an old-generation global is still
     * queued must not let a new-generation global_remove cancel the old one. */
    freeze_sync(server, client, 207);
    emit_global(server, 30, 70, "wl_output", 4);
    EMIT(server, 1, HEADER(1, 3), 30); /* delete_id(30) */
    EMIT(server, 4, HEADER(0, 3), 208); /* barrier: proxy has processed delete_id(30) */
    expect(server, (uint32_t[]){4, HEADER(3, 3), 208}, 12);
    TRANSMIT(client, server, 1, HEADER(1, 3), 30); /* recycled registry ID 30 */
    emit_global_remove(server, 30, 70);
    emit_global(server, 30, 71, "wl_output", 4);
    emit_global_remove(server, 30, 71);
    emit_global(server, 30, 72, "wl_output", 4);
    write_all(control_fd, "T", 1);
    expect_global(client, 30, 70, "wl_output", 4);
    expect(client, (uint32_t[]){1, HEADER(1, 3), 30}, 12);
    expect_global_remove(client, 30, 70);
    expect_global(client, 30, 72, "wl_output", 4);
    quiet(client);

    close(client);
    close(server);
    close(other);
    close(other_server);
    stop_proxy();
}

static void prepare_mode_test(const char *proxy)
{
    start(proxy, 3);
    int client, server;
    pair(&client, &server);

    /* Get registry (id=2). */
    TRANSMIT(client, server, 1, HEADER(1, 3), 2);

    /* Filtered sync/presentation globals are hidden from the client; normal
     * globals pass through with version capping. */
    emit_global(server, 2, 1, "wl_compositor", 6);
    emit_global(server, 2, 2, "xdg_wm_base", 6);
    emit_global(server, 2, 3, "wl_output", 4);
    emit_global(server, 2, 4, "wp_linux_drm_syncobj_manager_v1", 1);
    emit_global(server, 2, 5, "zwp_linux_explicit_synchronization_v1", 2);
    emit_global(server, 2, 6, "wp_fifo_manager_v1", 1);
    emit_global(server, 2, 7, "wp_commit_timing_manager_v1", 1);
    emit_global(server, 2, 8, "wp_presentation", 1);
    expect_global(client, 2, 1, "wl_compositor", 6);
    expect_global(client, 2, 2, "xdg_wm_base", 6);
    expect_global(client, 2, 3, "wl_output", 4);
    quiet(client);

    /* Bind wl_compositor (3), xdg_wm_base (4), wl_output (5). */
    uint32_t b[32];
    size_t n;
    n = build_bind(b, 32, 2, 1, "wl_compositor", 6, 3);
    write_all(client, b, n); expect(server, b, n);
    n = build_bind(b, 32, 2, 2, "xdg_wm_base", 6, 4);
    write_all(client, b, n); expect(server, b, n);
    n = build_bind(b, 32, 2, 3, "wl_output", 4, 5);
    write_all(client, b, n); expect(server, b, n);

    /* Create surface (6) -> xdg_surface (7) -> xdg_toplevel (8). */
    TRANSMIT(client, server, 3, HEADER(0, 3), 6);
    TRANSMIT(client, server, 4, HEADER(2, 4), 7, 6);
    EMIT(client, 7, HEADER(1, 3), 8);
    expect(server, (uint32_t[]){7, HEADER(1, 3), 8}, 12);
    /* Proxy injects forced app_id "couchmix-prepare" (17 bytes -> 5 words). */
    uint32_t app_msg[16];
    read_all(server, app_msg, 32);
    assert(app_msg[0] == 8 && (app_msg[1] & 0xffff) == 3 && app_msg[2] == 17);
    assert(!strcmp((const char *)(app_msg + 3), "couchmix-prepare"));

    /* Initial bufferless commit forwards set_fullscreen + commit upstream and
     * synthesizes wl_surface.enter(5) to the client. */
    EMIT(client, 6, HEADER(6, 2));
    expect(server, (uint32_t[]){8, HEADER(11, 3), 0}, 12);
    expect(server, (uint32_t[]){6, HEADER(6, 2)}, 8);
    expect(client, (uint32_t[]){6, HEADER(0, 3), 5}, 12);

    /* xdg_toplevel.configure strips XDG_TOPLEVEL_STATE_SUSPENDED (9) while
     * preserving other states (e.g. FULLSCREEN=2, ACTIVATED=4). */
    EMIT(server, 8, HEADER(0, 8), 1280, 720, 12, 2, 9, 4);
    expect(client, (uint32_t[]){8, HEADER(0, 7), 1280, 720, 8, 2, 4}, 28);

    /* Client attaches buffer (20), damages, requests frame callback (21), and
     * commits. Attach/damage/commit stay off the server (toplevel never maps,
     * notify_fd stays silent); frame(21) becomes wl_display.sync(21). */
    EMIT(client, 6, HEADER(1, 5), 20, 0, 0);
    EMIT(client, 6, HEADER(2, 6), 0, 0, 1280, 720);
    EMIT(client, 6, HEADER(9, 6), 0, 0, 1280, 720);
    EMIT(client, 6, HEADER(3, 3), 21);
    EMIT(client, 6, HEADER(6, 2));
    expect(server, (uint32_t[]){1, HEADER(0, 3), 21}, 12);
    quiet(server);
    quiet(notify_fd);

    /* Server answers sync(21) with done + delete_id; proxy delivers
     * wl_buffer.release(20) and wl_callback.done(21) + delete_id(21). */
    EMIT(server, 21, HEADER(0, 3), 999);
    EMIT(server, 1, HEADER(1, 3), 21);
    expect(client, (uint32_t[]){20, HEADER(0, 2)}, 8);
    uint32_t cb_done[3];
    read_all(client, cb_done, sizeof(cb_done));
    assert(cb_done[0] == 21 && cb_done[1] == HEADER(0, 3));
    expect(client, (uint32_t[]){1, HEADER(1, 3), 21}, 12);
    quiet(client);

    /* Destroying a buffer before the timer fires cancels its release. */
    EMIT(client, 6, HEADER(1, 5), 22, 0, 0);
    EMIT(client, 6, HEADER(6, 2));
    TRANSMIT(client, server, 22, HEADER(0, 2)); /* wl_buffer.destroy */
    quiet(client);

    /* Destroying a buffer after attach and before commit cancels its release
     * while still dropping the buffer-carrying commit upstream. */
    EMIT(client, 6, HEADER(1, 5), 23, 0, 0);
    TRANSMIT(client, server, 23, HEADER(0, 2)); /* wl_buffer.destroy */
    EMIT(client, 6, HEADER(6, 2));
    quiet(server);
    quiet(client);

    /* Two frame callbacks committed together fire in FIFO order after the
     * buffer release. */
    EMIT(client, 6, HEADER(1, 5), 24, 0, 0);
    EMIT(client, 6, HEADER(3, 3), 25);
    EMIT(client, 6, HEADER(3, 3), 26);
    EMIT(client, 6, HEADER(6, 2));
    expect(server, (uint32_t[]){1, HEADER(0, 3), 25}, 12);
    expect(server, (uint32_t[]){1, HEADER(0, 3), 26}, 12);
    EMIT(server, 25, HEADER(0, 3), 1);
    EMIT(server, 1, HEADER(1, 3), 25);
    EMIT(server, 26, HEADER(0, 3), 2);
    EMIT(server, 1, HEADER(1, 3), 26);
    expect(client, (uint32_t[]){24, HEADER(0, 2)}, 8);
    read_all(client, cb_done, sizeof(cb_done));
    assert(cb_done[0] == 25 && cb_done[1] == HEADER(0, 3));
    expect(client, (uint32_t[]){1, HEADER(1, 3), 25}, 12);
    read_all(client, cb_done, sizeof(cb_done));
    assert(cb_done[0] == 26 && cb_done[1] == HEADER(0, 3));
    expect(client, (uint32_t[]){1, HEADER(1, 3), 26}, 12);
    quiet(client);

    /* Destroying a surface with an uncommitted frame callback emits only
     * delete_id (not done) once the server answers sync, while a committed
     * buffer on that surface is still released. */
    TRANSMIT(client, server, 3, HEADER(0, 3), 30); /* second surface */
    EMIT(client, 30, HEADER(1, 5), 32, 0, 0);
    EMIT(client, 30, HEADER(6, 2));
    EMIT(client, 30, HEADER(3, 3), 31);
    expect(server, (uint32_t[]){1, HEADER(0, 3), 31}, 12);
    TRANSMIT(client, server, 30, HEADER(0, 2)); /* wl_surface.destroy */
    EMIT(server, 31, HEADER(0, 3), 123);
    EMIT(server, 1, HEADER(1, 3), 31);
    expect(client, (uint32_t[]){32, HEADER(0, 2)}, 8);
    expect(client, (uint32_t[]){1, HEADER(1, 3), 31}, 12);
    quiet(client);

    /* Output release clears primary output so no stale enter is emitted. */
    TRANSMIT(client, server, 5, HEADER(0, 2));
    TRANSMIT(client, server, 3, HEADER(0, 3), 40);
    TRANSMIT(client, server, 4, HEADER(2, 4), 41, 40);
    EMIT(client, 41, HEADER(1, 3), 42);
    expect(server, (uint32_t[]){41, HEADER(1, 3), 42}, 12);
    read_all(server, app_msg, 32);
    EMIT(client, 40, HEADER(6, 2));
    expect(server, (uint32_t[]){42, HEADER(11, 3), 0}, 12);
    expect(server, (uint32_t[]){40, HEADER(6, 2)}, 8);
    quiet(client);

    close(client);
    close(server);
    stop_proxy();
}

static void start_with_trace(const char *proxy, const char *trace_path)
{
    int notify[2], control[2];
    assert(pipe2(notify, O_CLOEXEC) == 0 && pipe2(control, O_CLOEXEC) == 0);
    client_listener = make_listener(&client_addr);
    server_listener = make_listener(&server_addr);
    pid_t pid = fork();
    assert(pid >= 0);
    if (pid == 0) {
        char l[16], n[16], c[16];
        assert(fcntl(client_listener, F_SETFD, 0) == 0);
        assert(fcntl(notify[1], F_SETFD, 0) == 0);
        assert(fcntl(control[0], F_SETFD, 0) == 0);
        snprintf(l, sizeof(l), "%d", client_listener);
        snprintf(n, sizeof(n), "%d", notify[1]);
        snprintf(c, sizeof(c), "%d", control[0]);
        execl(proxy, proxy, "--listen-fd", l, "--upstream", server_addr.sun_path,
              "--control-fd", c, "--notify-fd", n, "--app-id", "couchmix-game",
              "--frame-trace", trace_path, (char *)NULL);
        _exit(127);
    }
    executable_child = pid;
    close(client_listener);
    close(notify[1]);
    close(control[0]);
    notify_fd = notify[0];
    control_fd = control[1];
}

static void frame_stats_test(const char *proxy)
{
    char trace_path[256];
    snprintf(trace_path, sizeof(trace_path), "%s/run.frames", dir);
    start_with_trace(proxy, trace_path);
    int client, server;
    pair(&client, &server);
    registry(client, server);
    bind_global(client, server, 10, "wl_output", 4);
    /* Current mode 60.000 Hz (flags=1), plus non-current 120 Hz mode (flags=0). */
    TRANSMIT(server, client, 10, HEADER(1, 6), 1u, 1920u, 1080u, 60000u);
    TRANSMIT(server, client, 10, HEADER(1, 6), 0u, 1920u, 1080u, 120000u);

    /* Create cursor surface (id 6, no toplevel) and game surface (id 5, with toplevel 8). */
    TRANSMIT(client, server, 3, HEADER(0, 3), 5);
    TRANSMIT(client, server, 3, HEADER(0, 3), 6);
    TRANSMIT(client, server, 4, HEADER(2, 4), 7, 5);
    EMIT(client, 7, HEADER(1, 3), 8);
    expect(server, (uint32_t[]){7, HEADER(1, 3), 8}, 12);
    /* Expect forced app_id after get_toplevel. */
    uint8_t app_msg[64];
    read_all(server, app_msg, 28);

    /* Non-toplevel commit and unattached commit must be ignored. */
    TRANSMIT(client, server, 6, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 6, HEADER(6, 2));
    TRANSMIT(client, server, 5, HEADER(6, 2));

    /* First attached toplevel commit: maps window (total_commits=1, no dt yet). */
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));
    expect(notify_fd, "M\n", 2);

    /* Three active frames (~15 ms apart -> 3 active intervals, 2 jitter deltas). */
    for (int i = 0; i < 3; i++) {
        usleep(15000);
        TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
        TRANSMIT(client, server, 5, HEADER(6, 2));
    }

    /* Freeze across 240 ms: paused time must NOT count as idle_intervals or dt. */
    freeze_sync(server, client, 501);
    usleep(240000);
    write_all(control_fd, "T", 1);

    /* Post-thaw baseline commit + one active frame (~15 ms). */
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));
    usleep(15000);
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));

    /* Real unpaused idle gap (>200 ms) -> counts as 1 idle_interval. */
    usleep(225000);
    TRANSMIT(client, server, 5, HEADER(1, 5), 99, 0, 0);
    TRANSMIT(client, server, 5, HEADER(6, 2));

    close(client);
    close(server);

    /* Closing control_fd causes proxy to flush P {...}\n on notify_fd and exit. */
    close(control_fd);
    char buf[2048];
    size_t got = 0;
    while (got + 1 < sizeof(buf)) {
        ssize_t n = read(notify_fd, buf + got, sizeof(buf) - 1 - got);
        if (n <= 0) break;
        got += (size_t)n;
    }
    buf[got] = '\0';
    int status;
    assert(waitpid(executable_child, &status, 0) == executable_child);
    assert(WIFEXITED(status) && WEXITSTATUS(status) == 0);
    close(notify_fd);
    close(server_listener);
    assert(!unlink(client_addr.sun_path) && !unlink(server_addr.sun_path));

    assert(strncmp(buf, "P {", 3) == 0);
    assert(strstr(buf, "\"v\":1") != NULL);
    assert(strstr(buf, "\"refresh_hz\":60.000") != NULL);
    /* Commits: 1 map + 3 active + 1 post-thaw baseline + 1 active + 1 post-idle = 7. */
    assert(strstr(buf, "\"total_commits\":7") != NULL);
    /* Active intervals: 3 pre-freeze + 1 post-thaw = 4. */
    assert(strstr(buf, "\"active_frames\":4") != NULL);
    /* Only the unpaused 225 ms gap counts as idle; the 240 ms freeze was excluded. */
    assert(strstr(buf, "\"idle_intervals\":1") != NULL);
    assert(strstr(buf, "\"dt_buckets\":[") != NULL);
    assert(strstr(buf, "\"jitter_buckets\":[") != NULL);

    /* Verify raw --frame-trace recorded header, pause marker, and 5 intervals. */
    FILE *tf = fopen(trace_path, "r");
    assert(tf != NULL);
    char line[128];
    assert(fgets(line, sizeof(line), tf) != NULL);
    assert(strstr(line, "# v=1 refresh_hz=60.000") != NULL);
    int pauses = 0, intervals = 0;
    while (fgets(line, sizeof(line), tf)) {
        if (strcmp(line, "P\n") == 0) pauses++;
        else intervals++;
    }
    fclose(tf);
    assert(pauses == 1);
    assert(intervals == 5);
    assert(!unlink(trace_path));
}

static void start_with_cap_height(const char *proxy, const char *cap)
{
    int notify[2], control[2];
    assert(pipe2(notify, O_CLOEXEC) == 0 && pipe2(control, O_CLOEXEC) == 0);
    client_listener = make_listener(&client_addr);
    server_listener = make_listener(&server_addr);
    executable_child = fork();
    assert(executable_child >= 0);
    if (!executable_child) {
        char listen_s[16], notify_s[16], control_s[16];
        assert(fcntl(client_listener, F_SETFD, 0) == 0);
        assert(fcntl(notify[1], F_SETFD, 0) == 0);
        assert(fcntl(control[0], F_SETFD, 0) == 0);
        snprintf(listen_s, sizeof(listen_s), "%d", client_listener);
        snprintf(notify_s, sizeof(notify_s), "%d", notify[1]);
        snprintf(control_s, sizeof(control_s), "%d", control[0]);
        execl(proxy, proxy, "--listen-fd", listen_s, "--notify-fd", notify_s,
              "--control-fd", control_s, "--upstream", server_addr.sun_path,
              "--app-id", "couchmix-game", "--hide-scale", "--cap-height", cap, (char *)NULL);
        _exit(127);
    }
    close(client_listener);
    close(notify[1]);
    close(control[0]);
    notify_fd = notify[0];
    control_fd = control[1];
}

static void send_global_event(int fd, uint32_t reg, uint32_t name, const char *iface, uint32_t version)
{
    uint32_t len = (uint32_t)strlen(iface) + 1;
    uint32_t pad = (len + 3u) & ~3u;
    uint32_t size = 20u + pad;
    uint8_t m[128] = {0};
    memcpy(m, &reg, 4);
    uint32_t hdr = (size << 16) | 0u;
    memcpy(m + 4, &hdr, 4);
    memcpy(m + 8, &name, 4);
    memcpy(m + 12, &len, 4);
    memcpy(m + 16, iface, len);
    memcpy(m + 16 + pad, &version, 4);
    write_all(fd, m, size);
}

static void expect_global_event(int fd, uint32_t reg, uint32_t name, const char *iface, uint32_t version)
{
    uint32_t len = (uint32_t)strlen(iface) + 1;
    uint32_t pad = (len + 3u) & ~3u;
    uint32_t size = 20u + pad;
    uint8_t m[128] = {0};
    memcpy(m, &reg, 4);
    uint32_t hdr = (size << 16) | 0u;
    memcpy(m + 4, &hdr, 4);
    memcpy(m + 8, &name, 4);
    memcpy(m + 12, &len, 4);
    memcpy(m + 16, iface, len);
    memcpy(m + 16 + pad, &version, 4);
    expect(fd, m, size);
}

static void cap_height_test(const char *proxy)
{
    start_with_cap_height(proxy, "720");
    int client, server;
    pair(&client, &server);
    registry(client, server);

    /* Server announces wp_viewporter (name=42) followed by wl_seat (name=43).
     * wp_viewporter must be hidden from the client; wl_seat must pass through. */
    send_global_event(server, 2, 42, "wp_viewporter", 1);
    send_global_event(server, 2, 43, "wl_seat", 9);
    expect_global_event(client, 2, 43, "wl_seat", 9);

    /* Borrow two client IDs via server delete_id(101) and delete_id(102).
     * 101 immediately binds wp_viewporter on registry 2; 102 enters borrowed pool. */
    EMIT(server, 1, HEADER(1, 3), 101);
    /* Expect wl_registry#2.bind(42, "wp_viewporter", 1, 101) upstream (40 bytes). */
    uint8_t bind_msg[64];
    read_all(server, bind_msg, 40);
    uint32_t w[10];
    memcpy(w, bind_msg, 40);
    assert(w[0] == 2 && w[1] == HEADER(0, 10) && w[2] == 42 && w[3] == 14);
    assert(strcmp((const char *)(bind_msg + 16), "wp_viewporter") == 0);
    assert(w[8] == 1 && w[9] == 101);
    EMIT(server, 1, HEADER(1, 3), 102);

    /* Output 10: 4K at scale=2 (--hide-scale + --cap-height 720) -> 1280x720, scale=1. */
    bind_global(client, server, 10, "wl_output", 4);
    EMIT(server, 10, HEADER(1, 6), 1u, 3840u, 2160u, 60000u);
    EMIT(server, 10, HEADER(3, 3), 2u);
    EMIT(server, 10, HEADER(2, 2));
    expect(client, (uint32_t[]){10, HEADER(1, 6), 1u, 1280u, 720u, 60000u}, 24);
    expect(client, (uint32_t[]){10, HEADER(3, 3), 1u}, 12);
    expect(client, (uint32_t[]){10, HEADER(2, 2)}, 8);

    /* Output 11: rotated portrait handheld 1080x1920 transform=90 (1), scale=1 -> 720x1280. */
    bind_global(client, server, 11, "wl_output", 4);
    uint32_t geom[12] = {11, HEADER(0, 12), 0, 0, 150, 85, 0, 2, 0x0041, 2, 0x0042, 1 /* 90 deg */};
    write_all(server, geom, sizeof(geom));
    expect(client, geom, sizeof(geom));
    EMIT(server, 11, HEADER(1, 6), 1u, 1080u, 1920u, 120000u);
    EMIT(server, 11, HEADER(2, 2));
    expect(client, (uint32_t[]){11, HEADER(1, 6), 1u, 720u, 1280u, 120000u}, 24);
    expect(client, (uint32_t[]){11, HEADER(2, 2)}, 8);

    /* Bind zxdg_output_manager_v1 (15) -> zxdg_output_v1 (16): logical_size capped too. */
    bind_global(client, server, 15, "zxdg_output_manager_v1", 3);
    TRANSMIT(client, server, 15, HEADER(1, 4), 16u, 10u);
    EMIT(server, 16, HEADER(1, 4), 1920u, 1080u);
    expect(client, (uint32_t[]){16, HEADER(1, 4), 1280u, 720u}, 16);

    /* Bind seat 12, get pointer 13 and touch 14. */
    bind_global(client, server, 12, "wl_seat", 9);
    TRANSMIT(client, server, 12, HEADER(0, 3), 13);
    TRANSMIT(client, server, 12, HEADER(2, 3), 14);

    /* Create surface 5, xdg_surface 7, toplevel 8. */
    TRANSMIT(client, server, 3, HEADER(0, 3), 5);
    TRANSMIT(client, server, 4, HEADER(2, 4), 7, 5);
    EMIT(client, 7, HEADER(1, 3), 8);
    expect(server, (uint32_t[]){7, HEADER(1, 3), 8}, 12);
    uint8_t app_msg[64];
    read_all(server, app_msg, 28);

    /* Server sends configure_bounds (op 2, 16 bytes), wm_capabilities (op 3, 28 bytes),
     * and configure (op 0). configure_bounds is capped; wm_capabilities passes through untouched. */
    EMIT(server, 8, HEADER(2, 4), 1920u, 1080u);
    expect(client, (uint32_t[]){8, HEADER(2, 4), 1280u, 720u}, 16);
    TRANSMIT(server, client, 8, HEADER(3, 7), 16u, 1u, 2u, 3u, 4u);
    EMIT(server, 8, HEADER(0, 5), 1920u, 1080u, 0u);
    expect(client, (uint32_t[]){8, HEADER(0, 5), 1280u, 720u, 0u}, 20);

    /* Client sets capped geometry/damage/opaque_region/input_region and commits.
     * opaque_region (op 4) passes through; input_region (op 5) clears to 0. */
    EMIT(client, 7, HEADER(3, 6), 0u, 0u, 1280u, 720u);
    expect(server, (uint32_t[]){7, HEADER(3, 6), 0u, 0u, 1920u, 1080u}, 24);
    EMIT(client, 5, HEADER(2, 6), 1u, 1u, 10u, 10u);
    expect(server, (uint32_t[]){5, HEADER(2, 6), 1u, 1u, 16u, 16u}, 24);
    TRANSMIT(client, server, 5, HEADER(4, 3), 98u);
    EMIT(client, 5, HEADER(5, 3), 99u);
    expect(server, (uint32_t[]){5, HEADER(5, 3), 0u}, 12);

    /* Pointer before viewport is active is NOT mis-scaled. */
    TRANSMIT(server, client, 13, HEADER(0, 6), 1u, 5u, 1920u * 256u, 1080u * 256u);

    TRANSMIT(client, server, 5, HEADER(1, 5), 88, 0, 0);
    EMIT(client, 5, HEADER(6, 2));
    /* Expect wp_viewporter#101.get_viewport(102, 5), wp_viewport#102.set_destination(1920, 1080), then commit. */
    expect(server, (uint32_t[]){101, HEADER(1, 4), 102u, 5u}, 16);
    expect(server, (uint32_t[]){102, HEADER(2, 4), 1920u, 1080u}, 16);
    expect(server, (uint32_t[]){5, HEADER(6, 2)}, 8);
    expect(notify_fd, "M\n", 2);

    /* Pointer enter (1920, 1080) and motion (960, 540) rescale once viewport is active. */
    EMIT(server, 13, HEADER(0, 6), 2u, 5u, 1920u * 256u, 1080u * 256u);
    expect(client, (uint32_t[]){13, HEADER(0, 6), 2u, 5u, 1280u * 256u, 720u * 256u}, 24);
    EMIT(server, 13, HEADER(2, 5), 10u, 960u * 256u, 540u * 256u);
    expect(client, (uint32_t[]){13, HEADER(2, 5), 10u, 640u * 256u, 360u * 256u}, 20);
    expect(notify_fd, "A\n", 2);

    /* Touch down (1920, 540), motion (480, 1080), and shape (30, 30) rescale cleanly. */
    EMIT(server, 14, HEADER(0, 8), 2u, 20u, 5u, 7u, 1920u * 256u, 540u * 256u);
    expect(client, (uint32_t[]){14, HEADER(0, 8), 2u, 20u, 5u, 7u, 1280u * 256u, 360u * 256u}, 32);
    EMIT(server, 14, HEADER(2, 6), 21u, 7u, 480u * 256u, 1080u * 256u);
    expect(client, (uint32_t[]){14, HEADER(2, 6), 21u, 7u, 320u * 256u, 720u * 256u}, 24);
    EMIT(server, 14, HEADER(5, 5), 7u, 30u * 256u, 30u * 256u);
    expect(client, (uint32_t[]){14, HEADER(5, 5), 7u, 20u * 256u, 20u * 256u}, 20);
    TRANSMIT(server, client, 14, HEADER(1, 5), 3u, 22u, 7u);

    /* Reconfigure to native 720p (1280x720): uncapped, resets viewport destination to (-1, -1). */
    EMIT(server, 8, HEADER(0, 5), 1280u, 720u, 0u);
    expect(client, (uint32_t[]){8, HEADER(0, 5), 1280u, 720u, 0u}, 20);
    EMIT(client, 5, HEADER(6, 2));
    expect(server, (uint32_t[]){102, HEADER(2, 4), (uint32_t)-1, (uint32_t)-1}, 16);
    expect(server, (uint32_t[]){5, HEADER(6, 2)}, 8);

    /* Pointer motion on uncapped 720p passes through untouched. */
    EMIT(server, 13, HEADER(2, 5), 30u, 640u * 256u, 360u * 256u);
    expect(client, (uint32_t[]){13, HEADER(2, 5), 30u, 640u * 256u, 360u * 256u}, 20);

    /* Destroying toplevel destroys wp_viewport#102 upstream cleanly. */
    EMIT(client, 8, HEADER(0, 2));
    expect(server, (uint32_t[]){102, HEADER(0, 2)}, 8);
    expect(server, (uint32_t[]){8, HEADER(0, 2)}, 8);

    close(client);
    close(server);
    stop_proxy();
}

int main(int argc, char **argv)
{
    const char *proxy = argc >= 2 ? argv[1] : "./couchmix-wlproxy";
    alarm(30);
    assert(mkdtemp(dir));
    snprintf(client_addr.sun_path, sizeof(client_addr.sun_path), "%s/client", dir);
    snprintf(server_addr.sun_path, sizeof(server_addr.sun_path), "%s/server", dir);
    start(proxy, 0);
    int a, b, x, y;
    pair(&a, &b);
    pair(&x, &y);
    fd_roundtrip(a, b);
    fd_roundtrip(b, a);
    map_test(a, b);
    registry(x, y); /* same IDs refer to different objects on each connection */
    backpressure(a, b, x, y);
    int pipefd[2];
    assert(pipe(pipefd) == 0);
    send_fd(x, "x", 1, pipefd[1]);
    close(pipefd[1]);
    close(x); /* partial header with an FD, then disconnect */
    char byte;
    assert(read(y, &byte, 1) == 0);
    assert(read(pipefd[0], &byte, 1) == 0);
    close(pipefd[0]);
    close(y);
    /* Half-close forwards every last request and still delivers the reply. */
    EMIT(a, 99, HEADER(5, 2));
    assert(!shutdown(a, SHUT_WR));
    expect(b, (uint32_t[]){99, HEADER(5, 2)}, 8);
    assert(read(b, &byte, 1) == 0);
    EMIT(b, 99, HEADER(6, 2));
    close(b);
    expect(a, (uint32_t[]){99, HEADER(6, 2)}, 8);
    assert(read(a, &byte, 1) == 0);
    close(a);
    stop_proxy();
    policy_test(proxy, 0);
    policy_test(proxy, 1);
    retired_shell_test(proxy);
    frozen_queue_test(proxy);
    teardown_ping_test(proxy);
    registry_coalesce_test(proxy, 0);
    registry_coalesce_test(proxy, 1);
    prepare_mode_test(proxy);
    frame_stats_test(proxy);
    cap_height_test(proxy);
    assert(!rmdir(dir));
    puts("Wayland proxy tests passed");
}
