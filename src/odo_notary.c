/*
 * odo-notary: the QNX shell around the notary core (src/cp_notary.c).
 *
 *   odo-notary -V VIN [-d /data/cp] [-u um_per_tick] [-K] [-U user] [-A uplink_user]
 *              [-c core] [-r prio] [-p period_ms]
 *
 * Start as root. It attaches /dev/odo/{km,status,chain} (needs the PATHSPACE
 * ability), sets its runmask and priority, locks its memory, switches to the
 * notary user (-U, default cpnotary), then denies and locks every procmgr
 * ability. Only then does it open the key and the chain, so both belong to the
 * notary user. -K creates a key on first run.
 *
 * Every 100 ms it reads /cp_ticks (mapped read-only: the sampler never waits
 * for the notary) and feeds the core. Each refused write path on /dev/odo
 * returns ODO_REFUSE_ERRNO and is signed as TAMPER_ATTEMPT with that errno.
 * DCMD_ODO_ANCHOR is accepted only from the uplink user (-A, default cpuplink).
 *
 * Whether this start is in the same boot as the last record is decided by a
 * shared-memory marker (/cp_notary_boot), which does not survive a reboot.
 */
#include <errno.h>
#include <fcntl.h>
#include <grp.h>
#include <pthread.h>
#include <pwd.h>
#include <signal.h>
#include <stdatomic.h>
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/dispatch.h>
#include <sys/iofunc.h>
#include <sys/mman.h>
#include <sys/neutrino.h>
#include <sys/procmgr.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "cp_chain.h"
#include "cp_imu.h"
#include "cp_mpu6050.h"
#include "cp_notary.h"
#include "cp_record.h"
#include "cp_rt.h"
#include "cp_shm.h"
#include "cp_sidecar.h"
#include "cp_receipt.h"
#include "odo_dcmd.h"

#define BOOT_MARKER "/cp_notary_boot"

enum { K_KM, K_STATUS, K_CHAIN, K_RECEIPTS };
struct odo_attr { iofunc_attr_t attr; int kind; };

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static cp_chain_t C;
static cp_notary_t N;
static int ready;
static const struct cp_ticks_shm *shm;
static uid_t uplink_uid = (uid_t)-1;
static int abilities_denied;
static struct cp_ticks last_ticks;

/* IMU: its own thread; the rule thread only reads these. */
#define IMU_STALE_NS 2500000000ull   /* verdict older than this counts as no IMU */
static struct cp_mpu imu;
static const char *imu_dev = "/dev/i2c1";
static int imu_group;                /* group i2c added at the user switch */
static _Atomic int imu_up;
static _Atomic int imu_q15 = -1;
static _Atomic uint64_t imu_at_ns, imu_windows;
static uint8_t outbuf[65536];

/* The pinned registry PUBLIC key (never a secret), loaded once at startup. */
static uint8_t registry_pub[32];
static int registry_pinned;
static const char *sidecar_dir = "/data/cp";
_Static_assert(ODO_RECEIPT_LEN == CP_RECEIPT_ENTRY_SIZE, "devctl receipt size must match the receipt entry");
_Static_assert(CP_SIDECAR_ENTRY == CP_RECEIPT_ENTRY_SIZE, "sidecar entry size must match the receipt entry");
_Static_assert(sizeof(struct odo_anchor) >= ODO_RECEIPT_LEN, "odo_anchor carries the receipt");

static void log_event(uint64_t before)
{
    /* Print the records the last call appended, except checkpoints. */
    for (uint64_t s = before; s < C.n; s++) {
        cp_record_t r;
        if (cp_chain_read(&C, s, &r) == CP_OK && r.type != CP_CHECKPOINT)
            fprintf(stderr, "odo-notary: seq %llu %s aux %u aux2 %llu km %.3f\n",
                    (unsigned long long)r.seq, cp_type_name(r.type), r.aux,
                    (unsigned long long)r.aux2, r.dist_mm / 1e6);
    }
}

