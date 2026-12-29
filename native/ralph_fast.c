// Optional Linux entry point. The worker owns the CLI grammar and every state change.
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <limits.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

enum { COLD = -1, FRAME = 4096, MAX_REPLY = 4 * 1024 * 1024 };
_Static_assert(FRAME <= PIPE_BUF, "one atomic pipe write per request");

static int unsafe(void) {
    fputs("agent: unsafe or unavailable local worker, check state permissions\n", stderr);
    return 2;
}

static int lost(void) {
    fputs("agent: worker reply lost, outcome unknown, inspect state before retrying\n", stderr);
    return 75;
}

static int owned(const struct stat *st, mode_t type, mode_t forbidden) {
    return (st->st_mode & S_IFMT) == type && st->st_uid == geteuid() &&
           !(st->st_mode & forbidden);
}

static int64_t now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

static int ready(int fd, short events, int64_t deadline) {
    struct pollfd p = {.fd = fd, .events = events};
    int64_t remaining = deadline - now_ms();
    return remaining > 0 && poll(&p, 1, (int)remaining) > 0 && (p.revents & events);
}

static int receive(int fd, unsigned char *data, size_t n, int64_t deadline) {
    while (n) {
        if (!ready(fd, POLLIN, deadline)) return 0;
        ssize_t got = read(fd, data, n);
        if (got <= 0) return 0;
        data += got;
        n -= (size_t)got;
    }
    return 1;
}

static int response(int fd, int64_t deadline) {
    // Status, stderr flag, uint32 length. Print only a complete reply.
    unsigned char header[6];
    if (!receive(fd, header, sizeof header, deadline)) return lost();
    int status = header[0], error = header[1];
    uint32_t size;
    memcpy(&size, header + 2, 4);
    size = ntohl(size);
    if ((status != 0 && status != 2 && status != 75) || error > 1 || !size || size > MAX_REPLY)
        return lost();
    unsigned char *reply = malloc(size + 1);
    if (!reply || !receive(fd, reply, size, deadline)) {
        free(reply);
        return lost();
    }
    FILE *stream = error ? stderr : stdout;
    int ok = fwrite(reply, 1, size, stream) == size && !fflush(stream);
    free(reply);
    return ok ? status : lost();
}

static int request(int dir, int fd, const char *lib, char **args) {
    // No user-controlled paths in the protocol. Only the random reply ID
    // selects a FIFO in the private state directory.
    struct stat st;
    unsigned char nonce[16];
    char id[33], name[48], frame[FRAME] = {0};
    if (stat(lib, &st) || getrandom(nonce, sizeof nonce, 0) != sizeof nonce) return unsafe();
    for (size_t i = 0; i < sizeof nonce; i++) snprintf(id + 2*i, 3, "%02x", nonce[i]);
    snprintf(name, sizeof name, "reply.%s", id);
    size_t size = 0;
    for (char **p = args; *p; p++) size += strlen(*p) + 1;
    if (size > FRAME) return COLD;
    int n = snprintf(frame, FRAME, "RALPH1 %s %ju:%ju %zu\n", id,
                     (uintmax_t)st.st_dev, (uintmax_t)st.st_ino, size);
    if (n <= 0 || (size_t)n + size > FRAME) return COLD;
    for (; *args; ++args) {
        size_t len = strlen(*args) + 1;
        memcpy(frame + n, *args, len);
        n += (int)len;
    }
    umask(0077);
    if (mkfifoat(dir, name, 0600)) return unsafe();
    int reply = openat(dir, name, O_RDONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
    int result;
    if (reply < 0) {
        result = unsafe();
    } else {
        signal(SIGPIPE, SIG_IGN);
        int64_t deadline = now_ms() + 10000;
        ssize_t sent;
        // A nonblocking write <= PIPE_BUF with EAGAIN sent zero bytes.
        do {
            sent = write(fd, frame, FRAME);
        } while (sent < 0 && errno == EAGAIN && ready(fd, POLLOUT, deadline));
        close(fd);
        if (sent < 0) {
            fputs("agent: worker unavailable or busy, request not sent\n", stderr);
            result = 75;
        } else {
            // Never fall back once a request may have reached the worker.
            result = sent == FRAME ? response(reply, deadline) : lost();
        }
        close(reply);
    }
    unlinkat(dir, name, 0);
    return result;
}

static int worker(const char *lib, char **args) {
    const char *base = getenv("XDG_STATE_HOME"), *suffix = "";
    if (!base || !*base) {
        base = getenv("HOME");
        suffix = "/.local/state";
    }
    if (!base || base[0] != '/') return COLD;
    char path[PATH_MAX], resolved[PATH_MAX];
    int n = snprintf(path, sizeof path, "%s%s/ralph/agent/worker.fifo", base, suffix);
    if (n <= 0 || (size_t)n >= sizeof path) return COLD;
    struct stat st;
    if (lstat(path, &st)) return errno == ENOENT ? COLD : unsafe();
    if (!owned(&st, S_IFIFO, 0077) || st.st_nlink != 1) return unsafe();

    // Match agent_store.directory() before sending anything to a local pipe.
    *strrchr(path, '/') = '\0';
    int dir = open(path, O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (dir < 0 || fstat(dir, &st) || !owned(&st, S_IFDIR, 0077)) return unsafe();
    for (int i = 0; i < 2; ++i) {
        *strrchr(path, '/') = '\0';
        if (lstat(path, &st) || !owned(&st, S_IFDIR, 0022)) return unsafe();
    }
    while (strlen(path) > 1 && path[strlen(path)-1] == '/') path[strlen(path)-1] = '\0';
    if (!realpath(path, resolved) || strcmp(path, resolved)) return unsafe();
    int fd = openat(dir, "worker.fifo", O_WRONLY | O_NONBLOCK | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return errno == ENOENT || errno == ENXIO ? COLD : unsafe();
    if (fstat(fd, &st) || !owned(&st, S_IFIFO, 0077) || st.st_nlink != 1) return unsafe();
    return request(dir, fd, lib, args);
}

int main(int argc, char **argv) {
    char lib[PATH_MAX], script[PATH_MAX + 32];
    ssize_t n = readlink("/proc/self/exe", lib, sizeof lib);
    if (n <= 0 || (size_t)n >= sizeof lib) return unsafe();
    lib[n] = '\0';
    char *end = strrchr(lib, '/');
    if (!end) return unsafe();
    *end = '\0';
    if (argc < 2 || strcmp(argv[1], "agent")) {
        snprintf(script, sizeof script, "%s/../ralph.sh", lib);
        execv(script, argv);
    } else {
        if (argc > 2 && strcmp(argv[2], "serve")) {
            int result = worker(lib, argv + 2);
            if (result != COLD) return result;
        }
        snprintf(script, sizeof script, "%s/agent.py", lib);
        char **python = calloc((size_t)argc + 2, sizeof *python);
        if (!python) return 2;
        python[0] = "python3";
        python[1] = "-ISB";
        python[2] = script;
        memcpy(python + 3, argv + 2, ((size_t)argc - 1) * sizeof *argv);
        execvp(python[0], python);
    }
    perror("agent: exec");
    return 126;
}
