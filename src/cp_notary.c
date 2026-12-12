/* Notary core. See include/cp_notary.h for the rules and docs/FORMAT.md for the records. */
#include <string.h>

#include "cp_notary.h"
#include "cp_receipt.h"
#include "cp_record.h"
#include "cp_sidecar.h"

#ifdef CP_FAULT_PULL
/* TEST/DEMO ONLY. Compiled only into the odo-notary-faultpull target (-DCP_FAULT_PULL),
 * never into the production build (make qnx / QTARGETS) or the host tests. Even when
 * compiled in, it does NOTHING unless the environment variable CP_FAULT_PULL=1 is set,
 * and then it fires at most ONCE per process. So an odo-notary-faultpull started without
 * that env behaves exactly like the production notary. When armed, it holds the notary in
 * the fsync->ANCHORED gap (one anchor) so an external power pull lands an orphan receipt
 * (sidecar fsynced) with no ANCHORED record. See anchored_receipt() below. */
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
static void cp_fault_pull_hook(void)
{
    static int fired = 0;
    const char *e = getenv("CP_FAULT_PULL");
    if (fired || !e || strcmp(e, "1") != 0) return; /* disarmed unless CP_FAULT_PULL=1; once per process */
    fired = 1;
    fprintf(stderr, "odo-notary: CP_FAULT_PULL armed: sidecar fsynced, ANCHORED NOT yet written."
                    " PULL NOW (holding 30 s)...\n");
    fflush(stderr);
    sleep(30);
    fprintf(stderr, "odo-notary: CP_FAULT_PULL: 30 s elapsed with no pull; writing ANCHORED normally"
                    " (will not fire again this process).\n");
    fflush(stderr);
}
#endif

#define NS_PER_S   1000000000ull
#define NEVER      UINT64_MAX

void cp_notary_cfg_default(cp_notary_cfg_t *c)
{
    memset(c, 0, sizeof *c);
    c->vin = "";
    c->um_per_tick = 50000;
    c->ckpt_mm = 100000;
    c->ckpt_ns = 10 * NS_PER_S;
    c->idle_ns = 300 * NS_PER_S;
    c->blk_ns = 2 * NS_PER_S;
    c->blk_min_mtps = 2000;
    c->blk_clear_ticks = 3;
    c->imu_ns = 5 * NS_PER_S;
    c->imu_on_q15 = (int16_t)(0.9 * 32767);
    c->imu_off_q15 = (int16_t)(0.5 * 32767);
    c->tamper_per_s = 5;
    c->tamper_summary_ns = 10 * NS_PER_S;
    c->rej_per_s = 5;
    c->model = &cp_ratio_model;
}

/* ---- helpers ---- */

static int64_t gap_um(const cp_notary_t *n) { return (int64_t)(n->um_b - n->um_a); }

static uint32_t ratio_ppm(uint64_t a, uint64_t b)
{
    if (b == 0) return UINT32_MAX;
    uint64_t r = a * 1000000ull / b;
    return r > UINT32_MAX ? UINT32_MAX : (uint32_t)r;
}

static uint64_t le64(const uint8_t *p)
{
    uint64_t v = 0;
    for (int i = 7; i >= 0; i--) v = v << 8 | p[i];
    return v;
}

static void put_le64(uint8_t *p, uint64_t v)
{
    for (int i = 0; i < 8; i++) p[i] = (uint8_t)(v >> (8 * i));
}

/* ticks_override: 16 bytes copied verbatim into body offsets 32..47 (ticks_a, ticks_b).
 * It is how a receipt-flagged ANCHORED carries its commitment: a signed record cannot
 * be edited afterwards, so the bytes go in before signing. */
static int emit_full(cp_notary_t *n, uint16_t type, uint32_t aux, uint64_t aux2,
                     uint16_t extra_flags, const uint8_t *ticks_override)
{
    cp_record_t r;
    memset(&r, 0, sizeof r);
    r.type = type;
    r.boot_id = n->boot_id;
    r.mono_ns = n->now;
    r.ticks_a = ticks_override ? le64(ticks_override) : n->raw_a;
    r.ticks_b = ticks_override ? le64(ticks_override + 8) : n->raw_b;
    r.dist_mm = n->um_a / 1000u;
    r.dist_b_mm = n->um_b / 1000u;
    r.motion_q15 = n->motion;
    r.flags = (uint16_t)(((n->blk_ab || n->blk_imu) ? CP_FLAG_BLOCKER_ACTIVE : 0) |
                         (n->motion < 0 ? CP_FLAG_NO_IMU : 0) |
                         (n->scaled ? CP_FLAG_SCALED_ACTIVE : 0) | extra_flags);
    r.aux = aux;
    r.aux2 = aux2;
    int e = cp_chain_append(n->chain, &r);
    if (e != CP_OK) return e;
    n->last_rec_ns = n->now;
    n->last_rec_um_a = n->um_a;
    n->moved_since_rec = 0;
    if (type != CP_CHECKPOINT) {
        n->events++;
        n->last_event = type;
    }
    return CP_OK;
}

