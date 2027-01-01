#include <stdio.h>
#include <stdlib.h>
#include <sys/utsname.h>
#include <unistd.h>

int main(int argc, char **argv) {
    struct utsname u;
    if (argc != 3 || uname(&u) != 0) return 2;
    FILE *input = fopen(argv[1], "r");
    int x, y;
    if (!input || fscanf(input, "%d", &x) != 1 || scanf("%d", &y) != 1) return 3;
    printf("%s %s %s pid=%d sum=%d\n", u.sysname, u.release, u.machine, getpid(), x + y);
    fprintf(stderr, "probe stderr\n");
    return atoi(argv[2]);
}
