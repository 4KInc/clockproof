/* Clockproof chain storage. See docs/FORMAT.md. */
#include "cp_chain.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#include "monocypher.h"
#include "monocypher-ed25519.h"

static int path_in(char *out, size_t n, const char *dir, const char *name)
{
    int k = snprintf(out, n, "%s/%s", dir, name);
    return (k < 0 || (size_t)k >= n) ? -1 : 0;
}

static int read_full(int fd, void *buf, size_t len, off_t off)
{
    uint8_t *p = buf;
    while (len) {
        ssize_t k = pread(fd, p, len, off);
        if (k < 0) { if (errno == EINTR) continue; return -1; }
        if (k == 0) { errno = EIO; return -1; }
        p += k; len -= (size_t)k; off += k;
    }
    return 0;
}

static int write_full(int fd, const void *buf, size_t len, off_t off)
{
    const uint8_t *p = buf;
    while (len) {
        ssize_t k = pwrite(fd, p, len, off);
        if (k < 0) { if (errno == EINTR) continue; return -1; }
        p += k; len -= (size_t)k; off += k;
    }
    return 0;
}

static void fsync_dir(const char *dir)
{
    int fd = open(dir, O_RDONLY);
    if (fd >= 0) { (void)fsync(fd); close(fd); }
}

/* ---- key ---- */

static int write_new_file(const char *path, const void *data, size_t len, mode_t mode)
{
    int fd = open(path, O_WRONLY | O_CREAT | O_EXCL, mode);
    if (fd < 0) return -1;
    int rc = write_full(fd, data, len, 0);
    if (rc == 0) rc = fsync(fd);
    close(fd);
    if (rc == 0) rc = chmod(path, mode); /* umask may have narrowed it */
    return rc;
}

int cp_key_load(const char *dir, int create, uint8_t sk[CP_SK_SIZE], uint8_t pk[CP_PK_SIZE])
{
    char kpath[300], ppath[300];
    uint8_t seed[32];
    if (path_in(kpath, sizeof kpath, dir, "key") || path_in(ppath, sizeof ppath, dir, "key.pub"))
        return CP_ERR_ARG;

    int fd = open(kpath, O_RDONLY);
    if (fd < 0 && errno == ENOENT && create) {
        /* Plain read(): QNX's random device returns ENOSYS for pread. */
        int rfd = open("/dev/urandom", O_RDONLY);
        if (rfd < 0) rfd = open("/dev/random", O_RDONLY);
        size_t got = 0;
        while (rfd >= 0 && got < sizeof seed) {
            ssize_t k = read(rfd, seed + got, sizeof seed - got);
            if (k < 0 && errno == EINTR) continue;
            if (k <= 0) break;
            got += (size_t)k;
        }
        if (rfd >= 0) close(rfd);
        if (got != sizeof seed) {
            crypto_wipe(seed, sizeof seed);
            return CP_ERR_IO;
        }
        if (write_new_file(kpath, seed, sizeof seed, 0400) != 0) {
            crypto_wipe(seed, sizeof seed);
            return CP_ERR_IO;
        }
        crypto_ed25519_key_pair(sk, pk, seed); /* wipes seed */
        (void)unlink(ppath);
        if (write_new_file(ppath, pk, CP_PK_SIZE, 0444) != 0) return CP_ERR_IO;
        fsync_dir(dir);
        return CP_OK;
    }
    if (fd < 0) return CP_ERR_IO;

    struct stat st;
    if (fstat(fd, &st) != 0 || st.st_size != (off_t)sizeof seed || read_full(fd, seed, sizeof seed, 0) != 0) {
        close(fd);
        return CP_ERR_KEY;
    }
    close(fd);
    crypto_ed25519_key_pair(sk, pk, seed); /* wipes seed */

    /* If key.pub exists it must match; a mismatch means someone swapped one of them. */
    uint8_t pub[CP_PK_SIZE];
    int pfd = open(ppath, O_RDONLY);
    if (pfd >= 0) {
        int bad = read_full(pfd, pub, sizeof pub, 0) != 0 || memcmp(pub, pk, sizeof pub) != 0;
        close(pfd);
        if (bad) { crypto_wipe(sk, CP_SK_SIZE); return CP_ERR_KEY; }
    }
    return CP_OK;
}

/* ---- heads ---- */

typedef struct { uint64_t seq, counter; uint8_t hash[CP_HASH_SIZE]; } head_t;

