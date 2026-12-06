/*
 * odo-ticks: read what odo-sampler publishes in /cp_ticks.
 *
 *   odo-ticks                 print the counters once
 *   odo-ticks -w              print every 200 ms until Ctrl-C
 *   odo-ticks -s FILE         save a snapshot (counters + late-wake histogram)
 *   odo-ticks -d FILE [-n N]  compare with a saved snapshot: ticks counted on A and B,
 *                             samples missed and the late-wake distribution in between.
 *                             With -n, exit 0 only if A (and B, if it moved) counted
 *                             exactly N and no sample was missed.
 *
 *   odo-ticks -t MS           trace: "T mono_ns ticks_a ticks_b level" every MS ms when a count
 *                             or level changed, and at least once a second, until killed.
 *                             mono_ns is the sampler's publish time (CLOCK_MONOTONIC, the
 *                             clock records are stamped with), so the rig tests can time
 *                             a rule against the moment A stopped (tools/cp-rig.py).
 *   odo-ticks -m LABEL        print "M now_ns LABEL" (CLOCK_MONOTONIC now): a mark for the trace.
 *
 * Every mode only reads the shared memory (seqlock): the sampler never waits on it.
 *
 * M2: odo-ticks -s /tmp/m2.snap; run the Pico + odo-load; odo-ticks -d /tmp/m2.snap -n 1000000
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "cp_shm.h"

struct snap {
    uint32_t magic;
    struct cp_ticks t;
    uint32_t hist[CP_HIST_US + 1];
    uint32_t gap[CP_GAP_HIST_US + 1];
};
#define SNAP_MAGIC 0x32414E53u /* "SNA2": layout with the gap histogram */

static const struct cp_ticks_shm *shm;

static int take(struct snap *s)
{
    memset(s, 0, sizeof *s);
    s->magic = SNAP_MAGIC;
    if (!cp_ticks_read(&shm->ticks, &s->t, 1000)) return -1;
    for (unsigned i = 0; i <= CP_HIST_US; i++)
        s->hist[i] = atomic_load_explicit(&shm->hist_late_us[i], memory_order_relaxed);
    for (unsigned i = 0; i <= CP_GAP_HIST_US; i++)
        s->gap[i] = atomic_load_explicit(&shm->hist_gap_us[i], memory_order_relaxed);
    return 0;
}

/* Print p99, p99.9 and the worst bucket of the difference of two 1 us histograms. */
static void print_hist(const char *label, const uint32_t *now, const uint32_t *was, unsigned n)
{
    uint64_t total = 0, acc = 0, worst = 0, p99 = 0, p999 = 0;
    for (unsigned i = 0; i <= n; i++) {
        uint32_t d = now[i] - was[i];
        total += d;
        if (d) worst = i;
    }
    int got99 = 0, got999 = 0;
    for (unsigned i = 0; i <= n && total; i++) {
        acc += now[i] - was[i];
        if (!got99 && acc * 100 >= total * 99) { p99 = i; got99 = 1; }
        if (!got999 && acc * 1000 >= total * 999) { p999 = i; got999 = 1; }
    }
    printf("%s: p99<%llu p99.9<%llu max %s%llu us (1 us buckets; samples %llu)\n", label,
           (unsigned long long)p99 + 1, (unsigned long long)p999 + 1, worst == n ? ">=" : "<",
           (unsigned long long)(worst == n ? n : worst + 1), (unsigned long long)total);
}

static void print_ticks(const struct cp_ticks *t)
{
    uint64_t age = cp_now_ns() - t->mono_ns;
    printf("A %llu (level %u)  B %llu (level %u)  cycles %llu  late_max %llu ns  gap_max %llu ns  missed %llu  "
           "sampler pid %u, %s (%.1f ms old)\n",
           (unsigned long long)t->ticks_a, t->level & 1u, (unsigned long long)t->ticks_b, (t->level >> 1) & 1u,
           (unsigned long long)t->cycles, (unsigned long long)t->late_max_ns, (unsigned long long)t->gap_max_ns,
           (unsigned long long)t->missed,
           t->sampler_pid, atomic_load(&shm->hdr.pid) ? "running" : "stopped", age / 1e6);
}

