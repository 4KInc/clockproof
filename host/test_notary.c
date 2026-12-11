/* Host tests for the notary core with synthetic tick streams.
 *
 *   test_notary              run the tests (temp dirs, cleaned up)
 *   test_notary mkdemo DIR OUT.bin
 *                            write a chain covering every notary event to DIR
 *                            and export it (public key at DIR/key.pub)
 *
 * The simulated wheel: B ticks once per magnet; A sees the same magnets at a
 * different angle (phase offset), then passes a scaler (p of every q pulses,
 * spread evenly), a blocker switch, and optionally extra pulses. Speed has
 * random jitter each 100 ms step. Times printed here are simulated, not rig
 * measurements.
 */
#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "cp_chain.h"
#include "cp_notary.h"
#include "cp_receipt.h"
#include "cp_record.h"
#include "cp_sidecar.h"
#include "monocypher.h"
#include "monocypher-ed25519.h"

static int failures, checks;
#define CHECK(cond) do { checks++; if (!(cond)) { failures++; \
    fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); } } while (0)

#define STEP_NS 100000000ull
#define UM 50000u /* 50 mm per tick */

typedef struct {
    char dir[64];
    uint8_t sk[64], pk[32];
    cp_chain_t c;
    cp_notary_t n;
    cp_notary_cfg_t cfg;
    uint64_t now;
    double pos, tps, jitter;
    uint32_t p, q, acc;     /* A scaler: pass p of every q */
    int a_on, b_on;
    uint32_t extra_every, extra_n; /* A gets one extra pulse every N raw pulses */
    uint64_t ta, tb;        /* sampler counters */
    uint64_t truth_a_um, truth_b_um; /* what A and B really counted since GENESIS */
    int16_t motion;
    int ok;
    uint32_t pid;
    uint32_t rng;
} sim_t;

static double rnd(sim_t *s) { s->rng = s->rng * 1664525u + 1013904223u; return (s->rng >> 8) / 16777216.0; }

static cp_obs_t obs(sim_t *s)
{
    cp_obs_t o = { s->ok, s->ok ? 0 : 60000000ull, s->ta, s->tb, s->pid, s->motion };
    return o;
}

static void sim_init_reg(sim_t *s, const char *vin, const uint8_t *registry_pub)
{
    memset(s, 0, sizeof *s);
    strcpy(s->dir, "/tmp/cpnot.XXXXXX");
    if (!mkdtemp(s->dir)) { perror("mkdtemp"); exit(2); }
    if (cp_key_load(s->dir, 1, s->sk, s->pk) != CP_OK) exit(2);
    if (cp_chain_open(&s->c, s->dir, s->sk, s->pk, NULL) != CP_OK) exit(2);
    cp_notary_cfg_default(&s->cfg);
    s->cfg.vin = vin;
    s->cfg.um_per_tick = UM;
    s->cfg.registry_pub = registry_pub;
    s->cfg.sidecar_dir = registry_pub ? s->dir : NULL;
    s->now = 1000000000ull;
    s->tps = 80;
    s->jitter = 0.2;
    s->p = s->q = 1;
    s->a_on = s->b_on = 1;
    s->motion = -1;
    s->ok = 1;
    s->pid = 100;
    s->rng = 12345;
    cp_obs_t o = obs(s);
    CHECK(cp_notary_start(&s->n, &s->c, &s->cfg, s->now, 0, &o) == CP_OK);
}

static void sim_init(sim_t *s, const char *vin) { sim_init_reg(s, vin, NULL); }

static void sim_step(sim_t *s)
{
    double rate = s->tps * (1.0 + s->jitter * (2.0 * rnd(s) - 1.0));
    if (rate < 0) rate = 0;
    double prev = s->pos;
    s->pos += rate * (STEP_NS / 1e9);
    uint64_t nb = (uint64_t)floor(s->pos) - (uint64_t)floor(prev);
    uint64_t na = (uint64_t)floor(s->pos + 0.37) - (uint64_t)floor(prev + 0.37);
    if (s->b_on) { s->tb += nb; s->truth_b_um += nb * UM; }
    for (uint64_t i = 0; i < na && s->a_on; i++) {
        s->acc += s->p;
        if (s->acc >= s->q) { s->acc -= s->q; s->ta++; s->truth_a_um += UM; }
        if (s->extra_every && ++s->extra_n >= s->extra_every) { s->extra_n = 0; s->ta++; s->truth_a_um += UM; }
    }
    s->now += STEP_NS;
    cp_obs_t o = obs(s);
    CHECK(cp_notary_step(&s->n, s->now, &o) == CP_OK);
}

static void run(sim_t *s, double secs)
{
    for (long i = 0; i < (long)(secs * 10 + 0.5); i++) sim_step(s);
}

static void sim_done(sim_t *s)
{
    cp_chain_close(&s->c);
    const char *names[] = {"key", "key.pub", "chain.log", "head.A", "head.B", "receipts"};
    char p[128];
    for (size_t i = 0; i < 6; i++) { snprintf(p, sizeof p, "%s/%s", s->dir, names[i]); unlink(p); }
    rmdir(s->dir);
}

/* Restart the notary process: close and reopen the chain. */
static int sim_restart(sim_t *s, int same_boot)
{
    cp_chain_close(&s->c);
    if (cp_chain_open(&s->c, s->dir, s->sk, s->pk, NULL) != CP_OK) return -1;
    cp_obs_t o = obs(s);
    return cp_notary_start(&s->n, &s->c, &s->cfg, s->now, same_boot, &o);
}

/* Reboot: sampler counters and monotonic time start again. */
static void sim_reboot(sim_t *s, int clean)
{
    if (clean) CHECK(cp_notary_shutdown(&s->n, s->now) == CP_OK);
    s->ta = s->tb = 0;
    s->now = 3000000000ull;
    CHECK(sim_restart(s, 0) == CP_OK);
}

static int count(sim_t *s, uint16_t type, uint64_t from)
{
    cp_record_t r;
    int k = 0;
    for (uint64_t i = from; i < s->c.n; i++)
        if (cp_chain_read(&s->c, i, &r) == CP_OK && r.type == type) k++;
    return k;
}

static int64_t find(sim_t *s, uint16_t type, uint64_t from, cp_record_t *out)
{
    cp_record_t r;
    for (uint64_t i = from; i < s->c.n; i++)
        if (cp_chain_read(&s->c, i, &r) == CP_OK && r.type == type) { if (out) *out = r; return (int64_t)i; }
    return -1;
}