static int emit(cp_notary_t *n, uint16_t type, uint32_t aux, uint64_t aux2)
{
    return emit_full(n, type, aux, aux2, 0, NULL);
}

#define EMIT_FULL(n, t, a, a2, f, o) do { int e_ = emit_full(n, t, a, a2, f, o); if (e_ != CP_OK) return e_; } while (0)
#define EMIT(n, t, a, a2) do { int e_ = emit(n, t, a, a2); if (e_ != CP_OK) return e_; } while (0)

static int flush_tamper_summary(cp_notary_t *n);
static int flush_rej_summary(cp_notary_t *n);

/* CONFIG aux values: 0 = calibration (aux2 = um/tick), 1 = pinned registry key
 * (aux2 = first 8 bytes of its key_id, little-endian), 2 = chain resumed by device
 * ID with the VIN not presented (aux2 = 0). */
#define CONFIG_CALIBRATION 0u
#define CONFIG_REGISTRY_KEY 1u
#define CONFIG_RESUMED_BY_ID 2u

static void reset_window(cp_notary_t *n)
{
    n->win_a = n->win_b = 0;
    n->win_t0 = n->now;
    n->run_low = n->run_high = n->run_ok = 0;
}

static void reset_timers(cp_notary_t *n)
{
    n->t_a_last = n->now;
    n->b_since_a = 0;
    memset(n->b_ring, 0, sizeof n->b_ring);
    n->imu_still_since = n->imu_low_since = NEVER;
    n->win_prev_a_um = n->um_a;
    n->win_prev_b_um = n->um_b;
    reset_window(n);
}

/* Take the sampler's counters. Returns the channels that went backwards; those
 * are rebased (nothing credited), the others are credited. */
static uint32_t credit(cp_notary_t *n, const cp_obs_t *o, uint64_t *da, uint64_t *db)
{
    uint32_t back = 0;
    *da = *db = 0;
    if (o->ticks_a < n->raw_a) back |= 1; else *da = o->ticks_a - n->raw_a;
    if (o->ticks_b < n->raw_b) back |= 2; else *db = o->ticks_b - n->raw_b;
    n->raw_a = o->ticks_a;
    n->raw_b = o->ticks_b;
    n->pid = o->sampler_pid;
    n->um_a += *da * n->chain_um_per_tick;
    n->um_b += *db * n->chain_um_per_tick;
    if (*da || *db) n->moved_since_rec = 1;
    return back;
}

/* ---- rules ---- */

static uint64_t b_recent(cp_notary_t *n, uint64_t db)
{
    /* B ticks over the last blk_ns, from a ring of (time, ticks) steps. */
    n->b_ring[n->b_ring_i].t = n->now;
    n->b_ring[n->b_ring_i].db = db;
    n->b_ring_i = (n->b_ring_i + 1) % CP_NOTARY_RING;
    uint64_t sum = 0;
    for (unsigned i = 0; i < CP_NOTARY_RING; i++)
        if (n->b_ring[i].t && n->now - n->b_ring[i].t < n->cfg.blk_ns)
            sum += n->b_ring[i].db;
    return sum;
}

static int close_scaled(cp_notary_t *n, uint64_t a_um, uint64_t b_um)
{
    uint64_t da = (a_um - n->sc_a0_um) / 1000u, db = (b_um - n->sc_b0_um) / 1000u;
    n->scaled = 0;
    EMIT(n, CP_SCALED_FEED_CLEAR, ratio_ppm(da, db), db > da ? db - da : 0);
    return CP_OK;
}

