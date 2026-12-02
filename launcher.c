#define _POSIX_C_SOURCE 200809L

#include <stdio.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char *argv[])
{
    (void)argc;
    char path[4096];
    const char script[] = "run.sh";
    ssize_t size = readlink("/proc/self/exe", path, sizeof(path) - 1);

    if (size < 0) {
        perror("Harbor SSH: executable path");
        return 1;
    }
    if ((size_t)size == sizeof(path) - 1) {
        fputs("Harbor SSH: executable path is too long\n", stderr);
        return 1;
    }
    path[size] = '\0';

    char *filename = strrchr(path, '/');
    if (filename == NULL || (size_t)(filename + 1 - path) + sizeof(script) > sizeof(path)) {
        fputs("Harbor SSH: invalid installation path\n", stderr);
        return 1;
    }
    memcpy(filename + 1, script, sizeof(script));

    argv[0] = path;
    execv(path, argv);
    perror("Harbor SSH: run.sh");
    return 1;
}
