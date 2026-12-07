/* cp-typed: start a command with a security type, without /proc/boot/secpol.bin.
 *
 *   cp-typed TYPE_ID command [args...]
 *
 * `on -T` needs the policy file in the boot image (it fails with "Unable to open
 * policy file /proc/boot/secpol.bin" otherwise), and Clockproof leaves the image
 * untouched. The type id comes from the pushed policy file:
 *   secpol -i /data/cp/secpol.bin -t cp_sampler_t
 * cp-typed spawns the command with that type, waits for it and exits with its
 * status. On a spawn error it prints the errno QNX returned.
 */
#include <errno.h>
#include <spawn.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>

extern char **environ;

int main(int argc, char **argv)
{
    if (argc < 3) {
        fprintf(stderr, "usage: cp-typed TYPE_ID command [args...]\n");
        return 2;
    }
    char *end;
    errno = 0;
    unsigned long id = strtoul(argv[1], &end, 0);
    if (errno || *end || end == argv[1] || id == 0 || id > 0xffffffffUL) {
        fprintf(stderr, "cp-typed: bad type id '%s'\n", argv[1]);
        return 2;
    }
    posix_spawnattr_t at;
    int rc = posix_spawnattr_init(&at);
    if (!rc) rc = posix_spawnattr_settypeid(&at, (uint32_t)id);
    if (!rc) rc = posix_spawnattr_setxflags(&at, POSIX_SPAWN_SETTYPEID);
    if (rc) {
        fprintf(stderr, "cp-typed: spawn attributes: errno %d %s\n", rc, strerror(rc));
        return 1;
    }
    pid_t pid;
    rc = posix_spawnp(&pid, argv[2], NULL, &at, argv + 2, environ);
    if (rc) {
        fprintf(stderr, "cp-typed: spawn %s as type %lu: errno %d %s\n", argv[2], id, rc, strerror(rc));
        return 1;
    }
    int st;
    while (waitpid(pid, &st, 0) == -1)
        if (errno != EINTR) { perror("cp-typed: waitpid"); return 1; }
    if (WIFSIGNALED(st)) {
        fprintf(stderr, "cp-typed: %s killed by signal %d\n", argv[2], WTERMSIG(st));
        return 128 + WTERMSIG(st);
    }
    return WEXITSTATUS(st);
}
