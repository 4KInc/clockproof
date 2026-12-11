/*
 * odo-uplink: send the chain to the mileage registry, record its acknowledgements.
 *
 *   odo-uplink -H host [-p port] [-i interval_s] [-c chain] [-n uploads] [-b batch]
 *
 * Runs as an unprivileged user (cpuplink). It only reads the export stream
 * (/dev/odo/chain by default; on the Mac a chain.bin file); it never opens the
 * key or anything under /data. Every interval (default 30 s: a demo value; in
 * production the interval is the regulator's):
 *
 *   1. HELLO to the registry: which seq has it anchored for this device?
 *   2. Upload every record after that seq (in batches), or just the head if the
 *      registry is ahead of us; that is how a restored older chain is caught.
 *   3. On an OK ack that anchors new records, ask the notary to sign ANCHORED
 *      (DCMD_ODO_ANCHOR). Acks that only cover earlier ANCHORED records are not
 *      anchored again, so a parked car does not write a record every interval.
 *
 * If the registry is unreachable it keeps trying every interval; because step 1
 * asks the registry where it stands, everything since the last ack is sent once
 * it is back. Exit codes with -n: 0 if the last upload was OK, 1 otherwise.
 */
#include <errno.h>
#include <fcntl.h>
#include <netdb.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

#include "cp_record.h"
#include "odo_dcmd.h"

#ifndef CP_EXPORT_HDR
#define CP_EXPORT_HDR 40
#endif

static const char *host, *port = "47210", *chain_path = ODO_CHAIN;
static unsigned batch = 4096;

static void logf_(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void logf_(const char *fmt, ...)
{
    char ts[32];
    time_t t = time(NULL);
    strftime(ts, sizeof ts, "%Y-%m-%dT%H:%M:%S", localtime(&t));
    fprintf(stdout, "%s odo-uplink: ", ts);
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stdout, fmt, ap);
    va_end(ap);
    fputc('\n', stdout);
    fflush(stdout);
}

/* ---- tiny JSON field readers (the registry writes json.dumps output) ---- */

static const char *field(const char *js, const char *key)
{
    char k[64];
    snprintf(k, sizeof k, "\"%s\"", key);
    const char *p = strstr(js, k);
    if (!p) return NULL;
    p += strlen(k);
    while (*p == ' ' || *p == ':') p++;
    return p;
}

static int field_str(const char *js, const char *key, char *out, size_t n)
{
    const char *p = field(js, key);
    if (!p || *p != '"') return -1;
    p++;
    size_t i = 0;
    while (*p && *p != '"' && i + 1 < n) out[i++] = *p++;
    out[i] = 0;
    return 0;
}

static int field_u64(const char *js, const char *key, unsigned long long *v)
{
    const char *p = field(js, key);
    if (!p || *p < '0' || *p > '9') return -1;
    *v = strtoull(p, NULL, 10);
    return 0;
}

/* ---- network ---- */

