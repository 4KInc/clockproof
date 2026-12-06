/* Per-sample edge counting with an N-sample debounce. Pure logic, shared by
 * odo-sampler and the host simulation (host/test_tick.c). */
#ifndef CP_TICK_H
#define CP_TICK_H

#include <stdint.h>

typedef struct {
    uint8_t level;  /* accepted (debounced) level */
    uint8_t run;    /* consecutive samples that disagree with level */
    uint8_t init;   /* first sample seen */
} cp_deb_t;

/* Feed one raw sample (0/1). A new level is accepted after `need` consecutive
 * samples at that level (need = 1: no debounce). Returns 1 on an accepted
 * rising edge, 0 otherwise. The first sample only sets the level, so whatever
 * the line is doing at start-up is never counted as a tick. */
static inline int cp_deb_step(cp_deb_t *d, unsigned raw, unsigned need)
{
    raw &= 1u;
    if (!d->init) {
        d->init = 1;
        d->level = (uint8_t)raw;
        d->run = 0;
        return 0;
    }
    if (raw == d->level) {
        d->run = 0;
        return 0;
    }
    if (++d->run < need)
        return 0;
    d->level = (uint8_t)raw;
    d->run = 0;
    return raw ? 1 : 0;
}

#endif
