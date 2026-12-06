/*
 * odo-sampler: counts wheel ticks on GPIO 5 (A, cluster feed) and GPIO 6
 * (B, ABS witness) at a fixed rate on its own core, and publishes the counts
 * to /cp_ticks (seqlocked). It never talks to any other process.
 *
 *   odo-sampler [-p period_us] [-d debounce] [-c core] [-r prio] [-m spin|timer] [-v] [-U user] [-N]
 *
 * Defaults: 100 us (10 kHz), 2-sample debounce, core 3, SCHED_FIFO 60, spin.
 * host/test_tick.c shows why 100 us: 200 us is exact at 1250 Hz with no margin.
 *
 * Timing: QNX ticks at 1 ms by default and aligns ordinary timer expiries to
 * that tick, so a clock_nanosleep loop could not run at 10 kHz. Mode "timer"
 * uses a high-resolution periodic timer (tolerance 1 ns; needs the
 * HIGH_RESOLUTION_TIMER ability, which root has) that sends a pulse each period.
 * Mode "spin" (the default) busy-polls the clock on the dedicated core instead.
 * Measured on the Pi 5 with full load on cores 0-2 (results/d1-sampler-timing.txt):
 * the timer's samples ran up to 316 us late (gaps up to 399 us); spin stayed
 * within 25 us late and 123 us gaps. host/test_tick.c (every sample uniformly
 * late by up to J, harsher than the measured spread): J = 320 us loses 616 of
 * 20,000 ticks at 1.25 kHz; J = 20 us is exact up to 2.5 kHz. Spin keeps that margin. Core 3 does nothing else, so spinning
 * on it costs nothing.
 *
 * Needs root to map the RP1 registers and to set the timer's tolerance. Once
 * that is done (registers mapped, shared memory open, core, priority, memory
 * locked, timer created with its tolerance), it drops to user cpsampler and
 * denies and locks every ability, root and non-root, then arms the timer.
 * It then re-tries the privileged steps and logs the errno each returns.
 * -N keeps root and every ability (for comparison runs only).
 */
#include <errno.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/neutrino.h>
#include <sys/siginfo.h>
#include <time.h>
#include <unistd.h>
#include <pthread.h>
#include <grp.h>
#include <pwd.h>
#include <sys/procmgr.h>

#include "cp_rt.h"
#include "cp_shm.h"
#include "cp_tick.h"
#include "rp1_gpio.h"

#define PULSE_CODE_TICK (_PULSE_CODE_MINAVAIL + 1)
#define MARKER_EVERY    10000u

static volatile sig_atomic_t stop;
static void on_signal(int sig) { (void)sig; stop = 1; }

static struct cp_ticks_shm *shm;

static void usage(void)
{
    fprintf(stderr, "usage: odo-sampler [-p period_us] [-d debounce] [-c core] [-r prio] [-m spin|timer] [-v]\n"
                    "                   [-U user] [-N]\n");
    exit(2);
}

/* Switch to `user`, then deny and lock all abilities. Returns abilities denied, or -1. */
static int drop_privileges(const char *user)
{
    struct passwd *pw = getpwnam(user);
    if (!pw) { fprintf(stderr, "odo-sampler: no user %s\n", user); return -1; }
    if (setgroups(0, NULL) != 0 || setgid(pw->pw_gid) != 0 || setuid(pw->pw_uid) != 0) {
        perror("odo-sampler: switch user");
        return -1;
    }
    int k = 0;
    for (unsigned id = 0; id < 128; id++)
        if (procmgr_ability(0, PROCMGR_ADN_ROOT | PROCMGR_ADN_NONROOT | PROCMGR_AOP_DENY |
                               PROCMGR_AOP_LOCK | id, PROCMGR_AID_EOL) == EOK)
            k++;
    return k;
}

/* After the drop: try what root could do, and log what QNX actually returns. */
static void self_test(void)
{
    struct rp1_gpio g2;
    errno = 0;
    bool mapped = rp1_gpio_open(&g2, false);
    int e1 = errno;
    errno = 0;
    int r2 = setuid(0);
    int e2 = errno;
    struct sched_param sp = {.sched_priority = 200};
    int e3 = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    fprintf(stderr, "odo-sampler: after drop: map RP1 again: %s (errno %d %s); setuid(0): %s (errno %d %s); "
                    "raise to FIFO 200: errno %d %s\n",
            mapped ? "ALLOWED" : "refused", e1, strerror(e1), r2 == 0 ? "ALLOWED" : "refused", e2, strerror(e2),
            e3, strerror(e3));
}

