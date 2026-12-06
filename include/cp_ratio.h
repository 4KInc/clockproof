/* A/B tick-ratio model used by the notary's scaled-feed rule.
 *
 * The notary closes a window every `window_b` ticks of B (the witness) and
 * computes ratio = ticks_a / ticks_b in parts per million. The thresholds
 * depend on speed: each band covers B rates up to `max_mtps` (milli-ticks per
 * second). Everything is integer arithmetic, constant time, no allocation.
 *
 * tools/train_ratio.py writes include/cp_ratio_model_gen.h from recorded rig
 * runs. Without that file the notary uses the fixed tolerance in cp_ratio.c,
 * and says so in /dev/odo/status (`source`).
 */
#ifndef CP_RATIO_H
#define CP_RATIO_H

#include <stdint.h>

#define CP_RATIO_MAX_BANDS 4

typedef struct {
    uint32_t max_mtps;  /* band applies to B rates <= this (milli-ticks/s); last band UINT32_MAX */
    uint32_t lo_ppm;    /* ratio below this: A under-counting (scaled feed) */
    uint32_t hi_ppm;    /* ratio above this: A over-counting (SENSOR_MISMATCH) */
} cp_ratio_band_t;

typedef struct {
    const char *source;     /* "fixed tolerance" or a description of the training data */
    uint32_t window_b;      /* B ticks per window */
    uint32_t k_on;          /* consecutive out-of-band windows to open an episode */
    uint32_t k_off;         /* consecutive in-band windows to close it */
    uint32_t stop_ticks;    /* B ticks with no A tick that void the window (that is a blocker, not scaling) */
    uint32_t nbands;
    cp_ratio_band_t band[CP_RATIO_MAX_BANDS];
} cp_ratio_model_t;

extern const cp_ratio_model_t cp_ratio_model;

const cp_ratio_band_t *cp_ratio_band(const cp_ratio_model_t *m, uint32_t b_mtps);

#endif
