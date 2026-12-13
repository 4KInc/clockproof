# Notary binary provenance — before Step 5 (2026-12-13)

**Why:** Step 5 exercises restore / rollback / fork. If the deployed notary predates
`eefbecd` ("restore() must not misread CONFIG(resumed-by-id) as a calibration change"),
Step 5 would be testing buggy restore code. So we pinned down which code built the chain
before running Step 5.

## Binaries in play

| | sha256 (12) | size | source |
|---|---|---|---|
| Deployed production `odo-notary` (Pi, built the 275 km chain + soak + Step 4A) | `52105fa2425e` | 512808 B | **unknown commit** |
| Repo `build/aarch64le/odo-notary` (on Mac, mtime 2026-12-11 17:46) | `15da57887a86` | 512816 B | eefbecd-era build |
| Repo `build/aarch64le/odo-uplink` | `ed897f33ddc3` | 335008 B | matches deployed |
| Pi `~/cp/cp-run.sh` (repushed today) | `95a68c8d1a24` | 3723 B | repo HEAD |

## Could not rebuild to confirm

The QNX SDP (`~/qnx800`) has only linux/win64/common hosts — **no macOS host**, so `qcc`
cannot run natively. The build runs in a Docker `qnx800` image, and Docker was **not
running / not on PATH** (CLI present at `~/.docker/bin/docker`). So the reproducibility
build (build HEAD twice) and per-commit builds could not be done in this session.

## Determined by source + artifact analysis instead

1. Production `odo-notary` is built from `src/odo_notary.c` + `cp_notary.c` + `cp_ratio.c`
   + CORE + MONO + IMU + `cp_rt.c` + `cp_shm.c` + headers, with **no** `-DCP_FAULT_PULL`.
2. The ONLY commits from `eefbecd`..HEAD that touch any of those inputs are `041435d` and
   `6014fe9`, and **every** change in both is inside `#ifdef CP_FAULT_PULL` (verified in the
   diffs). That macro is defined only for the `odo-notary-faultpull` target. ⇒ HEAD's
   production `odo-notary` bytes == eefbecd's production `odo-notary` bytes.
3. `15da5788` was built 2026-12-11 17:46 — after `eefbecd` (16:58), before `041435d` (17:48)
   ⇒ it is the eefbecd build of production `odo-notary`, i.e. HEAD-equivalent for production,
   and it **contains the restore() fix**.
4. Deployed `52105fa2` (512808 B) differs from `15da5788` (512816 B) by 8 bytes of real code
   (a size change rules out pure build non-determinism). The only production-notary source
   change in that window is `eefbecd` itself ⇒ **`52105fa2` is a PRE-`eefbecd` build and
   lacks the restore() fix.**

## Which code produced the existing chain

The 275 km chain, the overnight soak, and Step 4A were all written by `52105fa2`, a
**pre-eefbecd** notary (restore() fix absent). Those results stand on their own (Step 4A is
a power-loss/durability test, unaffected by the resume-CONFIG calibration bug). But Step 5's
restore/rollback/fork path must NOT be tested on `52105fa2`.

## Decision

Per the plan's rule ("pre-eefbecd ⇒ don't run Step 5 on it; deploy the HEAD build, host-test
green, record new PROD_SHA + commit, verify clean resume with no forged CONFIG, then Step 5"),
deploy a notary that contains `eefbecd` before Step 5. `15da5788` is that binary (and is
already on disk); a fresh reproducible Docker rebuild of HEAD is the stricter alternative if
Docker is started.

## Going forward (not done here)

Embed the git commit in the binary (`odo-notary --version`, and in the boot CONFIG record)
so every chain self-identifies the code that wrote it. Then provenance is a `--version` call,
not an archaeology session. Record the commit in `results/` for each run.

---

## RESOLUTION (2026-12-13, after Docker reproducibility build + chain scan)

My size-based inference above (that `52105fa2` is pre-eefbecd) was **WRONG**. Corrected by
direct evidence:

