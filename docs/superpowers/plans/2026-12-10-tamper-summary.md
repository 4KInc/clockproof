# Suppressed-Tamper Summary Record Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Sign a `TAMPER_SUMMARY` record carrying the count of rate-limited (suppressed) tamper attempts, so a flood on `/dev/odo` leaves a tamper-evident trace in the chain, not only in live status.

**Architecture:** Add record type `CP_TAMPER_SUMMARY = 17`. `cp_notary_tamper` already drops attempts over `tamper_per_s` and bumps `tamper_suppressed`; add a parallel *pending* accumulator that a bounded-cadence flush (default 10 s, decoupled from wheel motion) and shutdown turn into one signed summary. The verifier learns the new type.

**Tech Stack:** C (notary core `src/cp_notary.c`, record `src/cp_record.c`, headers), host tests (`host/test_notary.c`, run via `make host-test`), Python verifier (`tools/cpchain.py`).

**Spec:** `docs/superpowers/specs/2026-12-10-tamper-summary-design.md`

## Global Constraints

- New type is v2-only: `CP_TYPE_MAX` 16 -> 17; `CP_TYPE_MAX_V1` stays 12.
- `aux` = suppressed count (uint32); `aux2` = ns span from first to last suppressed attempt in the window; the record's own `mono_ns` is the flush time.
- Do not change `tamper_suppressed`'s lifetime semantics or the existing status JSON (odo_notary.c:154); existing assertions `tamper_suppressed == 7`, `tamper_signed == 5` (test_notary.c:572-573) must still pass.
- The summary is emitted by the notary (not through `cp_notary_tamper`), so it is never itself rate-limited.
- Default `tamper_summary_ns = 10 * NS_PER_S`.

## Review Focus

- **Flood while the sampler is stale/gapped** (obs not ok): the flush must still fire — placed before `cp_notary_step`'s early returns. Covered by Task 1 shutdown/step tests; add a step-while-gapped assertion in Task 1.
- **Exactly-at-threshold timing**: `now - tamper_sum_first == tamper_summary_ns` should flush (use `>=`). Pinned in Task 1 Step 1.
- **No suppression ever**: no `TAMPER_SUMMARY` is emitted, and ordinary signed tampers do not create one. Pinned in Task 1.
- **Pending lost on power loss** (non-goal, but must not crash or double-count): replay of a chain containing `TAMPER_SUMMARY` rebuilds no state and is not flagged unknown. Pinned in Task 2 (verify) + Task 1 restart.
- **v1 chains**: a v1 reader must reject type 17 (> V1_MAX_TYPE). Already handled by `cpchain.py:120`; Task 2 adds the type to `TYPES` without touching that guard — confirm no regression.

---

### Task 1: Notary emits a bounded-cadence TAMPER_SUMMARY

**Files:**
- Modify: `include/cp_record.h` (enum, `CP_TYPE_MAX`)
- Modify: `src/cp_record.c:98-102` (`cp_type_name` names[])
- Modify: `include/cp_notary.h` (cfg field `tamper_summary_ns`; state `tamper_sum_pending`, `tamper_sum_first`, `tamper_sum_last`)
- Modify: `src/cp_notary.c` (`cp_notary_cfg_default`, new `flush_tamper_summary`, `cp_notary_tamper`, `cp_notary_step`, `cp_notary_shutdown`)
- Test: `host/test_notary.c` (new `test_tamper_summary`, registered in `main`)

**Interfaces:**
- Consumes: existing `emit(n,type,aux,aux2)` / `EMIT` macro; `cp_notary_t`, `cp_notary_cfg_t`; `NS_PER_S`.
- Produces: record type `CP_TAMPER_SUMMARY = 17`; `flush_tamper_summary(cp_notary_t *n)` returning `int` (CP_OK or chain error); cfg field `uint64_t tamper_summary_ns`.

- [ ] **Step 1: Write the failing test** `test_tamper_summary` in `host/test_notary.c` (register it in `main` after `test_anchor_and_tamper();`). Uses the existing `sim_t`, `run`, `count`, `find`, `sim_restart`, `sim_done` helpers.

```c
static void test_tamper_summary(void)
{
    sim_t s;
    sim_init(&s, "TEST-VIN-1");
    run(&s, 2);
    uint64_t from = s.c.n;

    /* 12 attempts in one 1-s window: 5 signed, 7 suppressed (as in test_anchor_and_tamper) */
    for (int i = 0; i < 12; i++) CHECK(cp_notary_tamper(&s.n, s.now, 4242, 1001, 2, 1) == CP_OK);
    CHECK(count(&s, CP_TAMPER_SUMMARY, from) == 0);      /* not flushed yet */
    CHECK(s.n.tamper_suppressed == 7);                   /* lifetime counter unchanged */

    /* advance just past the cadence and step: one summary, count 7, pending reset */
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
    CHECK(find(&s, CP_TAMPER_SUMMARY, from2, &r) >= 0 && r.aux >= 1);
    int64_t isum = find(&s, CP_TAMPER_SUMMARY, from2, NULL);
    int64_t ishut = find(&s, CP_SHUTDOWN, from2, NULL);
    CHECK(isum >= 0 && ishut >= 0 && isum < ishut);

    /* replay a chain containing TAMPER_SUMMARY: start succeeds, no spurious state */
    CHECK(sim_restart(&s, 1) == CP_OK);
    sim_done(&s);
}
```