/* -v: a low-priority thread on core 0 that prints what the sampler publishes. */
static void *verbose_thread(void *arg)
{
    (void)arg;
    cp_rt_pin_core(0);
    struct timespec d = {0, 200000000};
    while (!stop) {
        struct cp_ticks t;
        if (cp_ticks_read(&shm->ticks, &t, 100))
            printf("A %llu (%u)  B %llu (%u)  cycles %llu  late_max %llu ns  missed %llu\n",
                   (unsigned long long)t.ticks_a, t.level & 1u, (unsigned long long)t.ticks_b, (t.level >> 1) & 1u,
                   (unsigned long long)t.cycles, (unsigned long long)t.late_max_ns, (unsigned long long)t.missed);
        fflush(stdout);
        nanosleep(&d, NULL);
    }
    return NULL;
}

int main(int argc, char **argv)
{
    unsigned period_us = 100, need = 2, core = 3;
    int prio = 60, verbose = 0, spin = 1, keep_root = 0;
    const char *user = "cpsampler";
    int c;
    while ((c = getopt(argc, argv, "p:d:c:r:m:vU:N")) != -1) {
        switch (c) {
        case 'p': period_us = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'd': need = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'c': core = (unsigned)strtoul(optarg, NULL, 0); break;
        case 'r': prio = atoi(optarg); break;
        case 'm':
            if (strcmp(optarg, "spin") == 0) spin = 1;
            else if (strcmp(optarg, "timer") == 0) spin = 0;
            else usage();
            break;
        case 'v': verbose = 1; break;
        case 'U': user = optarg; break;
        case 'N': keep_root = 1; break;
        default: usage();
        }
    }
    if (period_us < 20 || period_us > 10000 || need < 1 || need > 8 || core > 3 || prio < 1 || prio > 254)
        usage();
    const uint64_t period_ns = (uint64_t)period_us * 1000u;

    struct rp1_gpio g;
    if (!rp1_gpio_open(&g, false)) {
        perror("odo-sampler: map RP1 (run as root)");
        return 1;
    }
    if (!rp1_gpio_input(&g, CP_GPIO_A, true) || !rp1_gpio_input(&g, CP_GPIO_B, true) ||
        !rp1_gpio_output(&g, CP_GPIO_MARKER, false)) {
        fprintf(stderr, "odo-sampler: GPIO setup failed\n");
        return 1;
    }

    shm = cp_shm_create(CP_SHM_TICKS, sizeof *shm, NULL);
    if (!shm) {
        perror("odo-sampler: shm " CP_SHM_TICKS);
        return 1;
    }
    /* Resume from what we last published, so a restart doesn't zero the counts.
     * (Ticks during the restart itself are lost; the notary records a GAP.) */
    struct cp_ticks t;
    memset(&t, 0, sizeof t);
    if (!cp_ticks_read(&shm->ticks, &t, 1000))
        memset(&t, 0, sizeof t);
    t.late_max_ns = 0;
    t.gap_max_ns = 0;
    t.sampler_pid = (uint32_t)getpid();

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);

    pthread_t vt;
    if (verbose && pthread_create(&vt, NULL, verbose_thread, NULL) != 0)
        verbose = 0;

    if (cp_rt_pin_core(core) != 0) { perror("odo-sampler: runmask"); return 1; }
    if (cp_rt_fifo(prio) != 0) { perror("odo-sampler: SCHED_FIFO"); return 1; }
    if (cp_rt_lock_memory(32768) != 0) { perror("odo-sampler: mlockall"); return 1; }

    fprintf(stderr, "odo-sampler: pid %d, core %u, FIFO %d, %u us (%s), debounce %u\n",
            getpid(), core, prio, period_us, spin ? "spin" : "hr timer", need);

    int chid = -1;
    timer_t timer;
    struct itimerspec tol, its;
    uint64_t start = cp_now_ns(); /* origin of the sample grid: sample k is due at start + k*period */
    if (!spin) {
        chid = ChannelCreate(_NTO_CHF_PRIVATE);
        int coid = chid == -1 ? -1 : ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
        struct sigevent ev;
        SIGEV_PULSE_INIT(&ev, coid, prio, PULSE_CODE_TICK, 0);
        memset(&tol, 0, sizeof tol);
        tol.it_value.tv_nsec = 1; /* high-resolution: fire as close to the time as the hardware can */
        memset(&its, 0, sizeof its);
        its.it_value.tv_nsec = (long)period_ns;
        its.it_interval.tv_nsec = (long)period_ns;
        if (coid == -1 || timer_create(CLOCK_MONOTONIC, &ev, &timer) != 0 ||
            timer_settime(timer, TIMER_TOLERANCE, &tol, NULL) != 0) {
            perror("odo-sampler: high-resolution timer");
            return 1;
        }
    }

    /* Everything privileged is done. Drop, then arm the timer, so a timer that
     * needed the ability at arm time would fail here rather than run coarse. */
    if (keep_root) {
        fprintf(stderr, "odo-sampler: -N: keeping root and all abilities (comparison run)\n");
    } else {
        int denied = drop_privileges(user);
        if (denied < 0) return 1;
        fprintf(stderr, "odo-sampler: now uid %d gid %d, %d abilities denied and locked\n",
                (int)getuid(), (int)getgid(), denied);
        self_test();
    }

    if (!spin) {
        start = cp_now_ns();
        if (timer_settime(timer, 0, &its, NULL) != 0) {
            perror("odo-sampler: arm timer after dropping privileges");
            return 1;
        }
        fprintf(stderr, "odo-sampler: hr timer armed, %u us\n", period_us);
    }

    cp_deb_t da = {0}, db = {0};
    uint64_t n = 0;               /* index of the due time this sample serves: due = start + n*period */
    uint64_t late_max = 0, gap_max = 0, missed = t.missed, cycles = t.cycles;
    unsigned since_publish = 0;

    if (spin)
        start = cp_now_ns(); /* nothing slow may run between here and the loop */
    uint64_t prev = start;
    while (!stop) {
        if (spin) {
            uint64_t due = start + (n + 1) * period_ns; /* if behind, sample back to back until caught up */
            while (cp_now_ns() < due && !stop)
                ;
        } else {
            struct _pulse p;
            if (MsgReceivePulse(chid, &p, sizeof p, NULL) == -1) {
                if (errno == EINTR) continue;
                break;
            }
        }
        uint32_t in = rp1_gpio_in_all(&g);
        uint64_t now = cp_now_ns();

        /* Every due time gets one sample, possibly late (timer pulses queue up,
         * so a late wake is followed by back-to-back samples). Lateness is
         * measured against this sample's own due time and may exceed a period.
         * If the sampler falls more than CP_MAX_BACKLOG samples behind, those
         * samples are abandoned and counted as missed. What decides whether a
         * tick can be lost is the real gap between consecutive samples. */
        n++;
        uint64_t k = (now - start) / period_ns; /* latest due time already passed */
        if (k > n + CP_MAX_BACKLOG) {
            missed += k - n;
            n = k;
        }
        uint64_t due = start + n * period_ns;
        uint64_t late = now > due ? now - due : 0;
        uint64_t gap = now - prev;
        prev = now;
        if (late > late_max) late_max = late;
        if (gap > gap_max) gap_max = gap;
        uint64_t us = late / 1000u, gus = gap / 1000u;
        atomic_fetch_add_explicit(&shm->hist_late_us[us < CP_HIST_US ? us : CP_HIST_US], 1, memory_order_relaxed);
        atomic_fetch_add_explicit(&shm->hist_gap_us[gus < CP_GAP_HIST_US ? gus : CP_GAP_HIST_US], 1,
                                  memory_order_relaxed);
        cycles++;

        if (cp_deb_step(&da, in >> CP_GPIO_A, need)) {
            t.ticks_a++;
            if (t.ticks_a % MARKER_EVERY == 0)
                rp1_gpio_toggle(&g, CP_GPIO_MARKER);
        }
        if (cp_deb_step(&db, in >> CP_GPIO_B, need))
            t.ticks_b++;

        if (++since_publish >= CP_PUBLISH_EVERY) {
            since_publish = 0;
            t.seq++;
            t.mono_ns = now;
            t.late_max_ns = late_max;
            t.gap_max_ns = gap_max;
            t.cycles = cycles;
            t.missed = missed;
            t.level = (uint32_t)da.level | ((uint32_t)db.level << 1);
            cp_ticks_write(&shm->ticks, &t);
        }
    }

    /* Final publish, then mark a clean exit. */
    t.seq++;
    t.mono_ns = cp_now_ns();
    t.late_max_ns = late_max;
    t.gap_max_ns = gap_max;
    t.cycles = cycles;
    t.missed = missed;
    cp_ticks_write(&shm->ticks, &t);
    atomic_store(&shm->hdr.pid, 0);
    if (!spin) timer_delete(timer);
    stop = 1;
    if (verbose) pthread_join(vt, NULL);
    fprintf(stderr, "odo-sampler: stopped. A %llu B %llu cycles %llu late_max %llu ns gap_max %llu ns missed %llu\n",
            (unsigned long long)t.ticks_a, (unsigned long long)t.ticks_b, (unsigned long long)cycles,
            (unsigned long long)late_max, (unsigned long long)gap_max, (unsigned long long)missed);
    return 0;
}