static int dial(void)
{
    struct addrinfo hints = { .ai_family = AF_UNSPEC, .ai_socktype = SOCK_STREAM }, *res, *ai;
    int fd = -1;
    if (getaddrinfo(host, port, &hints, &res) != 0) return -1;
    for (ai = res; ai; ai = ai->ai_next) {
        fd = socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
        if (fd < 0) continue;
        struct timeval tv = { 10, 0 };
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
        if (connect(fd, ai->ai_addr, ai->ai_addrlen) == 0) break;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    return fd;
}

static int send_all(int fd, const void *p, size_t n)
{
    const char *c = p;
    while (n) {
        ssize_t k = send(fd, c, n, 0);
        if (k <= 0) { if (k < 0 && errno == EINTR) continue; return -1; }
        c += k;
        n -= (size_t)k;
    }
    return 0;
}

/* One request: header line (+ payload), one JSON line back. */
static int request(const char *line, const void *payload, size_t plen, char *reply, size_t rn)
{
    int fd = dial();
    if (fd < 0) return -1;
    int ok = send_all(fd, line, strlen(line)) == 0 && (!plen || send_all(fd, payload, plen) == 0);
    size_t got = 0;
    while (ok && got + 1 < rn) {
        ssize_t k = recv(fd, reply + got, rn - 1 - got, 0);
        if (k <= 0) break;
        got += (size_t)k;
        if (memchr(reply, '\n', got)) break;
    }
    close(fd);
    reply[got] = 0;
    return ok && got ? 0 : -1;
}

/* ---- chain access (read-only) ---- */

static ssize_t pread_full(int fd, void *buf, size_t n, off_t off)
{
    size_t done = 0;
    while (done < n) {
        ssize_t k = pread(fd, (char *)buf + done, n - done, off + (off_t)done);
        if (k < 0) { if (errno == EINTR) continue; return -1; }
        if (k == 0) break;
        done += (size_t)k;
    }
    return (ssize_t)done;
}

static void hex(char *out, const uint8_t *p, size_t n)
{
    for (size_t i = 0; i < n; i++) snprintf(out + 2 * i, 3, "%02x", p[i]);
}

/* Decode 2*n hex digits from s into out. Returns 0 only if there are exactly 2*n digits
 * followed by the end of the string. */
static int unhex(const char *s, uint8_t *out, size_t n)
{
    if (strlen(s) != 2 * n) return -1;
    for (size_t i = 0; i < n; i++) {
        unsigned v = 0;
        for (int j = 0; j < 2; j++) {
            char c = s[2 * i + (size_t)j];
            unsigned d = c >= '0' && c <= '9' ? (unsigned)(c - '0')
                       : c >= 'a' && c <= 'f' ? (unsigned)(c - 'a' + 10)
                       : c >= 'A' && c <= 'F' ? (unsigned)(c - 'A' + 10) : 99u;
            if (d > 15) return -1;
            v = v << 4 | d;
        }
        out[i] = (uint8_t)v;
    }
    return 0;
}

/* Upload once. Returns 0 if the registry answered OK. */
static int upload_once(unsigned long long *anchored_by_us)
{
    int fd = open(chain_path, O_RDONLY);
    if (fd < 0) { logf_("open %s: %s", chain_path, strerror(errno)); return -1; }
    uint8_t hdr[CP_EXPORT_HDR], rec[CP_REC_SIZE];
    cp_record_t g;
    struct stat st;
    /* Reading the header first also refreshes /dev/odo/chain's size. */
    if (pread_full(fd, hdr, sizeof hdr, 0) != (ssize_t)sizeof hdr || memcmp(hdr, CP_EXPORT_MAGIC, 8) != 0 ||
        pread_full(fd, rec, sizeof rec, CP_EXPORT_HDR) != (ssize_t)sizeof rec || cp_record_unpack(rec, &g) != 0 ||
        g.version < 2 || fstat(fd, &st) != 0) {
        logf_("%s is not a version-2 chain export", chain_path);
        close(fd);
        return -1;
    }
    uint64_t n = ((uint64_t)st.st_size - CP_EXPORT_HDR) / CP_REC_SIZE;
    char dev[33], pk[65], line[256], reply[2048], status[32];
    hex(dev, g.device_id, CP_DEVICE_ID_SIZE);
    hex(pk, hdr + 8, CP_PK_SIZE);

    snprintf(line, sizeof line, "CPUP/1 HELLO %s\n", dev);
    if (request(line, NULL, 0, reply, sizeof reply) != 0) {
        logf_("registry %s:%s unreachable; will retry (%llu records waiting)", host, port, (unsigned long long)n);
        close(fd);
        return -1;
    }
    unsigned long long anchored;
    if (field_str(reply, "status", status, sizeof status) != 0 || strcmp(status, "HELLO") != 0 ||
        field_u64(reply, "anchored_seq", &anchored) != 0) {
        logf_("registry: %s", reply[0] ? strtok(reply, "\n") : "(no reply)");
        close(fd);
        return -1;
    }
    uint64_t first = anchored + 1 < n ? anchored + 1 : n - 1; /* registry ahead of us: send our head */
    int ok = 0, new_content = 0;
    static uint8_t buf[4096 * CP_REC_SIZE];
    unsigned long long acked = anchored;
    unsigned long long recv_time = 0;
    uint8_t receipt[ODO_RECEIPT_LEN];
    int have_receipt = 0, bad_receipt = 0;
    for (uint64_t s = first; s < n; ) {
        uint64_t k = n - s < batch ? n - s : batch;
        if (k > sizeof buf / CP_REC_SIZE) k = sizeof buf / CP_REC_SIZE;
        ssize_t got = pread_full(fd, buf, (size_t)(k * CP_REC_SIZE), (off_t)(CP_EXPORT_HDR + s * CP_REC_SIZE));
        if (got != (ssize_t)(k * CP_REC_SIZE)) { logf_("short read at seq %llu", (unsigned long long)s); break; }
        for (uint64_t i = 0; i < k; i++) {
            uint16_t type = (uint16_t)(buf[i * CP_REC_SIZE + 6] | (buf[i * CP_REC_SIZE + 7] << 8));
            if (s + i > anchored && type != CP_ANCHORED) new_content = 1;
        }
        snprintf(line, sizeof line, "CPUP/1 UPLOAD %s %s %llu\n", dev, pk, (unsigned long long)k);
        if (request(line, buf, (size_t)(k * CP_REC_SIZE), reply, sizeof reply) != 0) {
            logf_("registry unreachable during upload; will retry");
            break;
        }
        char detail[512] = "";
        field_str(reply, "status", status, sizeof status);
        field_str(reply, "detail", detail, sizeof detail);
        field_u64(reply, "anchored_seq", &acked);
        field_u64(reply, "recv_time", &recv_time);
        logf_("sent seq %llu..%llu: %s, anchored seq %llu%s%s", (unsigned long long)s,
              (unsigned long long)(s + k - 1), status, acked, detail[0] ? ": " : "", detail);
        ok = strcmp(status, "OK") == 0;
        if (!ok) break;
        /* The receipt of the last OK reply is the one the anchor will carry. No receipt is
         * relayed as "none" (the notary decides: refused if it has a key pinned). A receipt
         * that is not exactly 200 bytes of hex is never relayed truncated or padded. */
        char rhex[2 * ODO_RECEIPT_LEN + 2];
        have_receipt = bad_receipt = 0;
        if (field_str(reply, "receipt", rhex, sizeof rhex) == 0) {
            if (unhex(rhex, receipt, sizeof receipt) == 0) have_receipt = 1;
            else bad_receipt = 1;
        }
        s += k;
    }
    close(fd);

    if (ok && new_content && acked > anchored && (*anchored_by_us == ~0ull || acked > *anchored_by_us)) {
        if (bad_receipt) {
            logf_("registry receipt for seq %llu is not %u bytes of hex; not relayed", acked, ODO_RECEIPT_LEN);
            return -1;
        }
#ifdef __QNXNTO__
        /* Read-only: the uplink only relays the bytes; the notary verifies and signs. */
        struct odo_anchor an = { .seq = acked, .recv_time = (uint32_t)recv_time };
        if (have_receipt) {
            an.receipt_len = ODO_RECEIPT_LEN;
            memcpy(an.receipt, receipt, sizeof an.receipt);
        }
        int dfd = open(chain_path, O_RDONLY);
        int e = dfd < 0 ? errno : devctl(dfd, DCMD_ODO_ANCHOR, &an, sizeof an, NULL);
        if (dfd >= 0) close(dfd);
        if (e == EOK) { *anchored_by_us = acked; logf_("notary signed ANCHORED for seq %llu", acked); }
        else logf_("notary refused ANCHORED for seq %llu: errno %d (%s)", acked, e, strerror(e));
#else
        *anchored_by_us = acked;
        logf_("would ask the notary to sign ANCHORED for seq %llu (registry time %llu, receipt %s)", acked,
              recv_time, have_receipt ? "yes" : "none");
#endif
    }
    return ok ? 0 : -1;
}

static void usage(void)
{
    fprintf(stderr, "usage: odo-uplink -H host [-p port] [-i interval_s] [-c chain] [-n uploads] [-b batch]\n");
    exit(2);
}

int main(int argc, char **argv)
{
    unsigned interval = 30, count = 0;
    int opt;
    while ((opt = getopt(argc, argv, "H:p:i:c:n:b:")) != -1) {
        switch (opt) {
        case 'H': host = optarg; break;
        case 'p': port = optarg; break;
        case 'i': interval = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'c': chain_path = optarg; break;
        case 'n': count = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'b': batch = (unsigned)strtoul(optarg, NULL, 0); break;
        default: usage();
        }
    }
    if (!host || !batch) usage();
    if (getuid() == 0) logf_("warning: running as root; run as the uplink user");
    signal(SIGPIPE, SIG_IGN);
    unsigned long long anchored_by_us = ~0ull;
    logf_("registry %s:%s, every %u s, chain %s", host, port, interval, chain_path);
    for (unsigned i = 0; ; i++) {
        int r = upload_once(&anchored_by_us);
        if (count && i + 1 >= count) return r == 0 ? 0 : 1;
        sleep(interval);
    }
}
