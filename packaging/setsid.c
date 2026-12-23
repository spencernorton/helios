/* setsid PROGRAM ARGUMENTS: Linux ships this, macOS only has the system call. */
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc < 2) return 2;
    setsid();
    execvp(argv[1], argv + 1);
    return 127;
}
