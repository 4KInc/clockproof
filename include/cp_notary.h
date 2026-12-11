/* Notary core: turns tick observations and events into signed records.
 *
 * Portable C, no OS calls besides the chain file: the QNX shell
 * (src/odo_notary.c) feeds it from /cp_ticks and the resource manager, and
 * host/test_notary.c feeds it synthetic tick streams.
 *
 * Rules (docs/FORMAT.md for the record fields, README for the threat model):
 *   checkpoint    every ckpt_mm of A, every ckpt_ns while ticks arrive, every idle_ns otherwise
 *   blocker (AB)  A silent for >= blk_ns since B started moving without it, and
 *                 B faster than blk_min_mtps over the last blk_ns              -> BLOCKER_SUSPECT{1}
 *   blocker (IMU) both silent for >= imu_ns while P(moving) >= imu_on_q15      -> BLOCKER_SUSPECT{2}
 *   scaled feed   k_on windows with A/B below the model's band                 -> SCALED_FEED
 *   A ahead of B  k_on windows with A/B above the band                         -> SENSOR_MISMATCH
 *   sampler stale observation not ok                                           -> GAP{1} ... RESUME{1}
 *   counters back sampler counter lower than the last one seen                 -> COUNTER_RESET
 */
#ifndef CP_NOTARY_H
#define CP_NOTARY_H

#include <stddef.h>
#include <stdint.h>

#include "cp_chain.h"
#include "cp_ratio.h"

typedef struct {
    const char *vin;          /* device identity: must match the chain's GENESIS */
    const uint8_t *device_id; /* resume only: 16-byte device ID to match instead of deriving from vin,
                                 for a chain whose VIN is unavailable. NULL = derive from vin.
                                 Mutually exclusive with a non-empty vin; never creates a GENESIS. */
    uint32_t um_per_tick;     /* calibration; a change is signed as CONFIG */
    uint64_t ckpt_mm;         /* default 100000 (100 m) */
    uint64_t ckpt_ns;         /* default 10 s */
    uint64_t idle_ns;         /* default 300 s */
    uint64_t blk_ns;          /* default 2 s */
    uint32_t blk_min_mtps;    /* default 2000 (2 ticks/s) */
    uint32_t blk_clear_ticks; /* A ticks that end a blocker episode, default 3 */
    uint64_t imu_ns;          /* default 5 s */
    int16_t  imu_on_q15;      /* default 0.9 */
    int16_t  imu_off_q15;     /* default 0.5 */
    uint32_t tamper_per_s;    /* TAMPER_ATTEMPT records per second at most, default 5 */
    uint64_t tamper_summary_ns; /* max latency before suppressed attempts flush to a TAMPER_SUMMARY, default 10 s */
    const cp_ratio_model_t *model; /* default &cp_ratio_model */
    const uint8_t *registry_pub;   /* pinned registry key (32 bytes), NULL = receipts not required */
    const char *sidecar_dir;       /* where verified receipts are kept, NULL = none */
    uint32_t rej_per_s;            /* RECEIPT_REJECTED records per second at most, default 5 */
} cp_notary_cfg_t;

void cp_notary_cfg_default(cp_notary_cfg_t *cfg);

/* One reading of the sampler's shared memory. */
typedef struct {
    int      ok;              /* 0: no consistent copy, or heartbeat stale */
    uint64_t stale_ns;        /* heartbeat age when !ok, if known */
    uint64_t ticks_a, ticks_b;
    uint32_t sampler_pid;
    int16_t  motion_q15;      /* P(moving) from the IMU classifier, -1 = no IMU */
} cp_obs_t;

#define CP_NOTARY_RING 64  /* steps of B history for the blocker rate (64 x 100 ms > 2 s) */