static void client(resmgr_context_t *ctp, pid_t *pid, uid_t *uid)
{
    struct _client_info *ci = NULL;
    *pid = ctp->info.pid;
    *uid = (uid_t)-1;
    if (iofunc_client_info_ext(ctp, 0, &ci, 0) == EOK && ci) {
        *uid = ci->cred.euid;
        iofunc_client_info_ext_free(&ci);
    }
}

/* Refuse a write path and sign it. Returns the errno given to the client. */
static int refuse(resmgr_context_t *ctp, uint16_t path)
{
    pid_t pid;
    uid_t uid;
    client(ctp, &pid, &uid);
    pthread_mutex_lock(&mu);
    if (ready) {
        uint64_t before = C.n;
        if (cp_notary_tamper(&N, cp_now_ns(), (uint32_t)pid, (uint32_t)uid, path, ODO_REFUSE_ERRNO) != CP_OK)
            fprintf(stderr, "odo-notary: could not sign TAMPER_ATTEMPT: %s\n", strerror(errno));
        log_event(before);
    }
    pthread_mutex_unlock(&mu);
    return ODO_REFUSE_ERRNO;
}

/* ---- connect handlers ---- */

static int h_open(resmgr_context_t *ctp, io_open_t *msg, RESMGR_HANDLE_T *handle, void *extra)
{
    if (msg->connect.ioflag & _IO_FLAG_WR)
        return refuse(ctp, 1);
    return iofunc_open_default(ctp, msg, handle, extra);
}

static int h_unlink(resmgr_context_t *ctp, io_unlink_t *msg, RESMGR_HANDLE_T *handle, void *reserved)
{
    return refuse(ctp, 4);
}

static int h_rename(resmgr_context_t *ctp, io_rename_t *msg, RESMGR_HANDLE_T *handle, io_rename_extra_t *extra)
{
    return refuse(ctp, 5);
}

/* ---- I/O handlers ---- */

static int h_write(resmgr_context_t *ctp, io_write_t *msg, RESMGR_OCB_T *ocb) { return refuse(ctp, 2); }
static int h_space(resmgr_context_t *ctp, io_space_t *msg, RESMGR_OCB_T *ocb) { return refuse(ctp, 2); }
static int h_chmod(resmgr_context_t *ctp, io_chmod_t *msg, RESMGR_OCB_T *ocb) { return refuse(ctp, 3); }
static int h_chown(resmgr_context_t *ctp, io_chown_t *msg, RESMGR_OCB_T *ocb) { return refuse(ctp, 3); }
static int h_utime(resmgr_context_t *ctp, io_utime_t *msg, RESMGR_OCB_T *ocb) { return refuse(ctp, 3); }

static int motion_now(void)
{
    uint64_t at = atomic_load(&imu_at_ns), now = cp_now_ns();
    if (!atomic_load(&imu_up) || !at || now - at > IMU_STALE_NS) return -1;
    return atomic_load(&imu_q15);
}

