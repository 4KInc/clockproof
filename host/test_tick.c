/* Host simulation of odo-sampler's counting: a 50 % square wave sampled at a
 * fixed period with random wake-up jitter, through the same debounce code.
 * Prints the miss rate for each (sample period, debounce, pulse rate) so the
 * speed limits quoted in the README come from a computation, not a guess.
 *
 *   test_tick          run the table + assertions (exit 1 if an assertion fails)
 */
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>

#include "cp_tick.h"

static uint64_t rng = 0x9E3779B97F4A7C15ull;
static uint64_t xorshift(void)
{
    rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17;
    return rng;
}

/* Square wave: high for the first half of each period, starting at `phase_ns`. */
static unsigned wave(uint64_t t_ns, uint64_t period_ns, uint64_t phase_ns)
{
    if (t_ns < phase_ns) return 0;
    return ((t_ns - phase_ns) % period_ns) < period_ns / 2;
}

/* Count rising edges of `pulses` pulses at `hz`, sampled every `sample_ns`
 * with uniform jitter in [0, jitter_ns] (wake-ups are only ever late). */
static uint64_t simulate(uint64_t pulses, double hz, uint64_t sample_ns, unsigned need, uint64_t jitter_ns)
{
    uint64_t period = (uint64_t)(1e9 / hz + 0.5);
    uint64_t phase = 1000000 + xorshift() % period;      /* line idle low for ~1 ms first */
    uint64_t end = phase + pulses * period + 2000000;     /* and 2 ms after */
    cp_deb_t d = {0};
    uint64_t ticks = 0;
    for (uint64_t k = 0;; k++) {
        uint64_t t = k * sample_ns + (jitter_ns ? xorshift() % (jitter_ns + 1) : 0);
        if (t > end) break;
        unsigned raw = (t >= phase + pulses * period) ? 0 : wave(t, period, phase);
        ticks += (uint64_t)cp_deb_step(&d, raw, need);
    }
    return ticks;
}

static int failures;
static void expect(int ok, const char *what)
{
    if (!ok) { failures++; fprintf(stderr, "FAIL: %s\n", what); }
}

int main(void)
{
    /* Unit checks of the debounce itself. */
    cp_deb_t d = {0};
    expect(cp_deb_step(&d, 1, 2) == 0, "first sample high is not an edge");
    expect(cp_deb_step(&d, 0, 2) == 0 && cp_deb_step(&d, 0, 2) == 0, "falling edge never counts");
    expect(cp_deb_step(&d, 1, 2) == 0, "one high sample is not enough");
    expect(cp_deb_step(&d, 1, 2) == 1, "second high sample counts");
    expect(cp_deb_step(&d, 1, 2) == 0, "staying high does not count again");
    expect(cp_deb_step(&d, 0, 2) == 0 && cp_deb_step(&d, 1, 2) == 0 && cp_deb_step(&d, 1, 2) == 0,
           "a one-sample low glitch is filtered");

    const uint64_t N = 20000;
    struct { uint64_t sample_us; unsigned need; } cfg[] = { {200, 2}, {100, 2}, {100, 1}, {50, 2} };
    double rates[] = { 500, 1000, 1250, 1500, 2000, 2500, 3000 };
    uint64_t jitters_us[] = { 0, 20, 50, 100, 320 }; /* 320: worst hr-timer lateness measured under load (results/d1-sampler-timing.txt) */

    printf("Simulated counts of %llu pulses (50%% duty). Jitter = worst wake-up lateness.\n\n",
           (unsigned long long)N);
    printf("%-14s %-8s", "sample / deb", "jitter");
    for (size_t r = 0; r < sizeof rates / sizeof *rates; r++) printf(" %7.0fHz", rates[r]);
    printf("\n");
    for (size_t c = 0; c < sizeof cfg / sizeof *cfg; c++) {
        for (size_t j = 0; j < sizeof jitters_us / sizeof *jitters_us; j++) {
            printf("%4lluus / %u    %3lluus   ", (unsigned long long)cfg[c].sample_us, cfg[c].need,
                   (unsigned long long)jitters_us[j]);
            for (size_t r = 0; r < sizeof rates / sizeof *rates; r++) {
                uint64_t got = simulate(N, rates[r], cfg[c].sample_us * 1000, cfg[c].need, jitters_us[j] * 1000);
                if (got == N) printf(" %9s", "exact");
                else printf(" %+9lld", (long long)got - (long long)N);
            }
            printf("\n");
        }
    }

    /* The configurations odo-sampler defaults to must be exact at the M2 rate
     * with jitter well above what we expect to measure. */
    expect(simulate(N, 1250, 100000, 2, 20000) == N, "100us/deb2 exact at 1250 Hz with 20us jitter");
    expect(simulate(N, 1250, 100000, 2, 50000) == N, "100us/deb2 exact at 1250 Hz with 50us jitter");
    expect(simulate(N, 2000, 100000, 2, 20000) == N, "100us/deb2 exact at 2000 Hz with 20us jitter");

    printf("\n%s\n", failures ? "FAILED" : "tick simulation OK");
    return failures ? 1 : 0;
}