static int events(sim_t *s, uint64_t from)
{
    cp_record_t r;
    int k = 0;
    for (uint64_t i = from; i < s->c.n; i++)
        if (cp_chain_read(&s->c, i, &r) == CP_OK && r.type != CP_CHECKPOINT) k++;
    return k;
}

/* The odometer equals what A counted (to the mm), and every record's dist is monotonic. */
static void check_chain(sim_t *s)
{
    cp_record_t r, prev;
    int mono = 1;
    for (uint64_t i = 0; i < s->c.n; i++) {
        CHECK(cp_chain_read(&s->c, i, &r) == CP_OK);
        if (i && (r.dist_mm < prev.dist_mm || r.dist_b_mm < prev.dist_b_mm)) mono = 0;
        prev = r;
    }
    CHECK(mono);
}

/* ---- tests ---- */

static void test_genesis_and_cadence(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    cp_record_t g;
    CHECK(cp_chain_read(&s.c, 0, &g) == CP_OK && g.type == CP_GENESIS && g.aux2 == UM);
    uint8_t id[16];
    cp_device_id("TEST-VIN-1", id);
    CHECK(memcmp(g.device_id, id, 16) == 0 && memcmp(g.prev_hash, s.pk, 32) == 0);
    s.jitter = 0;
    run(&s, 60);  /* 80 t/s x 50 mm = 4 m/s: 240 m, so the 10 s rule sets the pace */
    CHECK(events(&s, 1) == 0);
    CHECK(count(&s, CP_CHECKPOINT, 0) >= 5 && count(&s, CP_CHECKPOINT, 0) <= 7);
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);
    s.tps = 0;
    uint64_t before = s.c.n;
    run(&s, 299);
    CHECK(s.c.n == before); /* parked: no checkpoints until idle_ns */
    run(&s, 2);
    CHECK(s.c.n == before + 1);
    s.tps = 2000; /* 100 m/s: the distance rule sets the pace */
    before = s.c.n;
    run(&s, 10);
    CHECK(s.c.n - before >= 9 && s.c.n - before <= 11);
    check_chain(&s);
    sim_done(&s);
}

static void test_healthy_no_false_alarm(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    /* 10 simulated minutes, speed changing every 20 s between 0 and 250 t/s, jitter 30 %. */
    s.jitter = 0.3;
    double speeds[] = {20, 80, 250, 0, 120, 40, 200, 5, 160, 60};
    for (int k = 0; k < 30; k++) { s.tps = speeds[k % 10]; run(&s, 20); }
    printf("healthy 10 min: %d events after GENESIS, %lu records\n", events(&s, 1), (unsigned long)s.c.n);
    CHECK(events(&s, 1) == 0);
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);
    check_chain(&s);
    sim_done(&s);
}

static void test_short_dropouts_do_not_alarm(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    double drops[] = {0.1, 0.2, 0.5, 1.0, 1.5};
    for (int k = 0; k < 40; k++) {
        run(&s, 6);
        s.a_on = 0;
        run(&s, drops[k % 5]);
        s.a_on = 1;
    }
    printf("dropouts of 0.1-1.5 s every 6 s, 40 of them: %d events\n", events(&s, 1));
    CHECK(events(&s, 1) == 0);
    sim_done(&s);
}

static void test_blocker(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 30);
    uint64_t t_off = s.now, from = s.c.n;
    uint64_t b0 = s.truth_b_um, a0 = s.truth_a_um;
    s.a_on = 0;
    run(&s, 20);
    s.a_on = 1;
    uint64_t truth_un = (s.truth_b_um - b0) - (s.truth_a_um - a0);
    run(&s, 10);
    cp_record_t r, c;
    CHECK(find(&s, CP_BLOCKER_SUSPECT, from, &r) >= 0 && r.aux == 1);
    double det = (r.mono_ns - t_off) / 1e9;
    printf("blocker: BLOCKER_SUSPECT %.1f s after A stopped (simulated)\n", det);
    CHECK(det >= 2.0 && det <= 2.5);
    CHECK(r.flags & CP_FLAG_BLOCKER_ACTIVE);
    CHECK(find(&s, CP_BLOCKER_CLEAR, from, &c) >= 0);
    printf("blocker: %lu mm not counted (truth %lu mm)\n", (unsigned long)c.aux2, (unsigned long)(truth_un / 1000));
    CHECK(llabs((long long)c.aux2 - (long long)(truth_un / 1000)) <= 2 * UM / 1000);
    CHECK(count(&s, CP_SCALED_FEED, from) == 0); /* a stop is a blocker, not scaling */
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);
    sim_done(&s);
}

static void test_blocker_while_parked_then_driving(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 10);
    s.tps = 0;
    s.a_on = 0;          /* blocker fitted while parked */
    run(&s, 60);
    uint64_t from = s.c.n;
    CHECK(count(&s, CP_BLOCKER_SUSPECT, 0) == 0);
    uint64_t t0 = s.now;
    s.tps = 80;
    run(&s, 5);
    cp_record_t r;
    CHECK(find(&s, CP_BLOCKER_SUSPECT, from, &r) >= 0);
    printf("blocker fitted while parked: suspect %.1f s after driving off (simulated)\n", (r.mono_ns - t0) / 1e9);
    CHECK(r.mono_ns - t0 >= 2000000000ull && r.mono_ns - t0 <= 2500000000ull);
    sim_done(&s);
}

static void scaled(uint32_t p, uint32_t q)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 30);
    uint64_t t_on = s.now, from = s.c.n;
    uint64_t a0 = s.truth_a_um, b0 = s.truth_b_um;
    s.p = p;
    s.q = q;
    run(&s, 60);
    uint64_t truth_un = (s.truth_b_um - b0) - (s.truth_a_um - a0);
    s.p = s.q = 1;
    run(&s, 30);
    cp_record_t r, c;
    int64_t i = find(&s, CP_SCALED_FEED, from, &r);
    CHECK(i >= 0);
    CHECK(find(&s, CP_SCALED_FEED_CLEAR, from, &c) >= 0);
    CHECK(count(&s, CP_BLOCKER_SUSPECT, from) == 0);
    if (i >= 0) {
        printf("scaled %u/%u: detected %.1f s after onset, window ratio %.3f; episode %lu mm not counted (truth %lu)\n",
               p, q, (r.mono_ns - t_on) / 1e9, r.aux / 1e6, (unsigned long)c.aux2,
               (unsigned long)(truth_un / 1000));
        CHECK(r.flags & CP_FLAG_SCALED_ACTIVE);
        /* The first low window can start before the onset, so the ratio over the
         * reported window lies between p/q and the 0.95 threshold. */
        CHECK(r.aux / 1e6 < 0.95 && r.aux / 1e6 >= (double)p / q - 0.02);
        CHECK(llabs((long long)c.aux2 - (long long)(truth_un / 1000)) <= 3 * UM / 1000);
        CHECK(r.mono_ns - t_on <= 5000000000ull); /* two windows of 100 B ticks at ~80 t/s */
    }
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);
    sim_done(&s);
}

