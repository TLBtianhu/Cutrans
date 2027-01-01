// Linux PID 1 for a single test. Inputs, outputs and temporary files stay in RAM.
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <termios.h>
#include <unistd.h>

static void poweroff(void) {
    tcdrain(1);
    reboot(RB_POWER_OFF);
    _exit(1);
}

static void check(long result, const char *action) {
    if (result >= 0) return;
    perror(action);
    poweroff();
}

static void send_file(int fd, off_t remaining) {
    char bytes[8192];
    check(lseek(fd, 0, SEEK_SET), "rewind");
    while (remaining > 0) {
        ssize_t n = read(fd, bytes, sizeof bytes);
        check(n - 1, "read");
        for (ssize_t i = 0; i < n;) {
            ssize_t sent = write(1, bytes + i, n - i);
            check(sent - 1, "write");
            i += sent;
        }
        remaining -= n;
    }
}

int main(void) {
    check(mount("devtmpfs", "/dev", "devtmpfs", 0, NULL), "mount /dev");
    check(mount("proc", "/proc", "proc", 0, NULL), "mount /proc");
    check(mount("sysfs", "/sys", "sysfs", 0, NULL), "mount /sys");
    struct termios raw;
    check(tcgetattr(1, &raw), "console");
    cfmakeraw(&raw);
    check(tcsetattr(1, TCSANOW, &raw), "raw console");
    struct utsname u;
    check(uname(&u), "uname");
    dprintf(1, "\nCT-GUEST %s %s %s\n", u.sysname, u.release, u.machine);
    DIR *net = opendir("/sys/class/net");
    check(net ? 0 : -1, "interfaces");
    dprintf(1, "interfaces");
    for (struct dirent *item; (item = readdir(net));)
        if (item->d_name[0] != '.') dprintf(1, " %s", item->d_name);
    closedir(net);
    dprintf(1, "\n");

    FILE *args = fopen("/args", "r");
    check(args ? 0 : -1, "open /args");
    char *argv[1024] = {0};
    for (int i = 0; i < 1023; i++) {
        size_t capacity = 0;
        if (getdelim(&argv[i], &capacity, '\0', args) < 0) {
            argv[i] = NULL;
            break;
        }
    }
    fclose(args);
    if (strcmp(argv[0], "/rosetta/rosetta") == 0)
        check(mount("rosetta", "/rosetta", "virtiofs", MS_RDONLY, NULL), "mount rosetta");
    setenv("HOME", "/tmp", 1);
    setenv("PATH", "/usr/bin:/bin", 1);
    int input = open("/stdin", O_RDONLY);
    int out = open("/stdout", O_RDWR | O_CREAT, 0600);
    int err = open("/stderr", O_RDWR | O_CREAT, 0600);
    check(input, "stdin");
    check(out, "stdout");
    check(err, "stderr");
    pid_t pid = fork();
    check(pid, "fork");
    if (pid == 0) {
        if (dup2(input, 0) < 0 || dup2(out, 1) < 0 || dup2(err, 2) < 0) _exit(126);
        close(input);
        close(out);
        close(err);
        execv(argv[0], argv);
        perror(argv[0]);
        _exit(127);
    }
    int status;
    check(waitpid(pid, &status, 0), "waitpid");
    int code = WIFEXITED(status) ? WEXITSTATUS(status) : 128 + WTERMSIG(status);
    off_t n = lseek(out, 0, SEEK_END), m = lseek(err, 0, SEEK_END);
    check(n, "stdout length");
    check(m, "stderr length");
    dprintf(1, "result %d %ld %ld\n", code, (long)n, (long)m);
    send_file(out, n);
    send_file(err, m);
    poweroff();
}
