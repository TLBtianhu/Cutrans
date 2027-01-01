// Keep the test user's data alive between three independent CLI processes.
#include <dirent.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>

static void invoke(const char *requests) {
    pid_t pid = fork();
    if (pid == 0) {
        int input = open(requests, O_RDONLY);
        if (input < 0 || dup2(input, STDIN_FILENO) < 0) _exit(126);
        close(input);
#ifdef __x86_64__
        execl("/rosetta/rosetta", "/rosetta/rosetta", "/cutrans", "run", "--isolated", NULL);
#else
        execl("/cutrans", "/cutrans", "run", "--isolated", NULL);
#endif
        perror("exec headless");
        _exit(127);
    }
    int status = 0;
    if (pid < 0 || waitpid(pid, &status, 0) != pid ||
            !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        fprintf(stderr, "headless %s wait status %d\n", requests, status);
        exit(1);
    }
}

static int images(int discard, ino_t *identity) {
    DIR *cache = opendir("/tmp/profile/Cache");
    if (!cache) exit(2);
    int count = 0;
    for (struct dirent *e; (e = readdir(cache));) {
        const char *ext = strrchr(e->d_name, '.');
        if (!ext || strcmp(ext, ".so") != 0) continue;
        struct stat st;
        if (fstatat(dirfd(cache), e->d_name, &st, 0) != 0 ||
                !S_ISREG(st.st_mode) || st.st_size == 0) exit(3);
        if (identity) *identity ^= st.st_ino;
        if (discard && unlinkat(dirfd(cache), e->d_name, 0) != 0) exit(3);
        count++;
    }
    closedir(cache);
    return count;
}

int main(void) {
    struct utsname u;
    if (uname(&u) != 0) return 1;
    fprintf(stderr, "headless guest %s %s %s\n", u.sysname, u.release, u.machine);
    clearenv();
    setenv("PATH", "/empty", 1);
    setenv("CUTRANS_HOME", "/tmp/profile", 1);
    setenv("CUTRANS_RUNTIME", "/lib/libcutrans-llvm.so", 1);
    ino_t first = 0, second = 0;
    invoke("/cold.jsonl");
    int created = images(0, &first);
    invoke("/reopen.jsonl");
    int retained = images(0, &second);
    fprintf(stderr, "native images created=%d retained=%d\n", created, retained);
    if (!created || retained != created || first != second) {
        fprintf(stderr, "Guest cache was not retained across restart\n");
        return 4;
    }
    int discarded = images(1, NULL);
    if (discarded != retained || images(0, NULL)) {
        fprintf(stderr, "Guest cache cleanup failed\n");
        return 4;
    }
    invoke("/reopen.jsonl");
    int rebuilt = images(0, NULL);
    fprintf(stderr, "native images discarded=%d rebuilt=%d\n", discarded, rebuilt);
    return discarded != rebuilt;
}
