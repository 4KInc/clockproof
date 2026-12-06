/*
 * Shared-memory contract between odo-sampler and odo-notary.
 *
 *   /cp_ticks   odo-sampler   tick counters + timing stats, seqlocked
 *
 * One writer. The notary maps it read-only (PROT_READ), so the OS, not the
 * code, enforces who may write. The sampler never calls the notary: a frozen
 * or killed notary costs zero ticks.
 */
#ifndef CP_SHM_H
#define CP_SHM_H

#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>

#define CP_SHM_TICKS       "/cp_ticks"
#define CP_SHM_MAGIC       0x4B435043u /* "CPCK" */
#define CP_SHM_VERSION     2u /* 2: true lateness, gap stats, missed = samples never taken */

#define CP_SAMPLE_NS       100000ull            /* default sample period: 10 kHz (see host/test_tick.c) */
#define CP_PUBLISH_EVERY   50u                  /* publish every 50 samples = 5 ms at 10 kHz */
#define CP_STALE_NS        50000000ull          /* heartbeat older than 50 ms = GAP */

#define CP_HIST_US         500u                 /* 1 us late-wake buckets, then overflow */
#define CP_GAP_HIST_US     1000u                /* 1 us sample-gap buckets, then overflow */
#define CP_MAX_BACKLOG     20u                  /* samples behind before the sampler gives up on them */

/* GPIO lines (BCM numbering). Wiring: pico/README.md and the main README. */
#define CP_GPIO_A          5  /* header pin 29: Hall A "cluster feed", via the blocker switch */
#define CP_GPIO_B          6  /* header pin 31: Hall B "ABS" */
#define CP_GPIO_MARKER     26 /* header pin 37: toggled every 10,000 ticks of A */

struct cp_ticks {
    uint64_t seq;          /* sampler's publish count */
    uint64_t ticks_a;      /* debounced rising edges on A since the sampler's object was created */
    uint64_t ticks_b;
    uint64_t mono_ns;      /* CLOCK_MONOTONIC time of this publish */
    uint64_t late_max_ns;  /* worst lateness of a sample against its own due time (start + n * period) */
    uint64_t cycles;       /* samples taken */
    uint64_t missed;       /* due samples never taken (backlog of more than CP_MAX_BACKLOG abandoned) */
    uint64_t gap_max_ns;   /* longest real interval between two consecutive samples */
    uint32_t level;        /* debounced levels: bit 0 = A, bit 1 = B */
    uint32_t sampler_pid;
};

struct cp_seq_ticks {
    _Atomic uint32_t seq;  /* odd while being written; 0 = never written */
    struct cp_ticks v;
};

struct cp_hdr {
    _Atomic uint32_t magic;
    uint32_t version;
    _Atomic int32_t pid;   /* the writer's pid, 0 when it exited cleanly */
};

/* /cp_ticks, written by odo-sampler */
struct cp_ticks_shm {
    struct cp_hdr hdr;
    struct cp_seq_ticks ticks;
    _Atomic uint32_t hist_late_us[CP_HIST_US + 1];    /* lateness against the due time */
    _Atomic uint32_t hist_gap_us[CP_GAP_HIST_US + 1]; /* interval since the previous sample */
};

/*
 * Writer side: create the object if needed (mode 0644), map it read-write and
 * initialise it once (zeroes, then `init` if given, then the magic). A
 * restarted writer reuses the object and its contents, so counters survive a
 * sampler restart. NULL on error.
 */
void *cp_shm_create(const char *name, unsigned size, void (*init)(void *));
/*
 * Reader side: map an existing object read-only. Waits up to `wait_ms` for it
 * to exist and be initialised (init time only). NULL on error or timeout.
 */
const void *cp_shm_attach(const char *name, unsigned size, unsigned wait_ms);

/* Seqlock writer/reader. Readers try at most `tries` times; false = no consistent copy. */
void cp_ticks_write(struct cp_seq_ticks *box, const struct cp_ticks *v);
bool cp_ticks_read(const struct cp_seq_ticks *box, struct cp_ticks *out, unsigned tries);

uint64_t cp_now_ns(void);

#endif