static int rule_blocker_ab(cp_notary_t *n, uint64_t da, uint64_t db)
{
    const cp_notary_cfg_t *c = &n->cfg;
    uint64_t recent = b_recent(n, db);
    if (da) {
        n->t_a_last = n->now;
        n->b_since_a = 0;
        if (n->blk_ab) {
            n->blk_a_resume += (uint32_t)(da > c->blk_clear_ticks ? c->blk_clear_ticks : da);
            if (n->blk_a_resume >= c->blk_clear_ticks) {
                int64_t un = gap_um(n) - n->blk_ab_gap0;
                n->blk_ab = 0;
                EMIT(n, CP_BLOCKER_CLEAR, 1, un > 0 ? (uint64_t)un / 1000u : 0);
                reset_window(n);
            }
        }
        return CP_OK;
    }
    if (db && n->b_since_a == 0) n->t_b_first = n->now; /* B moving, A silent, from here */
    n->b_since_a += db;
    if (n->blk_ab || n->b_since_a == 0) return CP_OK;
    uint64_t silent = n->now - n->t_b_first;
    uint64_t ms = c->blk_ns / 1000000u;
    if (silent >= c->blk_ns && ms && recent * 1000000u / ms >= c->blk_min_mtps) {
        uint64_t since_um = n->b_since_a * n->chain_um_per_tick;
        n->blk_ab_gap0 = gap_um(n) - (int64_t)since_um;
        /* A scaled-feed episode ends where A stopped: from here it is a blocker. */
        if (n->scaled) {
            int e = close_scaled(n, n->um_a, n->um_b - since_um);
            if (e) return e;
        }
        n->blk_ab = 1;
        n->blk_a_resume = 0;
        EMIT(n, CP_BLOCKER_SUSPECT, 1, since_um / 1000u);
    }
    return CP_OK;
}

static int rule_blocker_imu(cp_notary_t *n, uint64_t da, uint64_t db)
{
    const cp_notary_cfg_t *c = &n->cfg;
    if (n->motion < 0) return CP_OK;
    if (!n->blk_imu) {
        if (n->motion >= c->imu_on_q15 && !da && !db) {
            if (n->imu_still_since == NEVER) n->imu_still_since = n->now;
            if (n->now - n->imu_still_since >= c->imu_ns) {
                n->blk_imu = 1;
                n->imu_low_since = NEVER;
                EMIT(n, CP_BLOCKER_SUSPECT, 2, 0); /* distance unknown: both feeds silent */
            }
        } else {
            n->imu_still_since = NEVER;
        }
        return CP_OK;
    }
    int end = da || db;
    if (!end && n->motion < c->imu_off_q15) {
        if (n->imu_low_since == NEVER) n->imu_low_since = n->now;
        end = n->now - n->imu_low_since >= c->imu_ns;
    } else if (!end) {
        n->imu_low_since = NEVER;
    }
    if (end) {
        n->blk_imu = 0;
        n->imu_still_since = NEVER;
        EMIT(n, CP_BLOCKER_CLEAR, 2, 0);
    }
    return CP_OK;
}