static size_t status_json(char *b, size_t n)
{
    char hash[65];
    for (int i = 0; i < 32; i++) snprintf(hash + 2 * i, 3, "%02x", C.last_hash[i]);
    return (size_t)snprintf(b, n,
        "{\"km\":%.3f,\"km_b\":%.3f,\"mm\":%llu,\"mm_b\":%llu,\"boot\":%llu,\"seq\":%llu,\"hash\":\"%s\",\"anchor\":%lld,"
        "\"in_gap\":%d,\"blocker\":%d,\"scaled\":%d,\"ratio_ppm\":%u,\"model\":\"%s\",\"events\":%llu,"
        "\"last_event\":\"%s\",\"tamper_signed\":%u,\"tamper_suppressed\":%u,\"sampler_pid\":%u,\"sampler_late_max_ns\":%llu,"
        "\"sampler_gap_max_ns\":%llu,\"sampler_missed\":%llu,\"notary_uid\":%u,\"abilities_denied\":%d,"
        "\"imu\":\"%s\",\"imu_windows\":%llu,\"imu_resets\":%llu,\"imu_errors\":%llu,\"motion_q15\":%d,"
        "\"motion_model\":\"%s\"}\n",
        N.um_a / 1e9, N.um_b / 1e9, (unsigned long long)(N.um_a / 1000), (unsigned long long)(N.um_b / 1000),
        (unsigned long long)N.boot_id, (unsigned long long)(C.n - 1), hash,
        N.last_anchor == UINT64_MAX ? -1LL : (long long)N.last_anchor,
        N.in_gap, N.blk_ab || N.blk_imu, N.scaled, N.last_ratio_ppm, N.cfg.model->source,
        (unsigned long long)N.events, N.events ? cp_type_name(N.last_event) : "",
        N.tamper_signed, N.tamper_suppressed, last_ticks.sampler_pid, (unsigned long long)last_ticks.late_max_ns,
        (unsigned long long)last_ticks.gap_max_ns, (unsigned long long)last_ticks.missed, (unsigned)getuid(), abilities_denied,
        !imu_dev ? "off" : atomic_load(&imu_up) ? "ok" : "absent", (unsigned long long)atomic_load(&imu_windows),
        (unsigned long long)imu.resets, (unsigned long long)imu.errors, motion_now(),
        cp_motion_model.source ? cp_motion_model.source : "none");
}

static int h_read(resmgr_context_t *ctp, io_read_t *msg, RESMGR_OCB_T *vocb)
{
    iofunc_ocb_t *ocb = (iofunc_ocb_t *)vocb;
    int st = iofunc_read_verify(ctp, msg, ocb, NULL);
    if (st != EOK) return st;
    /* pread() arrives as an offset read: use its offset, leave the OCB's alone. */
    off_t off = ocb->offset;
    int positional = 0;
    if ((msg->i.xtype & _IO_XTYPE_MASK) == _IO_XTYPE_OFFSET) {
        const struct _xtype_offset *x = (const struct _xtype_offset *)(&msg->i + 1);
        off = x->offset;
        positional = 1;
    } else if ((msg->i.xtype & _IO_XTYPE_MASK) != _IO_XTYPE_NONE) {
        return ENOSYS;
    }
    struct odo_attr *a = (struct odo_attr *)ocb->attr;
    size_t want = _IO_READ_GET_NBYTES(msg);
    if (want > sizeof outbuf) want = sizeof outbuf;
    ssize_t got = 0;

    pthread_mutex_lock(&mu);
    if (!ready) { pthread_mutex_unlock(&mu); return EAGAIN; }
    if (a->kind == K_CHAIN) {
        a->attr.nbytes = (off_t)cp_chain_export_size(&C);
        got = cp_chain_export_read(&C, (uint64_t)off, outbuf, want);
    } else if (a->kind == K_RECEIPTS) {
        /* Whole 200-byte entries only (a torn tail is never shown); read-only. */
        char p[256];
        struct stat sb;
        uint64_t total = 0;
        snprintf(p, sizeof p, "%s/receipts", sidecar_dir);
        if (stat(p, &sb) == 0) total = (uint64_t)sb.st_size / CP_SIDECAR_ENTRY;
        a->attr.nbytes = (off_t)(total * CP_SIDECAR_ENTRY);
        while (off >= 0 && (uint64_t)got < want && (uint64_t)off / CP_SIDECAR_ENTRY < total) {
            uint8_t ent[CP_SIDECAR_ENTRY];
            uint64_t idx = (uint64_t)off / CP_SIDECAR_ENTRY, in = (uint64_t)off % CP_SIDECAR_ENTRY;
            if (cp_sidecar_read(sidecar_dir, idx, ent) != 0) { if (!got) got = -1; break; }
            size_t take = CP_SIDECAR_ENTRY - (size_t)in;
            if (take > want - (size_t)got) take = want - (size_t)got;
            memcpy(outbuf + got, ent + in, take);
            got += (ssize_t)take;
            off += (off_t)take;
        }
    } else {
        char text[1024];
        size_t len = a->kind == K_KM
            ? (size_t)snprintf(text, sizeof text, "%.3f\n", N.um_a / 1e9)
            : status_json(text, sizeof text);
        if (len >= sizeof text) len = sizeof text - 1;
        a->attr.nbytes = (off_t)len;
        if (off >= 0 && (size_t)off < len) {
            got = (ssize_t)(len - (size_t)off);
            if ((size_t)got > want) got = (ssize_t)want;
            memcpy(outbuf, text + off, (size_t)got);
        }
    }
    pthread_mutex_unlock(&mu);
    if (got < 0) return EIO;
    if (!positional) ocb->offset += got;
    MsgReply(ctp->rcvid, got, outbuf, (size_t)got);
    return _RESMGR_NOREPLY;
}