/* The onset of scaling rarely lands on a window boundary on the rig: it falls
 * mid-window, and that straddle window blends healthy and scaled ticks. When the
 * blend stays at/above the 0.95 threshold (k near the band edge, e.g. 9/10) the
 * straddle window is not classed low, so its scaled ticks were excluded from the
 * not-counted baseline -- under-reporting the stolen distance by up to ~one window.
 * Regression for the M9 rig finding: not-counted must stay within one tick of truth
 * no matter where in the window the scaling begins. Deterministic (jitter off) so
 * the onset offset is set only by the warm-up length. */
static void scaled_onset_offsets(uint32_t p, uint32_t q)
{
    long worst = 0;
    int worst_warm = 0;
    for (int warm = 300; warm < 313; warm++) {   /* onset offsets 0,8,...,96 within a 100-tick window */
        sim_t s;
        sim_init(&s, "TEST-VIN-1");
        s.jitter = 0;
        for (int i = 0; i < warm; i++) sim_step(&s);
        uint64_t from = s.c.n;
        uint64_t a0 = s.truth_a_um, b0 = s.truth_b_um;
        s.p = p; s.q = q;
        run(&s, 60);
        uint64_t truth_un = (s.truth_b_um - b0) - (s.truth_a_um - a0);
        s.p = s.q = 1;
        run(&s, 30);
        cp_record_t r, c;
        CHECK(find(&s, CP_SCALED_FEED, from, &r) >= 0);
        CHECK(find(&s, CP_SCALED_FEED_CLEAR, from, &c) >= 0);
        long err = llabs((long long)c.aux2 - (long long)(truth_un / 1000));
        if (err > worst) { worst = err; worst_warm = warm; }
        sim_done(&s);
    }
    printf("scaled %u/%u onset offsets: worst not-counted error %ld mm (warm=%d), tick=%u mm\n",
           p, q, worst, worst_warm, UM / 1000);
    CHECK(worst <= (long)(UM / 1000));   /* within one tick */
}

static void test_scaled(void)
{
    scaled(9, 10);
    scaled(8, 10);
    scaled(6, 10);
    scaled_onset_offsets(9, 10);
    scaled_onset_offsets(8, 10);
    scaled_onset_offsets(6, 10);
}

static void test_a_ahead(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 20);
    uint64_t from = s.c.n;
    s.extra_every = 5; /* A 1.2x */
    run(&s, 20);
    cp_record_t r;
    CHECK(find(&s, CP_SENSOR_MISMATCH, from, &r) >= 0);
    CHECK(fabs(r.aux / 1e6 - 1.2) < 0.03);
    CHECK(count(&s, CP_SENSOR_MISMATCH, from) == 1); /* once per episode */
    CHECK(count(&s, CP_SCALED_FEED, from) == 0);
    sim_done(&s);
}

static void test_imu_rule(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    s.motion = 0;
    run(&s, 10);
    uint64_t from = s.c.n;
    s.a_on = s.b_on = 0;
    s.motion = (int16_t)(0.95 * 32767);
    run(&s, 4);
    CHECK(count(&s, CP_BLOCKER_SUSPECT, from) == 0); /* under 5 s */
    s.motion = 0;
    run(&s, 1);
    s.motion = (int16_t)(0.95 * 32767);
    run(&s, 6);
    cp_record_t r;
    CHECK(find(&s, CP_BLOCKER_SUSPECT, from, &r) >= 0 && r.aux == 2 && r.aux2 == 0);
    s.a_on = s.b_on = 1;
    run(&s, 2);
    CHECK(find(&s, CP_BLOCKER_CLEAR, from, &r) >= 0 && r.aux == 2);
    /* No IMU: the rule stays silent and records carry NO_IMU. */
    s.motion = -1;
    s.a_on = s.b_on = 0;
    from = s.c.n;
    run(&s, 20);
    CHECK(count(&s, CP_BLOCKER_SUSPECT, from) == 0);
    CHECK(s.c.last.flags & CP_FLAG_NO_IMU);
    sim_done(&s);
}

static void test_sampler_gap(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 10);
    uint64_t from = s.c.n;
    s.ok = 0;
    run(&s, 3);
    s.ok = 1;
    run(&s, 3);
    cp_record_t g;
    CHECK(find(&s, CP_GAP, from, &g) >= 0 && g.aux == 1);
    CHECK(count(&s, CP_GAP, from) == 1 && count(&s, CP_RESUME, from) == 1);
    /* The sampler kept counting while the notary could not read it: nothing lost. */
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);
    CHECK(count(&s, CP_BLOCKER_SUSPECT, from) == 0);
    sim_done(&s);
}

static void test_counter_reset(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 20);
    uint64_t from = s.c.n, km = cp_notary_km_mm(&s.n);
    s.ta = s.tb = 0;  /* sampler restarted with a fresh shared-memory object */
    s.pid = 222;
    run(&s, 20);
    cp_record_t r;
    CHECK(find(&s, CP_COUNTER_RESET, from, &r) >= 0 && r.aux == 3 && r.aux2 == 222);
    CHECK(count(&s, CP_COUNTER_RESET, from) == 1);
    CHECK(cp_notary_km_mm(&s.n) > km);
    /* Never accepts lower counts as distance, never credits the old count twice:
     * the odometer is the old reading plus what the new counters show (one 100 ms
     * step of ticks is not credited: the one in which the reset happened). */
    uint64_t want = km + s.ta * UM / 1000;
    CHECK(cp_notary_km_mm(&s.n) <= want && want - cp_notary_km_mm(&s.n) <= 20 * UM / 1000);
    CHECK(count(&s, CP_BLOCKER_SUSPECT, from) == 0 && count(&s, CP_SCALED_FEED, from) == 0);
    check_chain(&s);
    sim_done(&s);
}

