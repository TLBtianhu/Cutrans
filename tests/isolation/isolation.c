// Independent control for tests/system/frozen.py. Build on the author side, then run under
// exactly the same sandbox as the recipient, substituting only the entry file.
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

static int loopback(const char *port) {
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd == -1) return errno;
    struct sockaddr_in target = {
        .sin_family = AF_INET,
        .sin_addr = { .s_addr = htonl(INADDR_LOOPBACK) },
        .sin_port = htons(atoi(port))
    };
    int error = connect(fd, (struct sockaddr *)&target, sizeof target) ? errno : 0;
    close(fd);
    return error;
}

int main(int argc, char **argv) {
    if (argc < 4) return 2;
    char *const cmd[] = {"/usr/bin/true", NULL};
    pid_t pid;
    int execError = posix_spawn(&pid, cmd[0], NULL, NULL, cmd, NULL);
    if (!execError) waitpid(pid, NULL, 0);
    pid = fork();
    if (!pid) _exit(0);
    int forkError = pid < 0 ? errno : 0;
    if (pid > 0) waitpid(pid, NULL, 0);
    printf("{\"spawn\":%d,\"fork\":%d,\"port1\":%d,\"port2\":%d,\"reads\":[",
        execError, forkError, loopback(argv[1]), loopback(argv[2]));
    for (int i = 3; i < argc; ++i) {
        int fd = open(argv[i], O_RDONLY);
        int error = fd < 0 ? errno : 0;
        if (fd >= 0) close(fd);
        printf("%s%d", i == 3 ? "" : ",", error);
    }
    puts("]}");
    return 0;
}