static int rule_ratio(cp_notary_t *n, uint64_t da, uint64_t db)
{
    const cp_ratio_model_t *m = n->cfg.model;
    if (n->blk_ab || n->b_since_a >= m->stop_ticks) {
        /* A stopped: the blocker rule's case, not scaling. Start the window again. */
        n->win_a = n->win_b = 0;
        n->win_t0 = n->now;
        n->win_prev_a_um = n->um_a; /* don't reach across an A-stop */
        n->win_prev_b_um = n->um_b;
        return CP_OK;
    }
    n->win_a += da;
    n->win_b += db;
    if (n->win_b < m->window_b && n->win_a < 2ull * m->window_b)
        return CP_OK;

    uint64_t ms = (n->now - n->win_t0) / 1000000u;
    uint64_t mtps = ms ? n->win_b * 1000000u / ms : UINT32_MAX;
    const cp_ratio_band_t *band = cp_ratio_band(m, mtps > UINT32_MAX ? UINT32_MAX : (uint32_t)mtps);
    uint32_t r = ratio_ppm(n->win_a, n->win_b);
    n->last_ratio_ppm = r;
    uint64_t u = n->chain_um_per_tick;

    uint64_t ws_a = n->um_a - n->win_a * u; /* this window's start totals */
    uint64_t ws_b = n->um_b - n->win_b * u;

    if (r < band->lo_ppm) {
        if (n->run_low++ == 0) {
            /* Start not-counted accounting one window before the first low window.
             * The onset usually falls mid-window, and that straddle window may blend
             * at/above the 0.95 threshold (so it is not itself "low") -- its scaled
             * shortfall would otherwise be excluded. Healthy ticks in the included
             * window have da==db (zero to b-a), so this never over-counts. */
            n->run_a0_um = n->win_prev_a_um;
            n->run_b0_um = n->win_prev_b_um;
        }
        n->run_high = n->run_ok = 0;
    } else if (r > band->hi_ppm) {
        n->run_high++;
        n->run_low = n->run_ok = 0;
    } else {
        n->run_ok++;
        n->run_low = n->run_high = 0;
    }
    n->win_prev_a_um = ws_a; /* remember this window's start for the next window */
    n->win_prev_b_um = ws_b;
    n->win_a = n->win_b = 0;
    n->win_t0 = n->now;

    if (!n->scaled && n->run_low >= m->k_on) {
        uint64_t a = (n->um_a - n->run_a0_um) / 1000u, b = (n->um_b - n->run_b0_um) / 1000u;
        uint64_t under = b > a ? b - a : 0;
        n->scaled = 1;
        n->sc_a0_um = n->run_a0_um;
        n->sc_b0_um = n->run_b0_um;
        EMIT(n, CP_SCALED_FEED, ratio_ppm(a, b),
             (b > UINT32_MAX ? UINT32_MAX : b) | ((under > UINT32_MAX ? UINT32_MAX : under) << 32));
    } else if (n->scaled && n->run_ok >= m->k_off) {
        int e = close_scaled(n, n->um_a, n->um_b);
        if (e) return e;
    }
    if (!n->mismatch && n->run_high >= m->k_on) {
        n->mismatch = 1;
        EMIT(n, CP_SENSOR_MISMATCH, r, 0);
    } else if (n->mismatch && n->run_ok >= m->k_off) {
        n->mismatch = 0;
    }
    return CP_OK;
}

static int maybe_checkpoint(cp_notary_t *n)
{
    const cp_notary_cfg_t *c = &n->cfg;
    if (n->um_a - n->last_rec_um_a >= c->ckpt_mm * 1000u ||
        (n->moved_since_rec && n->now - n->last_rec_ns >= c->ckpt_ns) ||
        n->now - n->last_rec_ns >= c->idle_ns)
        EMIT(n, CP_CHECKPOINT, 0, 0);
    return CP_OK;
}

/* ---- restore ---- */

/* Re-derive what the chain already says: calibration, last anchor, open episodes. */
static int restore(cp_notary_t *n)
{
    cp_record_t r;
    n->last_anchor = NEVER;
    for (uint64_t s = 0; s < n->chain->n; s++) {
        int e = cp_chain_read(n->chain, s, &r);
        if (e != CP_OK) return e;
        int64_t gap = (int64_t)(r.dist_b_mm - r.dist_mm) * 1000;
        switch (r.type) {
        case CP_GENESIS: n->chain_um_per_tick = (uint32_t)r.aux2; break;
        case CP_CONFIG:
            if (r.aux == CONFIG_REGISTRY_KEY) { n->reg_fp_valid = 1; n->reg_fp = r.aux2; }
            else if (r.aux == CONFIG_CALIBRATION) n->chain_um_per_tick = (uint32_t)r.aux2;
            /* CONFIG_RESUMED_BY_ID (and any future sub-kind) carries no calibration: ignore */
            break;
        case CP_ANCHORED:
            n->last_anchor = r.aux2;
            n->last_commit_valid = (r.flags & CP_FLAG_RECEIPT) != 0;
            if (n->last_commit_valid) { put_le64(n->last_commit, r.ticks_a); put_le64(n->last_commit + 8, r.ticks_b); }
            break;
        case CP_BLOCKER_SUSPECT:
            if (r.aux == 1) { n->blk_ab = 1; n->blk_ab_gap0 = gap - (int64_t)r.aux2 * 1000; }
            else n->blk_imu = 1;
            break;
        case CP_BLOCKER_CLEAR:
            if (r.aux == 1) n->blk_ab = 0; else n->blk_imu = 0;
            break;
        case CP_SCALED_FEED: {
            uint64_t win = r.aux2 & 0xffffffffu, under = r.aux2 >> 32;
            n->scaled = 1;
            n->sc_b0_um = (r.dist_b_mm - win) * 1000;
            n->sc_a0_um = (r.dist_mm - (win - under)) * 1000;
            break;
        }
        case CP_SCALED_FEED_CLEAR: n->scaled = 0; break;
        default: break;
        }
        /* A receipt-flagged ANCHORED holds a commitment where the counters go. */
        if (!(r.type == CP_ANCHORED && (r.flags & CP_FLAG_RECEIPT))) { n->real_a = r.ticks_a; n->real_b = r.ticks_b; }
    }
    return CP_OK;
}