static void test_resume_by_device_id(void)
{
    sim_t s;
    uint8_t id[CP_DEVICE_ID_SIZE];
    cp_device_id("TEST-VIN-1", id);

    /* Build a real chain with a VIN, drive, shut down cleanly. */
    sim_init(&s, "TEST-VIN-1");
    run(&s, 20);
    uint64_t km = cp_notary_km_mm(&s.n);
    CHECK(cp_notary_shutdown(&s.n, s.now) == CP_OK);
    s.ta = s.tb = 0;
    s.now = 3000000000ull;
    uint64_t from = s.c.n;

    /* Resume by device ID, no VIN: matches -> OK, a CONFIG(aux=2) honesty record,
       no COUNTER_RESET, odometer preserved and then advances normally. */
    s.cfg.vin = NULL;
    s.cfg.device_id = id;
    CHECK(sim_restart(&s, 0) == CP_OK);
    cp_record_t r;
    CHECK(find(&s, CP_CONFIG, from, &r) >= 0 && r.aux == 2);   /* CONFIG_RESUMED_BY_ID */
    CHECK(count(&s, CP_COUNTER_RESET, from) == 0);
    CHECK(cp_notary_km_mm(&s.n) == km);
    run(&s, 5);
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);

    /* A second consecutive resume-by-ID must not forge a calibration change:
       restore() replays the earlier CONFIG(aux=2) and must leave um_per_tick intact. */
    CHECK(cp_notary_shutdown(&s.n, s.now) == CP_OK);
    s.ta = s.tb = 0; s.now += 1000000000ull;
    uint64_t from2 = s.c.n;
    CHECK(sim_restart(&s, 0) == CP_OK);
    CHECK(s.n.chain_um_per_tick == UM);
    {
        int calib = 0, marks = 0;
        cp_record_t rr;
        for (uint64_t i = from2; i < s.c.n; i++)
            if (cp_chain_read(&s.c, i, &rr) == CP_OK && rr.type == CP_CONFIG) {
                if (rr.aux == 0) calib++;   /* CONFIG_CALIBRATION: must not appear */
                if (rr.aux == 2) marks++;   /* CONFIG_RESUMED_BY_ID: exactly one */
            }
        CHECK(calib == 0);
        CHECK(marks == 1);
    }
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);

    /* A mismatched device ID is refused, exactly like a wrong VIN. */
    uint8_t bad[CP_DEVICE_ID_SIZE];
    memcpy(bad, id, sizeof bad); bad[0] ^= 0xff;
    s.cfg.device_id = bad;
    CHECK(sim_restart(&s, 0) == CP_ERR_ARG);

    /* -V and --device-id together is refused (mutually exclusive). */
    s.cfg.device_id = id; s.cfg.vin = "TEST-VIN-1";
    CHECK(sim_restart(&s, 0) == CP_ERR_ARG);
    sim_done(&s);

    /* --device-id never creates a GENESIS: an empty chain is refused. */
    sim_t e;
    memset(&e, 0, sizeof e);
    strcpy(e.dir, "/tmp/cpnot.XXXXXX");
    if (!mkdtemp(e.dir)) { perror("mkdtemp"); exit(2); }
    if (cp_key_load(e.dir, 1, e.sk, e.pk) != CP_OK) exit(2);
    if (cp_chain_open(&e.c, e.dir, e.sk, e.pk, NULL) != CP_OK) exit(2);
    cp_notary_cfg_default(&e.cfg);
    e.cfg.vin = NULL;
    e.cfg.um_per_tick = UM;
    e.cfg.device_id = id;
    e.now = 1000000000ull; e.ok = 1; e.pid = 100;
    cp_obs_t o = obs(&e);
    CHECK(e.c.n == 0);
    CHECK(cp_notary_start(&e.n, &e.c, &e.cfg, e.now, 0, &o) == CP_ERR_ARG);
    CHECK(e.c.n == 0);
    sim_done(&e);
}

static void test_restart_same_boot(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 20);
    /* Notary killed; the sampler keeps counting for 3 s. */
    uint64_t from = s.c.n;
    for (int i = 0; i < 30; i++) { s.tb += 8; s.ta += 8; s.truth_a_um += 8 * UM; s.truth_b_um += 8 * UM; s.now += STEP_NS; }
    CHECK(sim_restart(&s, 1) == CP_OK);
    cp_record_t g, r;
    CHECK(find(&s, CP_GAP, from, &g) >= 0 && g.aux == 2 && g.aux2 >= 3000000000ull);
    CHECK(find(&s, CP_RESUME, from, &r) >= 0 && r.aux == 2);
    CHECK(count(&s, CP_POWERLOSS, from) == 0 && count(&s, CP_BOOT, from) == 0);
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);
    /* Restart where the sampler also lost its counters. */
    run(&s, 5);
    from = s.c.n;
    s.ta = s.tb = 3;
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(find(&s, CP_COUNTER_RESET, from, &r) >= 0);
    CHECK(find(&s, CP_RESUME, from, NULL) < find(&s, CP_COUNTER_RESET, from, NULL));
    /* "same boot" with a clock that went backwards is treated as a new boot. */
    from = s.c.n;
    s.now -= 1000000000ull;
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(count(&s, CP_POWERLOSS, from) == 1);
    check_chain(&s);
    sim_done(&s);
}

static void test_reboots(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 20);
    uint64_t from = s.c.n;
    sim_reboot(&s, 1);
    cp_record_t r;
    CHECK(find(&s, CP_BOOT, from, &r) >= 0 && r.boot_id == 2 && r.aux2 == from);
    run(&s, 20);
    from = s.c.n;
    uint64_t last = from - 1;
    sim_reboot(&s, 0);
    CHECK(find(&s, CP_POWERLOSS, from, &r) >= 0 && r.boot_id == 3 && r.aux2 == last);
    run(&s, 20);
    CHECK(cp_notary_km_mm(&s.n) == s.truth_a_um / 1000);
    check_chain(&s);
    sim_done(&s);
}