static void put32(uint8_t *p, uint32_t v) { for (int i = 0; i < 4; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static void put64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (8 * i)); }
static uint32_t get32(const uint8_t *p) { uint32_t v = 0; for (int i = 3; i >= 0; i--) v = (v << 8) | p[i]; return v; }
static uint64_t get64(const uint8_t *p) { uint64_t v = 0; for (int i = 7; i >= 0; i--) v = (v << 8) | p[i]; return v; }

static int head_read(const char *dir, const char *name, head_t *h)
{
    char path[300];
    uint8_t b[CP_HEAD_SIZE];
    if (path_in(path, sizeof path, dir, name)) return -1;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return -1;
    int rc = read_full(fd, b, sizeof b, 0);
    close(fd);
    if (rc != 0) return -1;
    if (get32(b) != CP_HEAD_MAGIC || b[4] != 1 || b[5] != 0) return -1;
    if (get32(b + 60) != cp_crc32(b, 60)) return -1;
    h->seq = get64(b + 8);
    memcpy(h->hash, b + 16, CP_HASH_SIZE);
    h->counter = get64(b + 48);
    return 0;
}

static int head_write(cp_chain_t *c)
{
    char path[300];
    uint8_t b[CP_HEAD_SIZE] = {0};
    const char *name = (c->head_counter & 1) ? "head.B" : "head.A";
    if (path_in(path, sizeof path, c->dir, name)) return CP_ERR_ARG;
    put32(b, CP_HEAD_MAGIC);
    b[4] = 1;
    put64(b + 8, c->last.seq);
    memcpy(b + 16, c->last_hash, CP_HASH_SIZE);
    put64(b + 48, c->head_counter);
    put32(b + 60, cp_crc32(b, 60));
    int fd = open(path, O_WRONLY | O_CREAT, 0644);
    if (fd < 0) return CP_ERR_IO;
    int rc = write_full(fd, b, sizeof b, 0);
    if (rc == 0) rc = fsync(fd);
    close(fd);
    if (rc != 0) return CP_ERR_IO;
    c->head_counter++;
    return CP_OK;
}

/* ---- chain ---- */

int cp_chain_open(cp_chain_t *c, const char *dir,
                  const uint8_t sk[CP_SK_SIZE], const uint8_t pk[CP_PK_SIZE],
                  cp_open_info_t *info)
{
    char path[300];
    cp_open_info_t dummy;
    if (!info) info = &dummy;
    memset(info, 0, sizeof *info);
    memset(c, 0, sizeof *c);
    c->fd = -1;
    if (strlen(dir) >= sizeof c->dir || path_in(path, sizeof path, dir, "chain.log"))
        return CP_ERR_ARG;
    strcpy(c->dir, dir);
    memcpy(c->sk, sk, CP_SK_SIZE);
    memcpy(c->pk, pk, CP_PK_SIZE);

    int fd = open(path, O_RDWR | O_CREAT, 0644);
    if (fd < 0) return CP_ERR_IO;
    struct stat st;
    if (fstat(fd, &st) != 0) { close(fd); return CP_ERR_IO; }

    head_t ha, hb, *best = NULL;
    int va = head_read(dir, "head.A", &ha) == 0;
    int vb = head_read(dir, "head.B", &hb) == 0;
    if (va && vb) best = ha.counter >= hb.counter ? &ha : &hb;
    else if (va) best = &ha;
    else if (vb) best = &hb;

    /* Walk and re-verify every whole record. */
    uint64_t whole = (uint64_t)st.st_size / CP_REC_SIZE, n = 0;
    uint8_t buf[CP_REC_SIZE], prev[CP_HASH_SIZE] = {0}, h[CP_HASH_SIZE];
    cp_record_t r, last;
    memset(&last, 0, sizeof last);
    int head_matched = 0;
    for (; n < whole; n++) {
        if (read_full(fd, buf, sizeof buf, (off_t)(n * CP_REC_SIZE)) != 0) { close(fd); return CP_ERR_IO; }
        if (cp_record_unpack(buf, &r) != 0)
            break;
        if (r.version != CP_REC_VERSION) {
            if (n == 0) { close(fd); return CP_ERR_VERSION; }
            break;
        }
        /* v2 GENESIS names the key that signs the chain; every later record
         * points at its predecessor and carries the same device ID. */
        const uint8_t *want_prev = n == 0 ? pk : prev;
        if (r.seq != n || memcmp(r.prev_hash, want_prev, CP_HASH_SIZE) != 0 ||
            (n == 0 && r.type != CP_GENESIS) ||
            (n > 0 && memcmp(r.device_id, last.device_id, CP_DEVICE_ID_SIZE) != 0) ||
            cp_record_check(&r, pk) != 0)
            break;
        cp_record_hash(&r, h);
        if (best && r.seq == best->seq) {
            if (memcmp(h, best->hash, sizeof h) != 0) { close(fd); return CP_ERR_CORRUPT; }
            head_matched = 1;
        }
        memcpy(prev, h, sizeof prev);
        last = r;
    }

    if (best && !head_matched) { close(fd); return CP_ERR_CORRUPT; }

    uint64_t keep = n * CP_REC_SIZE;
    if ((uint64_t)st.st_size > keep) {
        if (ftruncate(fd, (off_t)keep) != 0 || fsync(fd) != 0) { close(fd); return CP_ERR_IO; }
        info->dropped_bytes = (uint64_t)st.st_size - keep;
    }

    c->fd = fd;
    c->n = n;
    if (n) {
        c->last = last;
        memcpy(c->last_hash, prev, sizeof prev);
        memcpy(c->device_id, last.device_id, CP_DEVICE_ID_SIZE);
    }
    c->head_counter = best ? best->counter + 1 : 0;
    info->records = n;
    info->head_valid = best != NULL;
    info->head_seq = best ? best->seq : 0;
    if (st.st_size == 0) fsync_dir(dir);
    return CP_OK;
}