/* ---- API ---- */

/* Record the pinned registry key's fingerprint once per key (again if it changes). */
static int emit_reg_config(cp_notary_t *n)
{
    uint8_t kid[CP_KEYID_SIZE];
    if (!n->cfg.registry_pub) return CP_OK;
    cp_regkey_id(n->cfg.registry_pub, kid);
    uint64_t fp = le64(kid);
    if (n->reg_fp_valid && n->reg_fp == fp) return CP_OK;
    n->reg_fp_valid = 1;
    n->reg_fp = fp;
    return emit(n, CP_CONFIG, CONFIG_REGISTRY_KEY, fp);
}

int cp_notary_start(cp_notary_t *n, cp_chain_t *c, const cp_notary_cfg_t *cfg,
                    uint64_t now, int same_boot, const cp_obs_t *obs)
{
    uint8_t id[CP_DEVICE_ID_SIZE];
    uint64_t da, db;
    int e;
    memset(n, 0, sizeof *n);
    n->cfg = *cfg;
    if (!n->cfg.model) n->cfg.model = &cp_ratio_model;
    n->chain = c;
    n->now = now;
    n->motion = obs ? obs->motion_q15 : -1;
    n->last_anchor = NEVER;
    int by_id = cfg->device_id != NULL;
    int has_vin = cfg->vin && cfg->vin[0];
    if (!cfg->um_per_tick) return CP_ERR_ARG;
    if (by_id == has_vin) return CP_ERR_ARG; /* exactly one of vin / device_id */
    if (by_id) memcpy(id, cfg->device_id, sizeof id);
    else cp_device_id(cfg->vin, id);

    if (c->n == 0) {
        if (by_id) return CP_ERR_ARG; /* device_id is resume-only; a new chain needs a VIN */
        memcpy(c->device_id, id, sizeof id);
        n->boot_id = 1;
        n->chain_um_per_tick = cfg->um_per_tick;
        if (obs && obs->ok) { n->raw_a = obs->ticks_a; n->raw_b = obs->ticks_b; n->pid = obs->sampler_pid; }
        reset_timers(n);
        EMIT(n, CP_GENESIS, 0, cfg->um_per_tick);
        e = emit_reg_config(n);
        if (e != CP_OK) return e;
        if (!obs || !obs->ok) { n->in_gap = 1; EMIT(n, CP_GAP, 1, obs ? obs->stale_ns : 0); }
        return CP_OK;
    }
    if (memcmp(c->device_id, id, sizeof id) != 0) return CP_ERR_ARG;
    e = restore(n);
    if (e != CP_OK) return e;

    const cp_record_t *last = &c->last;
    n->um_a = last->dist_mm * 1000;
    n->um_b = last->dist_b_mm * 1000;
    reset_timers(n);

    if (same_boot && now >= last->mono_ns) {
        /* Notary restarted; the sampler kept counting. */
        n->boot_id = last->boot_id;
        n->raw_a = n->real_a; /* not last->ticks: a flagged ANCHORED's are a commitment */
        n->raw_b = n->real_b;
        EMIT(n, CP_GAP, 2, now - last->mono_ns);
        uint32_t back = 0;
        if (obs && obs->ok) back = credit(n, obs, &da, &db);
        EMIT(n, CP_RESUME, 2, 0);
        if (back) EMIT(n, CP_COUNTER_RESET, back, n->pid);
    } else {
        /* New boot: the sampler's counters started again at zero. */
        n->boot_id = last->boot_id + 1;
        if (obs && obs->ok) credit(n, obs, &da, &db);
        EMIT(n, last->type == CP_SHUTDOWN ? CP_BOOT : CP_POWERLOSS, 0, last->seq);
    }
    if (n->chain_um_per_tick != cfg->um_per_tick) {
        n->chain_um_per_tick = cfg->um_per_tick;
        EMIT(n, CP_CONFIG, CONFIG_CALIBRATION, cfg->um_per_tick);
    }
    if (by_id) EMIT(n, CP_CONFIG, CONFIG_RESUMED_BY_ID, 0); /* VIN not presented this resume */
    e = emit_reg_config(n);
    if (e != CP_OK) return e;
    if (!obs || !obs->ok) { n->in_gap = 1; EMIT(n, CP_GAP, 1, obs ? obs->stale_ns : 0); }
    return CP_OK;
}