static void test_episode_survives_restart(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 20);
    uint64_t a0 = s.truth_a_um, b0 = s.truth_b_um;
    s.a_on = 0;
    run(&s, 10);
    CHECK(s.n.blk_ab);
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(s.n.blk_ab);
    run(&s, 10);
    s.a_on = 1;
    uint64_t truth = (s.truth_b_um - b0) - (s.truth_a_um - a0);
    run(&s, 5);
    cp_record_t c;
    CHECK(find(&s, CP_BLOCKER_CLEAR, 0, &c) >= 0);
    CHECK(count(&s, CP_BLOCKER_SUSPECT, 0) == 1);
    CHECK(llabs((long long)c.aux2 - (long long)(truth / 1000)) <= 2 * UM / 1000);

    /* Scaled-feed episode open across a restart. */
    run(&s, 20);
    a0 = s.truth_a_um;
    b0 = s.truth_b_um;
    s.p = 6; s.q = 10;
    run(&s, 20);
    CHECK(s.n.scaled);
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(s.n.scaled);
    run(&s, 20);
    s.p = s.q = 1;
    truth = (s.truth_b_um - b0) - (s.truth_a_um - a0);
    run(&s, 20);
    CHECK(find(&s, CP_SCALED_FEED_CLEAR, 0, &c) >= 0);
    CHECK(count(&s, CP_SCALED_FEED, 0) == 1);
    CHECK(llabs((long long)c.aux2 - (long long)(truth / 1000)) <= 4 * UM / 1000);
    sim_done(&s);
}

static void test_config_and_identity(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 5);
    s.cfg.um_per_tick = 51000;
    uint64_t from = s.c.n;
    CHECK(sim_restart(&s, 1) == CP_OK);
    cp_record_t r;
    CHECK(find(&s, CP_CONFIG, from, &r) >= 0 && r.aux2 == 51000);
    from = s.c.n;
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(count(&s, CP_CONFIG, from) == 0); /* restored from the chain, not repeated */
    s.cfg.vin = "SOMEONE-ELSES-CAR";
    from = s.c.n;
    CHECK(sim_restart(&s, 1) == CP_ERR_ARG);
    CHECK(s.c.n == from); /* nothing written */
    sim_done(&s);
}

static void test_anchor_and_tamper(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 30);
    uint64_t head = s.c.n - 1;
    CHECK(cp_notary_anchored(&s.n, s.now, head, 1700000000u, NULL, 0) == CP_OK);
    CHECK(s.c.last.type == CP_ANCHORED && s.c.last.aux2 == head && s.c.last.aux == 1700000000u);
    CHECK(cp_notary_anchored(&s.n, s.now, head, 1700000001u, NULL, 0) == CP_ERR_ARG);     /* no advance */
    CHECK(cp_notary_anchored(&s.n, s.now, s.c.n, 1700000001u, NULL, 0) == CP_ERR_ARG);    /* not earlier */
    CHECK(cp_notary_anchored(&s.n, s.now, s.c.n - 1, 1700000002u, NULL, 0) == CP_OK);     /* the ANCHORED itself */
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(cp_notary_anchored(&s.n, s.now, head + 1, 1700000003u, NULL, 0) == CP_ERR_ARG); /* remembered */

    uint64_t from = s.c.n;
    for (int i = 0; i < 12; i++) CHECK(cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1) == CP_OK);
    CHECK(count(&s, CP_TAMPER_ATTEMPT, from) == 5);
    CHECK(s.n.tamper_suppressed == 7);
    CHECK(s.n.tamper_signed == 5);
    cp_record_t r;
    CHECK(find(&s, CP_TAMPER_ATTEMPT, from, &r) >= 0);
    CHECK(r.aux == 4242 && (r.aux2 & 0xffffffffu) == 1001 && ((r.aux2 >> 32) & 0xffff) == 2 && (r.aux2 >> 48) == 1);
    s.now += 1100000000ull;
    CHECK(cp_notary_tamper(&s.n, s.now, 4242, 1001, 3, 13) == CP_OK);
    CHECK(count(&s, CP_TAMPER_ATTEMPT, from) == 6);
    CHECK(s.n.tamper_signed == 6);
    sim_done(&s);
}

static void test_tamper_summary(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 2);
    uint64_t from = s.c.n;

    /* 12 attempts in one 1-s window: 5 signed, 7 suppressed */
    for (int i = 0; i < 12; i++) CHECK(cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1) == CP_OK);
    CHECK(count(&s, CP_TAMPER_SUMMARY, from) == 0);      /* not flushed yet */
    CHECK(s.n.tamper_suppressed == 7);                   /* lifetime counter unchanged */

    /* advance exactly to the cadence and step: one summary, count 7, pending reset */
    s.now += s.cfg.tamper_summary_ns;                    /* == threshold -> flush on >= */
    cp_obs_t o = obs(&s);
    CHECK(cp_notary_step(&s.n, s.now, &o) == CP_OK);
    cp_record_t r;
    CHECK(count(&s, CP_TAMPER_SUMMARY, from) == 1);
    CHECK(find(&s, CP_TAMPER_SUMMARY, from, &r) >= 0);
    CHECK(r.aux == 7);                                   /* suppressed count */
    CHECK(r.aux2 == 0);                                  /* all at the same s.now -> zero span */

    /* a quiet window emits no further summary */
    uint64_t after = s.c.n;
    run(&s, 2);
    CHECK(count(&s, CP_TAMPER_SUMMARY, after) == 0);

    /* suppression then shutdown before the cadence elapses -> summary precedes SHUTDOWN */
    uint64_t from2 = s.c.n;
    for (int i = 0; i < 8; i++) CHECK(cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1) == CP_OK);
    CHECK(cp_notary_shutdown(&s.n, s.now) == CP_OK);
    int64_t isum = find(&s, CP_TAMPER_SUMMARY, from2, &r);
    CHECK(isum >= 0 && r.aux >= 1);
    int64_t ishut = find(&s, CP_SHUTDOWN, from2, NULL);
    CHECK(isum >= 0 && ishut >= 0 && isum < ishut);

    /* replay a chain containing TAMPER_SUMMARY: start succeeds, no spurious state */
    CHECK(sim_restart(&s, 1) == CP_OK);
    sim_done(&s);
}

/* ---- registry receipts ---- */

static uint8_t reg_sk[64], reg_pk[32];

static void reg_key_load(void)
{
    uint8_t seed[32];
    FILE *f = fopen("tools/fixtures/test-registry.seed", "rb");
    if (!f || fread(seed, 1, 32, f) != 32) { fprintf(stderr, "cannot read tools/fixtures/test-registry.seed (run from the repo root)\n"); exit(2); }
    fclose(f);
    crypto_ed25519_key_pair(reg_sk, reg_pk, seed);
}