int cp_chain_append(cp_chain_t *c, cp_record_t *r)
{
    uint8_t buf[CP_REC_SIZE];
    if (c->fd < 0) return CP_ERR_ARG;
    static const uint8_t zero_id[CP_DEVICE_ID_SIZE];
    if (memcmp(c->device_id, zero_id, CP_DEVICE_ID_SIZE) == 0) return CP_ERR_ARG;
    if (c->n == 0 && r->type != CP_GENESIS) return CP_ERR_ARG;
    r->version = CP_REC_VERSION;
    r->seq = c->n;
    if (c->n) memcpy(r->prev_hash, c->last_hash, CP_HASH_SIZE);
    else memcpy(r->prev_hash, c->pk, CP_PK_SIZE);
    memcpy(r->device_id, c->device_id, CP_DEVICE_ID_SIZE);
    cp_record_sign(r, c->sk);
    cp_record_pack(r, buf);
    if (write_full(c->fd, buf, sizeof buf, (off_t)(c->n * CP_REC_SIZE)) != 0 || fsync(c->fd) != 0)
        return CP_ERR_IO;
    c->last = *r;
    cp_record_hash(r, c->last_hash);
    c->n++;
    return head_write(c);
}

uint64_t cp_chain_export_size(const cp_chain_t *c)
{
    return CP_EXPORT_HDR + c->n * CP_REC_SIZE;
}

ssize_t cp_chain_export_read(const cp_chain_t *c, uint64_t off, void *buf, size_t len)
{
    uint8_t hdr[CP_EXPORT_HDR];
    uint8_t *out = buf;
    uint64_t total = cp_chain_export_size(c);
    size_t done = 0;
    if (off >= total) return 0;
    if (len > total - off) len = (size_t)(total - off);
    if (off < CP_EXPORT_HDR) {
        memcpy(hdr, CP_EXPORT_MAGIC, 8);
        memcpy(hdr + 8, c->pk, CP_PK_SIZE);
        size_t k = CP_EXPORT_HDR - (size_t)off;
        if (k > len) k = len;
        memcpy(out, hdr + off, k);
        done = k;
        off += k;
    }
    if (done < len && read_full(c->fd, out + done, len - done, (off_t)(off - CP_EXPORT_HDR)) != 0)
        return -1;
    return (ssize_t)len;
}

int cp_chain_read(const cp_chain_t *c, uint64_t seq, cp_record_t *r)
{
    uint8_t buf[CP_REC_SIZE];
    if (c->fd < 0 || seq >= c->n) return CP_ERR_ARG;
    if (read_full(c->fd, buf, sizeof buf, (off_t)(seq * CP_REC_SIZE)) != 0) return CP_ERR_IO;
    return cp_record_unpack(buf, r) == 0 ? CP_OK : CP_ERR_CORRUPT;
}

void cp_chain_close(cp_chain_t *c)
{
    if (c->fd >= 0) close(c->fd);
    c->fd = -1;
    crypto_wipe(c->sk, sizeof c->sk);
}