static int h_devctl(resmgr_context_t *ctp, io_devctl_t *msg, RESMGR_OCB_T *ocb)
{
    int st = iofunc_devctl_default(ctp, msg, ocb);
    if (st != (int)_RESMGR_DEFAULT) return st;
    int e;
    uint64_t before;
    switch (msg->i.dcmd) {
    case DCMD_ODO_CHECKPOINT:
        pthread_mutex_lock(&mu);
        before = C.n;
        e = ready ? cp_notary_checkpoint(&N, cp_now_ns()) : CP_ERR_ARG;
        pthread_mutex_unlock(&mu);
        if (e != CP_OK) return ready ? EIO : EAGAIN;
        break;
    case DCMD_ODO_ANCHOR: {
        pid_t pid;
        uid_t uid;
        client(ctp, &pid, &uid);
        if (uid != uplink_uid) return refuse(ctp, 6);
        /* Size check at the boundary, before any crypto: the message must be exactly one
         * struct odo_anchor and the receipt exactly ODO_RECEIPT_LEN bytes (or absent, len 0).
         * A short or long receipt is refused with EINVAL, never truncated or over-read. */
        if (msg->i.nbytes != sizeof(struct odo_anchor)) return EINVAL;
        struct odo_anchor an;
        memcpy(&an, _DEVCTL_DATA(msg->i), sizeof an);
        if (an.receipt_len != 0 && an.receipt_len != ODO_RECEIPT_LEN) return EINVAL;
        pthread_mutex_lock(&mu);
        before = C.n;
        e = ready ? cp_notary_anchored(&N, cp_now_ns(), an.seq, an.recv_time,
                                       an.receipt_len ? an.receipt : NULL, an.receipt_len)
                  : CP_ERR_ARG;
        if (e == CP_OK) log_event(before);
        pthread_mutex_unlock(&mu);
        if (e == CP_ERR_ARG) return ready ? EINVAL : EAGAIN;
        if (e != CP_OK) return EIO;
        break;
    }
    default:
        return ENOTTY;
    }
    memset(&msg->o, 0, sizeof msg->o);
    return _RESMGR_PTR(ctp, &msg->o, sizeof msg->o);
}

/* ---- sampler input ---- */

static cp_obs_t observe(void)
{
    cp_obs_t o = { .motion_q15 = -1 };
    if (!shm) shm = cp_shm_attach(CP_SHM_TICKS, sizeof *shm, 0);
    if (!shm) return o;
    struct cp_ticks t;
    uint64_t now = cp_now_ns();
    if (!cp_ticks_read(&shm->ticks, &t, 100)) return o;
    last_ticks = t;
    o.ticks_a = t.ticks_a;
    o.ticks_b = t.ticks_b;
    o.sampler_pid = t.sampler_pid;
    o.stale_ns = now > t.mono_ns ? now - t.mono_ns : 0;
    o.ok = atomic_load(&((struct cp_ticks_shm *)shm)->hdr.pid) != 0 && o.stale_ns < CP_STALE_NS;
    o.motion_q15 = (int16_t)motion_now();
    return o;
}