/* A registry receipt over the notary's own record `seq`, signed with `sk`. */
static void make_entry(sim_t *s, uint64_t seq, uint32_t recv_time, const uint8_t sk[64], const uint8_t pk[32],
                       uint8_t entry[CP_RECEIPT_ENTRY_SIZE])
{
    cp_record_t rec;
    cp_receipt_t r;
    uint8_t R[CP_RECEIPT_SIZE], m[22 + CP_RECEIPT_SIZE];
    CHECK(cp_chain_read(&s->c, seq, &rec) == CP_OK);
    memset(&r, 0, sizeof r);
    r.status = 1;
    r.anchored_seq = seq;
    r.recv_time = recv_time;
    r.km_a_mm = rec.dist_mm;
    r.km_b_mm = rec.dist_b_mm;
    memcpy(r.device_id, s->c.device_id, 16);
    cp_record_hash(&rec, r.head_hash);
    cp_regkey_id(pk, r.key_id);
    cp_receipt_pack(&r, R);
    memcpy(m, "clockproof-receipt-v1", 22);
    memcpy(m + 22, R, sizeof R);
    memcpy(entry, R, sizeof R);
    crypto_ed25519_sign(entry + CP_RECEIPT_SIZE, sk, m, sizeof m);
    memcpy(entry + CP_RECEIPT_SIZE + 64, pk, 32);
}

/* Re-sign a (tampered) receipt body so only the field under test is wrong. */
static void resign(uint8_t entry[CP_RECEIPT_ENTRY_SIZE])
{
    uint8_t m[22 + CP_RECEIPT_SIZE];
    memcpy(m, "clockproof-receipt-v1", 22);
    memcpy(m + 22, entry, CP_RECEIPT_SIZE);
    crypto_ed25519_sign(entry + CP_RECEIPT_SIZE, reg_sk, m, sizeof m);
}

static void commit_bytes(const cp_record_t *r, uint8_t out[16])
{
    for (int i = 0; i < 8; i++) { out[i] = (uint8_t)(r->ticks_a >> (8 * i)); out[8 + i] = (uint8_t)(r->ticks_b >> (8 * i)); }
}

static void test_anchor_valid_receipt(void)
{
    sim_t s;
    reg_key_load();
    sim_init_reg(&s, "TEST-VIN-1", reg_pk);
    run(&s, 30);
    uint64_t seq = s.c.n - 1;
    uint8_t e[200], got[200], c[16], cb[16];
    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, e);
    CHECK(cp_notary_anchored(&s.n, s.now, seq, 1700000000u, e, 200) == CP_OK);
    CHECK(s.c.last.type == CP_ANCHORED && (s.c.last.flags & CP_FLAG_RECEIPT));
    CHECK(s.c.last.aux2 == seq && s.c.last.aux == 1700000000u);
    cp_receipt_commit(e, c);
    commit_bytes(&s.c.last, cb);
    CHECK(memcmp(c, cb, 16) == 0);
    CHECK(cp_sidecar_read(s.dir, 0, got) == 0 && memcmp(got, e, 200) == 0);
    CHECK(cp_sidecar_read(s.dir, 1, got) != 0);
    /* a restart restores the anchor state from the chain: a lower seq no longer advances */
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(cp_notary_anchored(&s.n, s.now, seq, 1700000000u, e, 200) == CP_OK); /* retry: no-op */
    sim_done(&s);
}

static void expect_reject(sim_t *s, uint64_t seq, uint32_t rt, const uint8_t *e, size_t len, int reason)
{
    uint64_t from = s->c.n;
    cp_record_t r;
    uint8_t got[200];
    s->now += 1100000000ull;                             /* a fresh rate-limit window each time */
    CHECK(cp_notary_anchored(&s->n, s->now, seq, rt, e, len) == CP_ERR_ARG);
    CHECK(count(s, CP_ANCHORED, from) == 0);
    CHECK(count(s, CP_RECEIPT_REJECTED, from) == 1);
    CHECK(find(s, CP_RECEIPT_REJECTED, from, &r) >= 0 && (int)r.aux == reason && r.aux2 == seq);
    CHECK(cp_sidecar_read(s->dir, 0, got) != 0); /* nothing stored */
}

static void test_anchor_reject_reasons(void)
{
    sim_t s;
    uint8_t w[200], sk2[64], pk2[32], seed2[32];
    reg_key_load();
    memset(seed2, 7, sizeof seed2);
    crypto_ed25519_key_pair(sk2, pk2, seed2);
    sim_init_reg(&s, "TEST-VIN-1", reg_pk);
    run(&s, 30);
    uint64_t seq = s.c.n - 1;

    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, w);
    w[CP_RECEIPT_SIZE] ^= 1;                                     /* 1: bad signature */
    expect_reject(&s, seq, 1700000000u, w, 200, 1);

    make_entry(&s, seq, 1700000000u, sk2, pk2, w);               /* 1: signed by another key (key_id too) */
    expect_reject(&s, seq, 1700000000u, w, 200, 1);

    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, w);
    w[88] ^= 1;                                                  /* 2: wrong key_id, re-signed */
    resign(w);
    expect_reject(&s, seq, 1700000000u, w, 200, 2);

    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, w);
    cp_receipt_t r;                                              /* 3: wrong device_id, re-signed */
    CHECK(cp_receipt_unpack(w, &r) == 0);
    r.device_id[0] ^= 1;
    cp_receipt_pack(&r, w);
    resign(w);
    expect_reject(&s, seq, 1700000000u, w, 200, 3);

    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, w);         /* 4: head_hash differs */
    CHECK(cp_receipt_unpack(w, &r) == 0);
    r.head_hash[0] ^= 1;
    cp_receipt_pack(&r, w);
    resign(w);
    expect_reject(&s, seq, 1700000000u, w, 200, 4);

    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, w);         /* 4: devctl scalars disagree with the receipt */
    expect_reject(&s, seq - 1, 1700000000u, w, 200, 4);
    expect_reject(&s, seq, 1700000001u, w, 200, 4);

    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, w);         /* 4: km differs */
    CHECK(cp_receipt_unpack(w, &r) == 0);
    r.km_a_mm += 1;
    cp_receipt_pack(&r, w);
    resign(w);
    expect_reject(&s, seq, 1700000000u, w, 200, 4);

    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, w);         /* 5: bad size */
    expect_reject(&s, seq, 1700000000u, w, 199, 5);
    expect_reject(&s, seq, 1700000000u, w, 201, 5);

    expect_reject(&s, seq, 1700000000u, NULL, 0, 6);             /* 6: receipt required, key pinned */
    sim_done(&s);
}