### Reproducibility build (qnx800 container, HEAD = 6c4555f)
- Built `odo-notary` at HEAD twice: both `6d845dbaad47f973`, size 512824 → **deterministic**.
- Three sizes now in play, each 8 bytes apart: `52105fa2`=512808, `15da5788`=512816,
  HEAD `6d845dba`=512824.

### Stripped `.text` comparison (ntoaarch64le-objcopy --only-section=.text)
- `15da5788`, buildA, buildB all have **identical** `.text` = `860917ed1a5eca33` (69640 B).
- ⇒ the deployed `15da5788` is the **same executable code** as the reproducible HEAD build.
  The 8-byte whole-file steps are DWARF line-table shifts from the `#ifdef CP_FAULT_PULL`
  lines added in `041435d`/`6014fe9` (which grow `cp_notary.c` but are excluded from the
  production `.text`), not code differences.

### Chain scan (forged-CONFIG / calibration corruption) — task 3
- The whole chain has **zero `CONFIG_CALIBRATION` records** (CONFIG sub-kinds: 7×RESUMED_BY_ID,
  1×REGISTRY_KEY). A pre-eefbecd binary would have restored calibration=0 from the prior
  RESUMED_BY_ID on every resume and emitted a spurious `CONFIG_CALIBRATION(50000)`. None exist
  across all 7 resume-by-id boots ⇒ **`52105fa2` exhibited the FIXED restore behavior.**
- No distance corruption: 0 records with ticks advancing while distance frozen; a steady
  50 mm/tick (50000 um/tick) throughout; final odometer 275.84165 km.
- `52105fa2` itself could not be byte-compared (overwritten on the Pi when `15da5788` was
  deployed; no surviving copy on the Mac). Its provenance is established **functionally** by
  the chain behavior above, not by sha.

### Net
- The 275 km chain, soak, and Step 4A were written by a notary (`52105fa2`) that **does**
  contain the restore fix (empirically). Those results stand.
- The Pi is now running `15da5788`, whose `.text` is **identical** to the reproducible HEAD
  build `6d845dba`. So Step 5 will run on HEAD-equivalent, host-tested (200/200), reproducible
  code, with a clean resume verified (km held at 275.842, no forged CONFIG).
- Open choice for the pinned PROD_SHA: keep `15da5788` (running, identical `.text`) or redeploy
  the exactly-reproducible HEAD build `6d845dba` (same `.text`, reproducible sha).

## Deployed for Step 5 (pinned)

New PROD_SHA deployed to the Pi (replacing the retired `52105fa2`):

| binary | sha256 | source |
|---|---|---|
| `odo-notary` | `6d845dbaad47f973773d163a171d6e675d524be42466783a92c960147aee48b2` | HEAD build (reproducible) |
| `odo-uplink` | `ed897f33ddc33c5be9fb7284e06b5a35441b77247941f9ce81b10899feb65660` | repo build (unchanged) |
| `cp-run.sh`  | `95a68c8d1a2405b55ca20cb9481547e04627c4ca4bebdfe2bc86c0eb3be7f51a` | repo HEAD |

**Reproduce `odo-notary` = `6d845dba`:**
- commit: `6c4555f` (working tree at that commit; `src/` unmodified)
- docker image: `qnx800:latest`, image ID `97d00473db9b`
- command: `scripts/build.sh build/aarch64le/odo-notary`
  (runs `docker run --platform linux/amd64 -v ~/qnx800:…:ro -v ~/.qnx:… -v repo:… qnx800:latest
  bash -c 'source ~/qnx800/qnxsdp-env.sh && make build/aarch64le/odo-notary'`)
- built twice → identical sha `6d845dba` (deterministic).

Clean resume verified after the swap: boot 26 continued, km held 275.842, 0 COUNTER_RESET,
0 CONFIG_CALIBRATION, `CHAIN OK` 5358 records.

**TODO after Step 5 (not now — would change the pinned sha):** embed the git commit in the
binary (`odo-notary --version` + the boot CONFIG record) so provenance is a `--version` call.
