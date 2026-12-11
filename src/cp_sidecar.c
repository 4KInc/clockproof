/* Receipt sidecar file. See include/cp_sidecar.h. */
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

#include "cp_sidecar.h"

static int path_of(const char *dir, char *p, size_t n)
{
    int k = snprintf(p, n, "%s/receipts", dir);
    if (k < 0 || (size_t)k >= n) { errno = ENAMETOOLONG; return -1; }
    return 0;
}

int cp_sidecar_append(const char *dir, const uint8_t entry[CP_SIDECAR_ENTRY])
{
    char p[300];
    int created = 1, e;
    if (path_of(dir, p, sizeof p)) return -1;
    int fd = open(p, O_WRONLY | O_APPEND | O_CREAT | O_EXCL, 0600);
    if (fd < 0 && errno == EEXIST) {
        created = 0;
        fd = open(p, O_WRONLY | O_APPEND);
    }
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) == 0 && st.st_size % CP_SIDECAR_ENTRY != 0 &&
        ftruncate(fd, st.st_size - st.st_size % CP_SIDECAR_ENTRY) != 0)
        goto fail;
    off_t good = st.st_size - st.st_size % CP_SIDECAR_ENTRY;
    ssize_t w = write(fd, entry, CP_SIDECAR_ENTRY);
    if (w != (ssize_t)CP_SIDECAR_ENTRY) {
        if (w >= 0) errno = EIO;
        e = errno;
        (void)ftruncate(fd, good);
        errno = e;
        goto fail;
    }
    if (fsync(fd) != 0) goto fail;
    close(fd);
    if (created) {
        int dfd = open(dir, O_RDONLY);
        if (dfd < 0) return -1;
        int r = fsync(dfd);
        e = errno;
        close(dfd);
        if (r != 0) { errno = e; return -1; }
    }
    return 0;
fail:
    e = errno;
    close(fd);
    errno = e;
    return -1;
}

int cp_sidecar_read(const char *dir, uint64_t index, uint8_t entry[CP_SIDECAR_ENTRY])
{
    char p[300];
    if (path_of(dir, p, sizeof p)) return -1;
    int fd = open(p, O_RDONLY);
    if (fd < 0) return -1;
    ssize_t r = pread(fd, entry, CP_SIDECAR_ENTRY, (off_t)(index * CP_SIDECAR_ENTRY));
    int e = errno;
    close(fd);
    if (r != (ssize_t)CP_SIDECAR_ENTRY) { errno = r < 0 ? e : ENOENT; return -1; }
    return 0;
}