static void test_anchor_null_entry_without_pinned_key_is_legacy(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 10);
    uint64_t from = s.c.n, seq = s.c.n - 1;
    CHECK(cp_notary_anchored(&s.n, s.now, seq, 1700000000u, NULL, 0) == CP_OK);
    CHECK(s.c.last.type == CP_ANCHORED && !(s.c.last.flags & CP_FLAG_RECEIPT));
    CHECK(s.c.last.aux2 == seq && s.c.last.aux == 1700000000u);
    CHECK(s.c.last.ticks_a == s.n.raw_a && s.c.last.ticks_b == s.n.raw_b);
    CHECK(count(&s, CP_RECEIPT_REJECTED, from) == 0);
    sim_done(&s);
}

static void test_anchor_idempotent_retry(void)
{
    sim_t s;
    uint8_t e[200], e2[200], got[200];
    reg_key_load();
    sim_init_reg(&s, "TEST-VIN-1", reg_pk);
    run(&s, 30);
    uint64_t seq = s.c.n - 1, from = s.c.n;
    make_entry(&s, seq, 1700000000u, reg_sk, reg_pk, e);
    CHECK(cp_notary_anchored(&s.n, s.now, seq, 1700000000u, e, 200) == CP_OK);
    uint64_t after = s.c.n;
    CHECK(cp_notary_anchored(&s.n, s.now, seq, 1700000000u, e, 200) == CP_OK);
    CHECK(s.c.n == after);
    CHECK(count(&s, CP_ANCHORED, from) == 1);
    CHECK(count(&s, CP_RECEIPT_REJECTED, from) == 0);
    CHECK(cp_sidecar_read(s.dir, 0, got) == 0 && cp_sidecar_read(s.dir, 1, got) != 0);
    /* a different receipt for the same seq (other recv_time) is not a retry */
    make_entry(&s, seq, 1700000009u, reg_sk, reg_pk, e2);
    uint64_t n0 = s.c.n;
    CHECK(cp_notary_anchored(&s.n, s.now, seq, 1700000009u, e2, 200) == CP_ERR_ARG);
    CHECK(s.c.last.type == CP_RECEIPT_REJECTED && s.c.last.aux == 4 && s.c.n == n0 + 1);
    /* ... and so is an older seq */
    make_entry(&s, seq - 1, 1700000000u, reg_sk, reg_pk, e2);
    CHECK(cp_notary_anchored(&s.n, s.now, seq - 1, 1700000000u, e2, 200) == CP_ERR_ARG);
    CHECK(s.c.last.type == CP_RECEIPT_REJECTED && s.c.last.aux == 4);
    sim_done(&s);
}

static void test_rejection_rate_limit_is_separate_from_tamper(void)
{
    sim_t s;
    reg_key_load();
    sim_init_reg(&s, "TEST-VIN-1", reg_pk);
    run(&s, 2);
    uint64_t from = s.c.n;
    cp_record_t r;
    /* 12 bad receipts and 12 tamper attempts in the same 1-s window */
    for (int i = 0; i < 12; i++) CHECK(cp_notary_anchored(&s.n, s.now, 1, 1, NULL, 0) == CP_ERR_ARG);
    for (int i = 0; i < 12; i++) CHECK(cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1) == CP_OK);
    CHECK(count(&s, CP_RECEIPT_REJECTED, from) == 5);
    CHECK(count(&s, CP_TAMPER_ATTEMPT, from) == 5);      /* the rejection flood did not use up tamper's budget */
    CHECK(s.n.rej_suppressed == 7 && s.n.tamper_suppressed == 7);
    /* a tamper flood alone leaves rejections unsuppressed in a new window */
    s.now += 1100000000ull;
    for (int i = 0; i < 3; i++) CHECK(cp_notary_anchored(&s.n, s.now, 1, 1, NULL, 0) == CP_ERR_ARG);
    CHECK(count(&s, CP_RECEIPT_REJECTED, from) == 8);
    for (int i = 0; i < 9; i++) CHECK(cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1) == CP_OK);
    CHECK(s.n.rej_suppressed == 7 && s.n.tamper_suppressed == 7 + 4);
    /* summaries are separate records with separate counts */
    s.now += s.cfg.tamper_summary_ns;
    cp_obs_t o = obs(&s);
    CHECK(cp_notary_step(&s.n, s.now, &o) == CP_OK);
    CHECK(count(&s, CP_TAMPER_SUMMARY, from) == 1);
    CHECK(find(&s, CP_TAMPER_SUMMARY, from, &r) >= 0 && r.aux == 11);
    int sums = 0;
    for (uint64_t i = from; i < s.c.n; i++)
        if (cp_chain_read(&s.c, i, &r) == CP_OK && r.type == CP_RECEIPT_REJECTED && r.aux == 0) {
            sums++;
            CHECK(r.aux2 == 7);                           /* suppressed rejections only */
        }
    CHECK(sums == 1);
    sim_done(&s);
}

static void test_resume_from_flagged_anchor_same_boot(void)
{
    sim_t s;
    uint8_t e[200];
    reg_key_load();
    sim_init_reg(&s, "TEST-VIN-1", reg_pk);
    run(&s, 30);
    make_entry(&s, s.c.n - 1, 1700000000u, reg_sk, reg_pk, e);
    CHECK(cp_notary_anchored(&s.n, s.now, s.c.n - 1, 1700000000u, e, 200) == CP_OK);
    uint64_t from = s.c.n;
    CHECK(sim_restart(&s, 1) == CP_OK);                  /* last record is the flagged ANCHORED */
    run(&s, 20);
    CHECK(count(&s, CP_COUNTER_RESET, from) == 0);
    CHECK(count(&s, CP_RESUME, from) == 1);
    CHECK(llabs((long long)(cp_notary_km_mm(&s.n) * 1000 - s.truth_a_um)) <= 2 * UM);
    /* the sampler was unchanged: the resumed counters sit at the sampler's own */
    CHECK(s.n.raw_a == s.ta && s.n.raw_b == s.tb);
    sim_done(&s);
}