typedef struct {
    cp_notary_cfg_t cfg;
    cp_chain_t *chain;

    /* distance */
    uint64_t um_a, um_b;            /* odometer and witness in micrometres */
    uint64_t raw_a, raw_b;          /* last sampler counters seen */
    uint32_t pid;
    int16_t  motion;
    uint32_t chain_um_per_tick;     /* calibration in force in the chain */

    /* record cadence */
    uint64_t last_rec_ns, last_rec_um_a;
    int      moved_since_rec;
    uint64_t now;
    uint64_t boot_id;

    /* gap */
    int      in_gap;

    /* AB blocker */
    uint64_t t_a_last;              /* time of A's last tick */
    uint64_t b_since_a;             /* B ticks since A's last tick */
    uint64_t t_b_first;             /* first B tick after A's last tick */
    struct { uint64_t t, db; } b_ring[CP_NOTARY_RING];
    unsigned b_ring_i;
    int      blk_ab;
    int64_t  blk_ab_gap0;           /* (B - A) in um when A stopped */
    uint32_t blk_a_resume;

    /* IMU blocker */
    int      blk_imu;
    uint64_t imu_still_since, imu_low_since;

    /* ratio windows */
    uint64_t win_a, win_b, win_t0;
    uint32_t run_low, run_high, run_ok;
    uint64_t run_a0_um, run_b0_um;  /* totals at the start of the current low run */
    uint64_t win_prev_a_um, win_prev_b_um; /* totals at the start of the previous window */
    int      scaled;
    uint64_t sc_a0_um, sc_b0_um;    /* totals at the start of the scaled episode */
    int      mismatch;
    uint32_t last_ratio_ppm;

    /* anchors and tamper */
    uint64_t last_anchor;           /* UINT64_MAX = none */
    uint64_t tamper_window_ns;
    uint32_t tamper_in_window, tamper_suppressed;
    uint32_t tamper_signed;         /* TAMPER_ATTEMPT records signed since start */
    uint32_t tamper_sum_pending;    /* suppressed attempts not yet written to a TAMPER_SUMMARY */
    uint64_t tamper_sum_first, tamper_sum_last; /* mono_ns of the first/last pending suppressed attempt */

    /* receipts: own rate limit and suppressed count, independent of tamper's */
    uint64_t rej_window_ns;
    uint32_t rej_in_window, rej_suppressed;
    uint32_t rej_signed;            /* RECEIPT_REJECTED (non-summary) records signed since start */
    uint32_t rej_sum_pending;       /* suppressed rejections not yet written to a summary */
    uint64_t rej_sum_first;         /* mono_ns of the first pending suppressed rejection */
    uint8_t  last_commit[16];       /* commitment of the newest ANCHORED if it was receipt-flagged */
    int      last_commit_valid;
    int      reg_fp_valid;          /* a registry-key CONFIG exists in the chain */
    uint64_t reg_fp;                /* its fingerprint (first 8 bytes of key_id, little-endian) */
    uint64_t real_a, real_b;        /* ticks of the newest record that is not a receipt-flagged ANCHORED */

    /* counts for status */
    uint64_t events;
    uint16_t last_event;
} cp_notary_t;

/*
 * Open the notary on an opened chain and write the start records:
 *   empty chain             GENESIS
 *   new boot                BOOT (after SHUTDOWN) or POWERLOSS, then CONFIG if the calibration changed
 *   same boot (restart)     GAP{notary restart} and RESUME; counters lower than the
 *                           last record -> COUNTER_RESET
 * `same_boot` comes from the shell (a marker that does not survive reboot); it is
 * ignored if `now` is earlier than the last record's mono_ns. Returns CP_OK, a
 * chain error, or CP_ERR_ARG if cfg->vin does not match the chain's device.
 */
int cp_notary_start(cp_notary_t *n, cp_chain_t *c, const cp_notary_cfg_t *cfg,
                    uint64_t now, int same_boot, const cp_obs_t *obs);

/* Feed one observation (every 100 ms). Appends whatever records the rules call for. */
int cp_notary_step(cp_notary_t *n, uint64_t now, const cp_obs_t *obs);

/* A refused write path. err = the errno returned to the client. */
int cp_notary_tamper(cp_notary_t *n, uint64_t now, uint32_t pid, uint32_t uid, uint16_t path, uint16_t err);

/* The registry acknowledged up to `seq`; recv_time as it reported it.
 * `entry`/`len`: the registry's receipt as stored in the sidecar, R(104) || sig(64) ||
 * pubkey(32) = 200 bytes.
 *   entry NULL/0, no key pinned   legacy unflagged ANCHORED from seq/recv_time
 *   entry NULL/0, key pinned      rejected (reason 6)
 *   entry present                 verified against cfg.registry_pub; on success it is
 *                                 appended to the sidecar (fsync) and THEN an ANCHORED
 *                                 flagged CP_FLAG_RECEIPT is signed whose ticks_a/ticks_b
 *                                 hold the receipt commitment verbatim
 * A rejected receipt signs a rate-limited RECEIPT_REJECTED{aux=reason 1..6, aux2=seq}
 * (reasons: 1 bad sig, 2 wrong key, 3 wrong device, 4 seq/head/km mismatch or not
 * advancing, 5 bad size, 6 receipt required) and returns CP_ERR_ARG. Re-delivering
 * the receipt of the newest flagged ANCHORED is a no-op returning CP_OK.
 * Legacy path: CP_ERR_ARG (nothing signed) if seq is not an earlier record or does
 * not advance. Suppressed rejections are counted apart from tamper's and flushed as
 * RECEIPT_REJECTED{aux=0 (summary), aux2=count}. */
int cp_notary_anchored(cp_notary_t *n, uint64_t now, uint64_t seq, uint32_t recv_time,
                       const uint8_t *entry, size_t len);

/* Force a checkpoint (devctl). */
int cp_notary_checkpoint(cp_notary_t *n, uint64_t now);

int cp_notary_shutdown(cp_notary_t *n, uint64_t now);

static inline uint64_t cp_notary_km_mm(const cp_notary_t *n) { return n->um_a / 1000u; }

#endif