int cp_notary_step(cp_notary_t *n, uint64_t now, const cp_obs_t *obs)
{
    uint64_t da, db;
    if (now > n->now) n->now = now;
    if (n->tamper_sum_pending && n->now - n->tamper_sum_first >= n->cfg.tamper_summary_ns) {
        int ef = flush_tamper_summary(n);
        if (ef != CP_OK) return ef;
    }
    if (n->rej_sum_pending && n->now - n->rej_sum_first >= n->cfg.tamper_summary_ns) {
        int ef = flush_rej_summary(n);
        if (ef != CP_OK) return ef;
    }
    n->motion = obs->motion_q15;
    if (!obs->ok) {
        if (!n->in_gap) {
            n->in_gap = 1;
            EMIT(n, CP_GAP, 1, obs->stale_ns);
        }
        return CP_OK;
    }
    uint32_t back = credit(n, obs, &da, &db);
    if (n->in_gap) {
        n->in_gap = 0;
        EMIT(n, CP_RESUME, 1, 0);
        if (back) EMIT(n, CP_COUNTER_RESET, back, n->pid);
        reset_timers(n);
        return maybe_checkpoint(n);
    }
    if (back) {
        EMIT(n, CP_COUNTER_RESET, back, n->pid);
        reset_timers(n);
        return maybe_checkpoint(n);
    }
    int e;
    if ((e = rule_blocker_ab(n, da, db)) != CP_OK) return e;
    if ((e = rule_blocker_imu(n, da, db)) != CP_OK) return e;
    if ((e = rule_ratio(n, da, db)) != CP_OK) return e;
    return maybe_checkpoint(n);
}

static int flush_tamper_summary(cp_notary_t *n)
{
    if (n->tamper_sum_pending == 0) return CP_OK;
    uint32_t cnt = n->tamper_sum_pending;
    uint64_t span = n->tamper_sum_last - n->tamper_sum_first;
    n->tamper_sum_pending = 0;
    n->tamper_sum_first = n->tamper_sum_last = 0;
    EMIT(n, CP_TAMPER_SUMMARY, cnt, span);
    return CP_OK;
}

int cp_notary_tamper(cp_notary_t *n, uint64_t now, uint32_t pid, uint32_t uid, uint16_t path, uint16_t err)
{
    if (now > n->now) n->now = now;
    if (n->now - n->tamper_window_ns >= NS_PER_S) {
        n->tamper_window_ns = n->now;
        n->tamper_in_window = 0;
    }
    if (n->tamper_in_window >= n->cfg.tamper_per_s) {
        n->tamper_suppressed++; /* reported in status; count is signed into a TAMPER_SUMMARY */
        if (n->tamper_sum_pending == 0) n->tamper_sum_first = n->now;
        n->tamper_sum_last = n->now;
        n->tamper_sum_pending++;
        return CP_OK;
    }
    n->tamper_in_window++;
    n->tamper_signed++;
    EMIT(n, CP_TAMPER_ATTEMPT, pid, CP_TAMPER_AUX2(uid, path, err));
    return CP_OK;
}

static int flush_rej_summary(cp_notary_t *n)
{
    if (n->rej_sum_pending == 0) return CP_OK;
    uint32_t cnt = n->rej_sum_pending;
    n->rej_sum_pending = 0;
    n->rej_sum_first = 0;
    EMIT(n, CP_RECEIPT_REJECTED, 0, cnt); /* aux 0 = summary; aux2 = suppressed count */
    return CP_OK;
}

/* Sign a RECEIPT_REJECTED{aux = reason, aux2 = seq claimed}, on its own 1 s window and
 * suppressed count (nothing shared with the tamper limiter). Returns CP_ERR_ARG. */
static int reject(cp_notary_t *n, uint32_t reason, uint64_t seq)
{
    if (n->now - n->rej_window_ns >= NS_PER_S) {
        n->rej_window_ns = n->now;
        n->rej_in_window = 0;
    }
    if (n->rej_in_window >= n->cfg.rej_per_s) {
        n->rej_suppressed++;
        if (n->rej_sum_pending == 0) n->rej_sum_first = n->now;
        n->rej_sum_pending++;
        return CP_ERR_ARG;
    }
    n->rej_in_window++;
    n->rej_signed++;
    int e = emit(n, CP_RECEIPT_REJECTED, reason, seq);
    return e != CP_OK ? e : CP_ERR_ARG;
}