static void test_recover_from_flagged_anchor_new_boot(void)
{
    sim_t s;
    uint8_t e[200];
    reg_key_load();
    sim_init_reg(&s, "TEST-VIN-1", reg_pk);
    run(&s, 30);
    make_entry(&s, s.c.n - 1, 1700000000u, reg_sk, reg_pk, e);
    CHECK(cp_notary_anchored(&s.n, s.now, s.c.n - 1, 1700000000u, e, 200) == CP_OK);
    uint64_t from = s.c.n, odo = cp_notary_km_mm(&s.n);
    sim_reboot(&s, 0);                                   /* power loss straight after the anchor */
    CHECK(count(&s, CP_POWERLOSS, from) == 1);
    run(&s, 20);
    CHECK(count(&s, CP_COUNTER_RESET, from) == 0);
    CHECK(cp_notary_km_mm(&s.n) > odo);
    CHECK(llabs((long long)(cp_notary_km_mm(&s.n) * 1000 - s.truth_a_um)) <= 2 * UM);
    sim_done(&s);
}

static void test_config_records_registry_fingerprint(void)
{
    sim_t s;
    uint8_t kid[16];
    cp_record_t r;
    reg_key_load();
    cp_regkey_id(reg_pk, kid);
    uint64_t fp = 0;
    for (int i = 7; i >= 0; i--) fp = fp << 8 | kid[i];
    sim_init_reg(&s, "TEST-VIN-1", reg_pk);
    CHECK(find(&s, CP_CONFIG, 0, &r) >= 0 && r.aux == 1 && r.aux2 == fp);
    CHECK(count(&s, CP_CONFIG, 0) == 1);
    run(&s, 5);
    uint64_t from = s.c.n;
    CHECK(sim_restart(&s, 1) == CP_OK);                  /* same key: not repeated, calibration untouched */
    CHECK(count(&s, CP_CONFIG, from) == 0 && s.n.chain_um_per_tick == UM);
    uint8_t other[32];
    memset(other, 9, sizeof other);
    s.cfg.registry_pub = other;                          /* key changed: recorded again */
    from = s.c.n;
    CHECK(sim_restart(&s, 1) == CP_OK);
    CHECK(count(&s, CP_CONFIG, from) == 1 && s.n.chain_um_per_tick == UM);
    sim_done(&s);
    sim_init(&s, "TEST-VIN-1");                          /* no key pinned: no fingerprint record */
    CHECK(count(&s, CP_CONFIG, 0) == 0);
    sim_done(&s);
}

/* A chain with every notary event, for the Python verifier. */
static int mkdemo(const char *dir, const char *out)
{
    sim_t s;
    uint8_t e[CP_RECEIPT_ENTRY_SIZE];
    reg_key_load();
    sim_init_reg(&s, "CLOCKPROOF-DEMO-0001", reg_pk);
    s.motion = 0;
    run(&s, 30);
    s.a_on = 0; run(&s, 10); s.a_on = 1; run(&s, 20);                 /* blocker */
    s.p = 6; s.q = 10; run(&s, 20); s.p = s.q = 1; run(&s, 20);        /* scaled */
    s.extra_every = 5; run(&s, 10); s.extra_every = 0; run(&s, 10);    /* A ahead */
    s.a_on = s.b_on = 0; s.motion = 32000; run(&s, 7);                 /* both cut, IMU moving */
    s.a_on = s.b_on = 1; s.motion = 0; run(&s, 10);
    cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1);                   /* synthetic errno 1 */
    for (int i = 0; i < 20; i++) cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1); /* flood: some signed, rest suppressed */
    run(&s, 11);                                                       /* > tamper_summary_ns -> TAMPER_SUMMARY */
    s.ok = 0; run(&s, 1); s.ok = 1; run(&s, 5);                        /* sampler gap */
    s.ta = s.tb = 0; s.pid = 222; run(&s, 10);                         /* counter reset */
    make_entry(&s, s.c.n - 1, 1700000000u, reg_sk, reg_pk, e);
    CHECK(cp_notary_anchored(&s.n, s.now, s.c.n - 1, 1700000000u, e, sizeof e) == CP_OK);
    e[CP_RECEIPT_SIZE] ^= 1;                                           /* a corrupted receipt: RECEIPT_REJECTED */
    CHECK(cp_notary_anchored(&s.n, s.now, s.c.n - 1, 1700000000u, e, sizeof e) == CP_ERR_ARG);
    sim_restart(&s, 1); run(&s, 10);                                   /* notary restart */
    sim_reboot(&s, 1); run(&s, 10);                                    /* clean reboot */
    sim_reboot(&s, 0); run(&s, 10);                                    /* power loss */
    s.cfg.um_per_tick = 50500; sim_restart(&s, 1); run(&s, 10);        /* calibration */
    cp_notary_shutdown(&s.n, s.now);

    char cmd[512];
    FILE *f = fopen(out, "wb");
    if (!f) { perror(out); return 2; }
    uint8_t buf[4096];
    uint64_t off = 0;
    ssize_t k;
    while ((k = cp_chain_export_read(&s.c, off, buf, sizeof buf)) > 0) { fwrite(buf, 1, (size_t)k, f); off += (uint64_t)k; }
    fclose(f);
    snprintf(cmd, sizeof cmd, "mkdir -p '%s' && cp '%s/key.pub' '%s/key.pub'", dir, s.dir, dir);
    int rc = system(cmd);
    printf("notary demo: %lu records, %.3f km -> %s\n", (unsigned long)s.c.n, cp_notary_km_mm(&s.n) / 1e6, out);
    sim_done(&s);
    return rc == 0 && failures == 0 ? 0 : 1;
}

int main(int argc, char **argv)
{
    if (argc == 4 && strcmp(argv[1], "mkdemo") == 0)
        return mkdemo(argv[2], argv[3]);
    test_genesis_and_cadence();
    test_healthy_no_false_alarm();
    test_short_dropouts_do_not_alarm();
    test_blocker();
    test_blocker_while_parked_then_driving();
    test_scaled();
    test_a_ahead();
    test_imu_rule();
    test_sampler_gap();
    test_counter_reset();
    test_restart_same_boot();
    test_resume_by_device_id();
    test_reboots();
    test_episode_survives_restart();
    test_config_and_identity();
    test_anchor_and_tamper();
    test_tamper_summary();
    test_anchor_valid_receipt();
    test_anchor_reject_reasons();
    test_anchor_null_entry_without_pinned_key_is_legacy();
    test_anchor_idempotent_retry();
    test_rejection_rate_limit_is_separate_from_tamper();
    test_resume_from_flagged_anchor_same_boot();
    test_recover_from_flagged_anchor_new_boot();
    test_config_records_registry_fingerprint();
    printf("model: %s\n", cp_ratio_model.source);
    printf("%d checks, %d failures\n", checks, failures);
    return failures != 0;
}