static void *rule_thread(void *arg)
{
    uint64_t period = (uint64_t)(uintptr_t)arg;
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    for (;;) {
        next.tv_nsec += (long)period;
        while (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        cp_obs_t o = observe();
        pthread_mutex_lock(&mu);
        uint64_t before = C.n;
        int e = cp_notary_step(&N, cp_now_ns(), &o);
        log_event(before);
        pthread_mutex_unlock(&mu);
        if (e != CP_OK) {
            fprintf(stderr, "odo-notary: append failed (%d): %s; exiting so the restart is signed as a GAP\n",
                    e, strerror(errno));
            exit(1);
        }
    }
    return NULL;
}

static cp_imu_feat_t imu_feat;

static void imu_sample(void *ctx, const cp_imu_raw_t *r)
{
    (void)ctx;
    double f[CP_IMU_NFEAT];
    if (cp_imu_feat_push(&imu_feat, r, f)) {
        atomic_store(&imu_q15, cp_motion_q15(&cp_motion_model, f));
        atomic_store(&imu_at_ns, cp_now_ns());
        atomic_fetch_add(&imu_windows, 1);
    }
}

/* Reads the MPU-6050 FIFO every 50 ms. A missing sensor is retried every 5 s. A
 * transfer the bus driver never answers blocks only this thread (no ability to kill
 * the driver is kept); the rule thread then sees a stale verdict and uses -1. */
static void *imu_thread(void *arg)
{
    (void)arg;
    cp_imu_feat_init(&imu_feat);
    cp_mpu_init(&imu, imu_dev, CP_MPU_ADDR);
    int last = 0;
    for (;;) {
        if (!imu.up) {
            atomic_store(&imu_up, 0);
            int e = cp_mpu_setup_dev(&imu);
            if (e != 0) {
                if (e != last && e == CP_MPU_NOT_MPU)   /* say so once, not every 5 s */
                    fprintf(stderr, "odo-notary: device at 0x%02x on %s says WHO_AM_I 0x%02x: not an MPU-6050, "
                                    "not configured\n", CP_MPU_ADDR, imu_dev, imu.who);
                else if (e != last && e == CP_MPU_READBACK)
                    fprintf(stderr, "odo-notary: IMU on %s: a rate or range register read back wrong\n", imu_dev);
                last = e;
                sleep(5);
                continue;
            }
            last = 0;
            fprintf(stderr, "odo-notary: IMU found (WHO_AM_I 0x%02x) on %s\n", imu.who, imu_dev);
            cp_imu_feat_restart(&imu_feat);
            atomic_store(&imu_up, 1);
        }
        struct timespec ts = { 0, 50000000 };
        nanosleep(&ts, NULL);
        int n = cp_mpu_poll(&imu, imu_sample, NULL);
        if (n == -2) cp_imu_feat_restart(&imu_feat);
    }
    return NULL;
}

static void *signal_thread(void *arg)
{
    sigset_t *set = arg;
    int sig;
    sigwait(set, &sig);
    pthread_mutex_lock(&mu);
    if (ready) {
        uint64_t before = C.n;
        if (cp_notary_shutdown(&N, cp_now_ns()) == CP_OK) log_event(before);
        cp_chain_close(&C);
    }
    fprintf(stderr, "odo-notary: signal %d, SHUTDOWN signed, exiting\n", sig);
    exit(0);
}

/* ---- privileges ---- */

static int switch_user(const char *name)
{
    struct passwd *pw = getpwnam(name);
    if (!pw) { fprintf(stderr, "odo-notary: no user %s\n", name); return -1; }
    /* The only supplementary group kept is i2c (for the IMU), if the IMU is on and it exists. */
    struct group *gr = imu_dev ? getgrnam("i2c") : NULL;
    gid_t g = gr ? gr->gr_gid : 0;
    imu_group = gr != NULL;
    if (setgroups(gr ? 1 : 0, gr ? &g : NULL) != 0 || setgid(pw->pw_gid) != 0 || setuid(pw->pw_uid) != 0) {
        perror("odo-notary: switch user");
        return -1;
    }
    return 0;
}

/* Deny and lock every ability, root and non-root. Returns the number denied. */
static int drop_abilities(void)
{
    int k = 0;
    for (unsigned id = 0; id < 128; id++)
        if (procmgr_ability(0, PROCMGR_ADN_ROOT | PROCMGR_ADN_NONROOT | PROCMGR_AOP_DENY |
                               PROCMGR_AOP_LOCK | id, PROCMGR_AID_EOL) == EOK)
            k++;
    return k;
}

/* Load the pinned registry PUBLIC key: <dir>/registry.pub, exactly 32 bytes, owned by root and
 * not writable by anyone (installed 0444 by cp-setup.sh), so the notary cannot alter what it
 * trusts. Absent: no key pinned, the legacy unflagged path (an unprovisioned device). Present
 * but wrong: refuse to start rather than silently run unpinned. Returns 0 or -1. */
static int load_registry_pub(const char *dir)
{
    char p[256];
    snprintf(p, sizeof p, "%s/registry.pub", dir);
    int fd = open(p, O_RDONLY);
    if (fd < 0) {
        if (errno == ENOENT) { fprintf(stderr, "odo-notary: no %s: receipts not required (unprovisioned)\n", p); return 0; }
        fprintf(stderr, "odo-notary: %s: %s\n", p, strerror(errno));
        return -1;
    }
    struct stat sb;
    uint8_t buf[33];
    if (fstat(fd, &sb) != 0) {
        fprintf(stderr, "odo-notary: %s: fstat: %s: refusing to start\n", p, strerror(errno));
        close(fd);
        return -1;
    }
    ssize_t n = read(fd, buf, sizeof buf);
    close(fd);
    if (sb.st_uid != 0 || (sb.st_mode & 0222) || n != (ssize_t)sizeof registry_pub) {
        fprintf(stderr, "odo-notary: %s must be exactly 32 bytes, root-owned, read-only: refusing to start\n", p);
        return -1;
    }
    memcpy(registry_pub, buf, sizeof registry_pub);
    registry_pinned = 1;
    fprintf(stderr, "odo-notary: registry key pinned from %s: receipts required\n", p);
    return 0;
}

static void usage(void)
{
    fprintf(stderr, "usage: odo-notary (-V VIN | -D device_id_hex) [-d dir] [-u um_per_tick] [-K]\n"
                    "                  [-U user] [-A uplink_user] [-c core] [-r prio] [-p period_ms]\n"
                    "                  [-I /dev/i2c1 | -I none]\n"
                    "  -D resumes an existing chain by its 32-hex device ID when the VIN is\n"
                    "     unavailable; it never creates a new chain. -V and -D are exclusive.\n");
    exit(2);
}

/* Parse exactly 32 lowercase/uppercase hex chars into 16 bytes. Returns 0 on success. */
static int parse_device_id(const char *h, uint8_t out[CP_DEVICE_ID_SIZE])
{
    if (strlen(h) != 2 * CP_DEVICE_ID_SIZE) return -1;
    for (size_t i = 0; i < CP_DEVICE_ID_SIZE; i++) {
        unsigned v;
        char c0 = h[2 * i], c1 = h[2 * i + 1];
        if (!isxdigit((unsigned char)c0) || !isxdigit((unsigned char)c1)) return -1;
        sscanf(h + 2 * i, "%2x", &v);
        out[i] = (uint8_t)v;
    }
    return 0;
}

int main(int argc, char **argv)
{
    const char *dir = "/data/cp", *vin = NULL, *user = "cpnotary", *uplink = "cpuplink";
    unsigned um = 50000, core = 2, period_ms = 100;
    int prio = 40, create = 0, opt;
    uint8_t device_id[CP_DEVICE_ID_SIZE];
    int have_device_id = 0;
    while ((opt = getopt(argc, argv, "V:D:d:u:KU:A:c:r:p:I:")) != -1) {
        switch (opt) {
        case 'V': vin = optarg; break;
        case 'D':
            if (parse_device_id(optarg, device_id) != 0) {
                fprintf(stderr, "odo-notary: -D needs 32 hex chars (16-byte device ID)\n");
                return 2;
            }
            have_device_id = 1;
            break;
        case 'd': dir = optarg; break;
        case 'u': um = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'K': create = 1; break;
        case 'U': user = optarg; break;
        case 'A': uplink = optarg; break;
        case 'c': core = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'r': prio = atoi(optarg); break;
        case 'p': period_ms = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'I': imu_dev = strcmp(optarg, "none") ? optarg : NULL; break;
        default: usage();
        }
    }
    if ((vin && have_device_id) || (!vin && !have_device_id) || !um || !period_ms) usage();
    struct passwd *up = getpwnam(uplink);
    if (up) uplink_uid = up->pw_uid;
    else fprintf(stderr, "odo-notary: no user %s: anchors will be refused\n", uplink);

    sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, SIGTERM);
    sigaddset(&set, SIGINT);
    pthread_sigmask(SIG_BLOCK, &set, NULL);

    /* 1. As root: pathnames, runmask, priority, memory lock. */
    dispatch_t *dpp = dispatch_create_channel(-1, DISPATCH_FLAG_NOLOCK);
    if (!dpp) { perror("odo-notary: dispatch"); return 1; }
    resmgr_attr_t rattr;
    memset(&rattr, 0, sizeof rattr);
    rattr.nparts_max = 1;
    rattr.msg_max_size = 2048;
    static resmgr_connect_funcs_t cf;
    static resmgr_io_funcs_t iof;
    iofunc_func_init(_RESMGR_CONNECT_NFUNCS, &cf, _RESMGR_IO_NFUNCS, &iof);
    cf.open = h_open;
    cf.unlink = h_unlink;
    cf.rename = h_rename;
    iof.read = h_read;
    iof.write = h_write;
    iof.devctl = h_devctl;
    iof.chmod = h_chmod;
    iof.chown = h_chown;
    iof.utime = h_utime;
    iof.space = h_space;
    static struct odo_attr attrs[4];
    const char *paths[4] = { ODO_KM, ODO_STATUS, ODO_CHAIN, ODO_RECEIPTS };
    for (int i = 0; i < 4; i++) {
        iofunc_attr_init(&attrs[i].attr, S_IFREG | 0444, NULL, NULL);
        attrs[i].kind = i;
        if (resmgr_attach(dpp, &rattr, paths[i], _FTYPE_ANY, 0, &cf, &iof, &attrs[i].attr) == -1) {
            fprintf(stderr, "odo-notary: attach %s: %s\n", paths[i], strerror(errno));
            return 1;
        }
    }
    if (cp_rt_pin_core(core) != 0) { perror("odo-notary: runmask"); return 1; }
    if (cp_rt_fifo(prio) != 0) { perror("odo-notary: SCHED_FIFO"); return 1; }
    if (cp_rt_lock_memory(65536) != 0) { perror("odo-notary: mlockall"); return 1; }

    /* 2. Become the notary user; give up every ability for good. */
    if (getuid() == 0 && switch_user(user) != 0) return 1;
    abilities_denied = drop_abilities();
    fprintf(stderr, "odo-notary: running as uid %u gid %u%s; %d abilities denied and locked\n",
            (unsigned)getuid(), (unsigned)getgid(), imu_group ? " + group i2c" : "", abilities_denied);

    /* 3. Key and chain, as the notary user. */
    umask(077);
    uint8_t sk[CP_SK_SIZE], pk[CP_PK_SIZE];
    int e = cp_key_load(dir, create, sk, pk);
    if (e != CP_OK) { fprintf(stderr, "odo-notary: key in %s: %d (%s)\n", dir, e, strerror(errno)); return 1; }
    sidecar_dir = dir;
    e = load_registry_pub(dir);
    if (e != 0) return 1;
    cp_open_info_t info;
    e = cp_chain_open(&C, dir, sk, pk, &info);
    memset(sk, 0, sizeof sk);
    if (e != CP_OK) { fprintf(stderr, "odo-notary: chain in %s: %d (%s)\n", dir, e, strerror(errno)); return 1; }
    if (info.dropped_bytes)
        fprintf(stderr, "odo-notary: removed %llu bytes of unconfirmed tail\n", (unsigned long long)info.dropped_bytes);

    int mfd = shm_open(BOOT_MARKER, O_RDWR | O_CREAT, 0600);
    uint64_t *marker = NULL;
    if (mfd >= 0 && ftruncate(mfd, sizeof *marker) == 0)
        marker = mmap(NULL, sizeof *marker, PROT_READ | PROT_WRITE, MAP_SHARED, mfd, 0);
    if (marker == MAP_FAILED) marker = NULL;
    int same_boot = marker && C.n && *marker == C.last.boot_id;

    cp_notary_cfg_t cfg;
    cp_notary_cfg_default(&cfg);
    cfg.vin = vin;
    cfg.device_id = have_device_id ? device_id : NULL;
    cfg.um_per_tick = um;
    cfg.registry_pub = registry_pinned ? registry_pub : NULL;
    cfg.sidecar_dir = dir;
    cp_obs_t o = observe();
    pthread_mutex_lock(&mu);
    uint64_t before = C.n;
    e = cp_notary_start(&N, &C, &cfg, cp_now_ns(), same_boot, &o);
    if (e == CP_OK) {
        log_event(before);
        if (marker) *marker = N.boot_id;
        ready = 1;
    }
    pthread_mutex_unlock(&mu);
    if (e != CP_OK) {
        fprintf(stderr, "odo-notary: start refused (%d)%s\n", e,
                e == CP_ERR_ARG ? ": VIN does not match this chain's device" : "");
        return 1;
    }
    fprintf(stderr, "odo-notary: motion model: %s\n", cp_motion_model.source ? cp_motion_model.source : "none");
    fprintf(stderr, "odo-notary: chain %llu records, boot %llu (%s), %.3f km, model: %s\n",
            (unsigned long long)C.n, (unsigned long long)N.boot_id, same_boot ? "same boot" : "new boot",
            N.um_a / 1e9, cfg.model->source);

    /* 4. Threads: rules every period, signals; this thread serves /dev/odo. */
    pthread_t t;
    pthread_create(&t, NULL, signal_thread, &set);
    pthread_create(&t, NULL, rule_thread, (void *)(uintptr_t)(period_ms * 1000000ull));
    if (imu_dev) {   /* below the rule thread */
        pthread_attr_t at;
        struct sched_param sp = { .sched_priority = prio > 10 ? prio - 10 : 1 };
        pthread_attr_init(&at);
        pthread_attr_setinheritsched(&at, PTHREAD_EXPLICIT_SCHED);
        pthread_attr_setschedpolicy(&at, SCHED_FIFO);
        pthread_attr_setschedparam(&at, &sp);
        if (pthread_create(&t, &at, imu_thread, NULL) != 0)
            fprintf(stderr, "odo-notary: IMU thread not started; P(moving) stays n/a\n");
    }
    dispatch_context_t *ctp = dispatch_context_alloc(dpp);
    for (;;) {
        dispatch_context_t *c = dispatch_block(ctp);
        if (c) dispatch_handler(c);
    }
}