static int anchored_receipt(cp_notary_t *n, uint64_t seq, uint32_t recv_time,
                            const uint8_t *entry, size_t len)
{
    const uint8_t *pub = n->cfg.registry_pub;
    uint8_t kid[CP_KEYID_SIZE], commit[CP_COMMIT_SIZE], h[CP_HASH_SIZE];
    cp_receipt_t R;
    cp_record_t rec;

    if (!entry || len == 0) return reject(n, 6, seq);
    if (len != CP_RECEIPT_ENTRY_SIZE) return reject(n, 5, seq);
    if (!pub) return reject(n, 2, seq); /* nothing pinned: no key can match */
    if (cp_receipt_unpack(entry, &R) != 0) return reject(n, 4, seq);
    if (cp_receipt_check_sig(entry, entry + CP_RECEIPT_SIZE, pub) != 0) return reject(n, 1, seq);
    cp_regkey_id(pub, kid);
    if (memcmp(R.key_id, kid, sizeof kid) != 0 ||
        memcmp(entry + CP_RECEIPT_SIZE + 64, pub, 32) != 0) return reject(n, 2, seq);
    if (memcmp(R.device_id, n->chain->device_id, CP_DEVICE_ID_SIZE) != 0) return reject(n, 3, seq);
    if (R.anchored_seq != seq || R.recv_time != recv_time || R.anchored_seq >= n->chain->n ||
        cp_chain_read(n->chain, R.anchored_seq, &rec) != CP_OK)
        return reject(n, 4, seq);
    cp_record_hash(&rec, h);
    if (memcmp(h, R.head_hash, sizeof h) != 0 || rec.dist_mm != R.km_a_mm ||
        rec.dist_b_mm != R.km_b_mm)
        return reject(n, 4, seq);

    cp_receipt_commit(entry, commit);
    if (n->last_anchor != NEVER && R.anchored_seq <= n->last_anchor) {
        if (R.anchored_seq == n->last_anchor && n->last_commit_valid &&
            memcmp(commit, n->last_commit, sizeof commit) == 0)
            return CP_OK; /* a retry of what is already anchored */
        return reject(n, 4, seq);
    }
    /* Sidecar first, fsynced: a crash after this leaves an orphan receipt, never an
     * ANCHORED whose receipt is missing. */
    if (n->cfg.sidecar_dir && cp_sidecar_append(n->cfg.sidecar_dir, entry) != 0) return CP_ERR_IO;
#ifdef CP_FAULT_PULL
    cp_fault_pull_hook(); /* TEST/DEMO build only; see the guard block near the top of this file */
#endif
    EMIT_FULL(n, CP_ANCHORED, recv_time, R.anchored_seq, CP_FLAG_RECEIPT, commit);
    n->last_anchor = R.anchored_seq;
    memcpy(n->last_commit, commit, sizeof commit);
    n->last_commit_valid = 1;
    return CP_OK;
}

int cp_notary_anchored(cp_notary_t *n, uint64_t now, uint64_t seq, uint32_t recv_time,
                       const uint8_t *entry, size_t len)
{
    if (now > n->now) n->now = now;
    if ((!entry || len == 0) && !n->cfg.registry_pub) {
        if (seq >= n->chain->n || (n->last_anchor != NEVER && seq <= n->last_anchor))
            return CP_ERR_ARG;
        EMIT(n, CP_ANCHORED, recv_time, seq);
        n->last_anchor = seq;
        n->last_commit_valid = 0;
        return CP_OK;
    }
    return anchored_receipt(n, seq, recv_time, entry, len);
}

int cp_notary_checkpoint(cp_notary_t *n, uint64_t now)
{
    if (now > n->now) n->now = now;
    EMIT(n, CP_CHECKPOINT, 0, 0);
    return CP_OK;
}

int cp_notary_shutdown(cp_notary_t *n, uint64_t now)
{
    if (now > n->now) n->now = now;
    int ef = flush_tamper_summary(n);
    if (ef != CP_OK) return ef;
    ef = flush_rej_summary(n);
    if (ef != CP_OK) return ef;
    EMIT(n, CP_SHUTDOWN, 0, 0);
    return CP_OK;
}
