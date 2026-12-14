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
        if (policy)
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

    /* The ping already delivered to the game is outstanding at freeze time.
     * During freeze the compositor receives pongs, while stateful events are
     * delivered to the game in their original order only after thaw. */
    TRANSMIT(b, a, 4, HEADER(0, 3), 101);
    write_all(control_fd, "F", 1);
    expect(b, (uint32_t[]){4, HEADER(3, 3), 101}, 12);
    EMIT(b, 7, HEADER(0, 3), 1234);
    EMIT(b, 4, HEADER(0, 3), 102);
    expect(b, (uint32_t[]){4, HEADER(3, 3), 102}, 12);
    EMIT(b, 1, HEADER(1, 3), 123);
    quiet(a);
    write_all(control_fd, "T", 1);
    expect(a, (uint32_t[]){7, HEADER(0, 3), 1234, 1, HEADER(1, 3), 123}, 24);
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
    assert(!rmdir(dir));
    puts("Wayland proxy tests passed");
}