- [ ] **Step 2: Run to verify it fails.** Run: `make host-test` (or `cc` the `build/host/test_notary` target). Expected: FAIL — `CP_TAMPER_SUMMARY` undeclared.

- [ ] **Step 3: Add the type.** In `include/cp_record.h`: add `CP_TAMPER_SUMMARY = 17,` to `enum cp_type` (after `CP_SCALED_FEED_CLEAR = 16`); change `#define CP_TYPE_MAX 16` to `17`. In `src/cp_record.c` `names[]`, append `"TAMPER_SUMMARY",` after `"SCALED_FEED_CLEAR",`.

- [ ] **Step 4: Add cfg + state.** In `include/cp_notary.h`: add `uint64_t tamper_summary_ns;` to `cp_notary_cfg_t` (near `tamper_per_s`); add `uint32_t tamper_sum_pending; uint64_t tamper_sum_first, tamper_sum_last;` to `cp_notary_t` (near the `tamper_*` block). In `cp_notary_cfg_default` (src/cp_notary.c) add `c->tamper_summary_ns = 10 * NS_PER_S;`.

- [ ] **Step 5: Implement the flush helper and wire it.** Add above `cp_notary_tamper`:

```c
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
```

  Wiring:
  - In `cp_notary_tamper`, inside the suppression branch (before `return CP_OK;` at cp_notary.c:414), after `n->tamper_suppressed++;`: `if (n->tamper_sum_pending == 0) n->tamper_sum_first = n->now; n->tamper_sum_last = n->now; n->tamper_sum_pending++;`
  - In `cp_notary_step`, immediately after `if (now > n->now) n->now = now;` (before the `!obs->ok` early return): `if (n->tamper_sum_pending && n->now - n->tamper_sum_first >= n->cfg.tamper_summary_ns) { int e = flush_tamper_summary(n); if (e != CP_OK) return e; }`
  - In `cp_notary_shutdown`, before `EMIT(n, CP_SHUTDOWN, ...)`: `int e = flush_tamper_summary(n); if (e != CP_OK) return e;`
  - Leave the restore switch (cp_notary.c:289) unchanged — `CP_TAMPER_SUMMARY` falls to `default: break;`.

- [ ] **Step 6: Run to verify it passes.** Run: `make host-test`. Expected: PASS — all checks, 0 failures, including the unchanged `test_anchor_and_tamper` assertions.

- [ ] **Step 7: Commit** (author karanheart96, no AI trailers — see Execution Handoff).

```bash
git add include/cp_record.h src/cp_record.c include/cp_notary.h src/cp_notary.c host/test_notary.c
git commit -m "notary: sign a TAMPER_SUMMARY for suppressed tamper floods"
```

---

### Task 2: Verifier recognises and describes TAMPER_SUMMARY

**Files:**
- Modify: `tools/cpchain.py:28` (`TYPES`), and the describe function (near cpchain.py:254, the `SCALED_FEED_CLEAR` branch)
- Modify: `host/test_notary.c` `mkdemo` (add a suppressed flood so the demo chain carries one `TAMPER_SUMMARY`)

**Interfaces:**
- Consumes: `CP_TAMPER_SUMMARY = 17` and its `aux`/`aux2` layout from Task 1.
- Produces: `TYPES[17] = "TAMPER_SUMMARY"`; a human line for it in the describe function.

- [ ] **Step 1: Add a suppressed flood to `mkdemo`** so the generated demo chain contains a `TAMPER_SUMMARY`. In `mkdemo` (host/test_notary.c), after an existing tamper sequence, add a burst over the limit followed by a shutdown or a step past the cadence, e.g. `for (int i = 0; i < 12; i++) cp_notary_tamper(&n, now, 4242, 1001, 2, 1);` then advance `now` past `cfg.tamper_summary_ns` and `cp_notary_step` once (match `mkdemo`'s local variable names).

- [ ] **Step 2: Write the failing check.** Run: `make host-test` then `python3 tools/cpchain.py verify build/host/notary-demo.bin | grep TAMPER_SUMMARY`. Expected before the change: the record shows as `?17` / unknown (FAIL: no `TAMPER_SUMMARY` line).

- [ ] **Step 3: Register and describe the type.** In `tools/cpchain.py` add `17: "TAMPER_SUMMARY",` to `TYPES` (in the v2 block). In the describe function add, alongside the other `if n == ...` branches:

```python
    if n == "TAMPER_SUMMARY":
        return f"{a} tamper attempt(s) suppressed (rate limit) over {a2 / 1e9:.1f} s; count signed, individual attempts not"
```

- [ ] **Step 4: Verify it passes.** Run: `make host-test && python3 tools/cpchain.py verify build/host/notary-demo.bin`. Expected: the demo chain verifies clean AND lists a `TAMPER_SUMMARY` line with the suppressed count; `?17` no longer appears.

- [ ] **Step 5: Commit.**

```bash
git add tools/cpchain.py host/test_notary.c
git commit -m "cpchain: recognise and describe TAMPER_SUMMARY records"
```

---

## Notes for the executor

- Build/test entry point: `make host-test` (Makefile:97) compiles and runs `build/host/test_notary`, then regenerates `build/host/notary-demo.bin` (Makefile:103). There is no separate test runner.
- `NS_PER_S` is already defined in `cp_notary.c`; `STEP_NS` (100 ms) in the test harness.
- Do not commit until the user asks (standing rule); the commit steps above are staged for when they do. Author every commit as `karanheart96 <machado.h@husky.neu.edu>` with no Co-Authored-By / AI trailers.
