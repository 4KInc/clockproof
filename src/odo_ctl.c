/*
 * odo-ctl: small client for /dev/odo.
 *
 *   odo-ctl checkpoint [count]   ask the notary to sign `count` checkpoints (default 1)
 *   odo-ctl status               print /dev/odo/status
 *
 * Any user may request a checkpoint; it adds a record, never changes distance.
 */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "odo_dcmd.h"

int main(int argc, char **argv)
{
    if (argc >= 2 && strcmp(argv[1], "checkpoint") == 0) {
        int n = argc >= 3 ? atoi(argv[2]) : 1;
        int fd = open(ODO_CHAIN, O_RDONLY);
        if (fd < 0) { perror(ODO_CHAIN); return 1; }
        for (int i = 0; i < n; i++) {
            int e = devctl(fd, DCMD_ODO_CHECKPOINT, NULL, 0, NULL);
            if (e != EOK) { fprintf(stderr, "odo-ctl: checkpoint: errno %d (%s)\n", e, strerror(e)); return 1; }
        }
        close(fd);
        printf("odo-ctl: %d checkpoint(s) signed\n", n);
        return 0;
    }
    if (argc >= 2 && strcmp(argv[1], "status") == 0) {
        char buf[2048];
        int fd = open(ODO_STATUS, O_RDONLY);
        if (fd < 0) { perror(ODO_STATUS); return 1; }
        ssize_t k = read(fd, buf, sizeof buf - 1);
        close(fd);
        if (k < 0) { perror(ODO_STATUS); return 1; }
        fwrite(buf, 1, (size_t)k, stdout);
        return 0;
    }
    fprintf(stderr, "usage: odo-ctl checkpoint [count] | status\n");
    return 2;
}
