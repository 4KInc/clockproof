# Design: suppressed-tamper summary record

Date: 2026-12-10 · Status: proposed (awaiting approval)

## Intent / why

`cp_notary_tamper()` rate-limits `TAMPER_ATTEMPT` records to `tamper_per_s`
(default 5/s). Everything over the limit bumps `n->tamper_suppressed` and is
*not signed* (cp_notary.c:413, comment "reported in status, not signed"). So a
flood on `/dev/odo` leaves only ~5 signed records per second; the rest exist
only in the live process's status JSON and vanish on exit. A verifier replaying
the chain later cannot see the flood happened.

A signed **`TAMPER_SUMMARY`** record closes that gap: the suppressed count
survives in the chain itself, cryptographically bound to its position, so
"nothing an attacker does to this device goes unaccounted for" holds for the
permanent record, not just the running process.

## Goals

- Every suppressed tamper attempt is accounted for in the signed chain, as an
  aggregate count, within a bounded time of being suppressed.
- Bounded record count: a sustained flood cannot inflate the chain in
  proportion to the attack.
- The summary is never itself rate-limited.
- The verifier (`cpchain.py`) and `cp_type_name` recognise the new type.

## Non-goals

- Per-attempt detail for suppressed attempts (pid/uid/path/errno). Those are
  captured only for the ones that *are* signed; the summary carries a count and
  a time span, not a list.
- Surviving power loss. A summary still pending when power is cut is lost, same
  as everything else in that unflushed window — consistent with the model, and
  the next boot's `POWERLOSS` already marks the discontinuity.

## Anti-goals

- Do not change `tamper_suppressed`'s existing lifetime-counter semantics in the
  status JSON (odo_notary.c:154) — an existing host test asserts on it
  (test_notary.c:572).

## Approaches considered

- **A — checkpoint-cadence flush**: flush pending suppressed into a summary at
  the next `CHECKPOINT`/shutdown. Bounded record count, but checkpoints only
  fire every 300 s when the wheel is stationary (maybe_checkpoint, cp_notary.c:271),
  so a parked-car flood is buried up to 5 min. Rejected: blind window + weak demo.
- **B — per-rate-window flush**: emit a summary each 1-s window that had
  suppression. Precise, but a sustained flood emits ~1 record/s — the attack
  inflates the chain. Rejected: unbounded in the attack.
- **C — edge flush**: emit when the flood subsides + on shutdown. Fewest
  records, but the count lags arbitrarily and the only hard guarantee is the
  shutdown path. Rejected: weak timeliness guarantee.
- **A' — chosen: bounded-cadence flush, decoupled from motion.** Accumulate
  suppressed attempts; emit one signed `TAMPER_SUMMARY` when the oldest pending
  suppression is older than `tamper_summary_ns` (default 10 s), and on shutdown
  if any are pending. At most one summary per 10 s under a flood (bounded),
  latency bounded regardless of whether the wheel moves, precise enough because
  the record's own `mono_ns` plus the carried span timestamp the window.

## The how (decided)

New record type:
- `CP_TAMPER_SUMMARY = 17` in `enum cp_type`; `CP_TYPE_MAX` 16 -> 17.
  `CP_TYPE_MAX_V1` stays 12 (v2-only type). Add to `cp_type_name` (cp_record.c).
- Field use: `aux` = suppressed count in this summary (uint32);
  `aux2` = span in ns from the first to the last suppressed attempt in the
  window (the record's `mono_ns` is the flush time / window end).

New config:
- `uint64_t tamper_summary_ns` in `cp_notary_cfg_t`, default `10 * NS_PER_S`,
  set in `cp_notary_cfg_default`.

New state (`cp_notary_t`):
- `uint32_t tamper_sum_pending` — suppressed attempts not yet summarised.
- `uint64_t tamper_sum_first` — mono_ns of the first pending suppressed attempt.
- `uint64_t tamper_sum_last`  — mono_ns of the most recent pending one.
- `tamper_suppressed` (lifetime) is left exactly as is.

Logic:
- In `cp_notary_tamper`, on the suppression branch: if `tamper_sum_pending == 0`
  set `tamper_sum_first = n->now`; always set `tamper_sum_last = n->now` and
  `tamper_sum_pending++` (alongside the existing `tamper_suppressed++`).
- A helper `flush_tamper_summary(n)`: if `tamper_sum_pending > 0`, emit
  `CP_TAMPER_SUMMARY` with `aux = tamper_sum_pending`,
  `aux2 = tamper_sum_last - tamper_sum_first`, then zero the pending trio.
- Call it from:
  - `cp_notary_step` (runs every ~100 ms): if pending and
    `n->now - tamper_sum_first >= cfg.tamper_summary_ns`, flush. Placed so a
    flush happens before `maybe_checkpoint`.
  - `cp_notary_shutdown`: flush before emitting `SHUTDOWN`.
- Replay (`cp_notary_start` restore switch, ~cp_notary.c:290): `CP_TAMPER_SUMMARY`
  rebuilds no state -> no case needed (default ignores it), confirm it is not
  treated as unknown/bad.

Verifier + tooling:
- `tools/cpchain.py`: add type 17 -> "TAMPER_SUMMARY" to the type map; show
  `aux` as the suppressed count. Ensure `verify_export` does not warn on it.
- `src/odo_uplink.c` classifies by raw type byte only; a new type flows through
  untouched (registry cares about ANCHORED). No change expected; verify.

## What's left to the builder

- Exact placement of the flush call within `cp_notary_step` relative to the
  gap/resume handling (must run when `obs->ok`, before checkpoint).
- Whether to also flush on `cp_notary_checkpoint` (devctl-forced) for tidiness —
  builder's call; harmless either way.

## Tests (host/test_notary.c)

- Flood one 1-s window past the limit, advance `now` past `tamper_summary_ns`,
  `step`, assert exactly one `TAMPER_SUMMARY` with `aux` = suppressed count and
  pending reset to 0; a second quiet window emits none.
- Suppress, then `shutdown` before the cadence elapses -> summary present
  immediately before `SHUTDOWN`.
- No suppression -> no summary ever.
- Existing `tamper_signed`/`tamper_suppressed` assertions still hold.