int main(int argc, char **argv)
{
    int watch = 0, c, trace_ms = 0;
    const char *save = NULL, *diff = NULL, *mark = NULL;
    long long expect = -1;
    while ((c = getopt(argc, argv, "ws:d:n:t:m:")) != -1) {
        switch (c) {
        case 'w': watch = 1; break;
        case 's': save = optarg; break;
        case 'd': diff = optarg; break;
        case 'n': expect = atoll(optarg); break;
        case 't': trace_ms = atoi(optarg); break;
        case 'm': mark = optarg; break;
        default:
            fprintf(stderr, "usage: odo-ticks [-w] [-s FILE] [-d FILE [-n N]] [-t MS] [-m LABEL]\n");
            return 2;
        }
    }
    if (mark) {   /* needs no sampler */
        printf("M %llu %s\n", (unsigned long long)cp_now_ns(), mark);
        return 0;
    }
    shm = cp_shm_attach(CP_SHM_TICKS, sizeof *shm, 1000);
    if (!shm) {
        perror("odo-ticks: " CP_SHM_TICKS " (is odo-sampler running?)");
        return 1;
    }

    struct snap now;
    if (save) {
        if (take(&now) != 0) { fprintf(stderr, "odo-ticks: no consistent read\n"); return 1; }
        FILE *f = fopen(save, "wb");
        if (!f || fwrite(&now, sizeof now, 1, f) != 1) { perror(save); return 1; }
        fclose(f);
        print_ticks(&now.t);
        printf("snapshot saved to %s\n", save);
        return 0;
    }

    if (diff) {
        struct snap was;
        FILE *f = fopen(diff, "rb");
        if (!f || fread(&was, sizeof was, 1, f) != 1 || was.magic != SNAP_MAGIC) {
            fprintf(stderr, "odo-ticks: %s is not a snapshot\n", diff);
            return 1;
        }
        fclose(f);
        if (take(&now) != 0) { fprintf(stderr, "odo-ticks: no consistent read\n"); return 1; }
        if (now.t.sampler_pid != was.t.sampler_pid)
            printf("WARNING: the sampler restarted since the snapshot (pid %u -> %u)\n",
                   was.t.sampler_pid, now.t.sampler_pid);

        uint64_t da = now.t.ticks_a - was.t.ticks_a, db = now.t.ticks_b - was.t.ticks_b;
        uint64_t dc = now.t.cycles - was.t.cycles, dm = now.t.missed - was.t.missed;
        double secs = (double)(now.t.mono_ns - was.t.mono_ns) / 1e9;
        printf("ticks_a=%llu ticks_b=%llu cycles=%llu missed=%llu seconds=%.3f (expected cycles %.0f at %u us)\n",
               (unsigned long long)da, (unsigned long long)db, (unsigned long long)dc,
               (unsigned long long)dm, secs, secs * 1e9 / CP_SAMPLE_NS, (unsigned)(CP_SAMPLE_NS / 1000));
        print_hist("lateness vs due time", now.hist, was.hist, CP_HIST_US);
        print_hist("gap between samples ", now.gap, was.gap, CP_GAP_HIST_US);
        printf("sampler since start: late_max %llu ns, gap_max %llu ns\n", (unsigned long long)now.t.late_max_ns,
               (unsigned long long)now.t.gap_max_ns);
        if (expect >= 0) {
            int ok = da == (uint64_t)expect && (db == 0 || db == (uint64_t)expect) && dm == 0;
            printf("%s: expected %lld on A%s, got A %llu, B %llu, missed %llu\n", ok ? "PASS" : "FAIL",
                   expect, db ? " and B" : "", (unsigned long long)da, (unsigned long long)db,
                   (unsigned long long)dm);
            return ok ? 0 : 1;
        }
        return 0;
    }

    if (trace_ms > 0) {
        struct cp_ticks last = { 0 };
        uint64_t last_print = 0;
        struct timespec ts = { trace_ms / 1000, (long)(trace_ms % 1000) * 1000000L };
        printf("# odo-ticks trace every %d ms: T mono_ns ticks_a ticks_b level\n", trace_ms);
        for (;;) {
            struct cp_ticks t;
            if (cp_ticks_read(&shm->ticks, &t, 100) &&
                (t.ticks_a != last.ticks_a || t.ticks_b != last.ticks_b || t.level != last.level ||
                 t.mono_ns - last_print >= 1000000000ull || !last_print)) {
                printf("T %llu %llu %llu %u\n", (unsigned long long)t.mono_ns, (unsigned long long)t.ticks_a,
                       (unsigned long long)t.ticks_b, t.level);
                fflush(stdout);
                last = t;
                last_print = t.mono_ns;
            }
            nanosleep(&ts, NULL);
        }
    }

    do {
        if (take(&now) == 0) print_ticks(&now.t);
        else printf("(no consistent read)\n");
        fflush(stdout);
        if (watch) {
            struct timespec ts = {0, 200000000};
            nanosleep(&ts, NULL);
        }
    } while (watch);
    return 0;
}
