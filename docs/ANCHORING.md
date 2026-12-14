# Anchoring: catching a restored older history

## The gap a signed chain leaves

Every Clockproof record is signed and points at the one before it, so nobody can
edit, delete or reorder a record without the verifier noticing. That proves the
history was not *changed*. It does not prove the history is the *latest* one.

Take a copy of the memory card at 50,000 km, drive to 100,000 km, put the copy
back. The car now holds a chain that ends at 50,000 km and passes every check:
every signature is genuine, because the car really signed it, just earlier.

## The anchor

Something outside the car has to remember how far it has already seen the
chain. Clockproof uses a mileage registry for this: the kind of service the EU's
provisionally agreed roadworthiness rules would have manufacturers of connected
vehicles report to "at regular intervals".

1. **Enrollment** (`tools/cp-registry.py enroll`). The first record of a version-2
   chain names the device ID and the device's public key. The registry stores
   that pair the first time it sees the device: *trust on first enroll*. From then
   on, a chain for this device signed by any other key is rejected (`UNKNOWN_KEY`).
   Replacing a key is an explicit, logged operator action (`--replace`). Trust on
   first enroll means the registry must enroll the car while it is known to be
   genuine (at the factory or first registration); an attacker who enrolls first
   owns the identity.
2. **Uplink** (`odo-uplink`, user `cpuplink`). Every interval it asks the registry
   which record it has anchored, then sends every record after that. It reads only
   `/dev/odo/chain`; it cannot read the key or anything under `/data`. If the
   registry is unreachable it keeps trying, and because it asks where the registry
   stands each time, nothing is skipped when the link comes back. The demo uses
   30 s (10 s in the scripted demo); in production the interval is the regulator's.
3. **Registry checks** (`cp-registry.py serve`). Per device it keeps the highest
   anchored record (seq, boot, km of A and B, hash) and the hash of every record it
   has accepted. Each upload is verified (signatures with the enrolled key, links
   from the anchored hash, every chain rule) and classified:

   | Result | Meaning | Anchor moves? |
   |---|---|---|
   | `OK` | continues from the anchor | yes, to the new head |
   | `ROLLBACK` | head record number or km lower than the anchored head | no; device flagged |
   | `FORK` | a record differs from one already anchored, or the new records do not chain from the anchor | no; device flagged |
   | `UNKNOWN_KEY` | signed by a key not enrolled for this device | no; device flagged |
   | `INVALID` | a signature or chain rule fails | no |
   | `RESEND` | the upload starts after the anchor (records missing) | no |
   | `STALE` | (status only) no upload for longer than the window | reported, not fatal |

   Every decision is logged (`cp-registry.py log`).
4. **Acknowledgement in the chain.** On an `OK` that anchors new records, the
   uplink asks the notary (`DCMD_ODO_ANCHOR`, accepted only from `cpuplink`) to sign
   an `ANCHORED` record with the anchored seq and the registry's receive time *as
   the registry reported it*. That record is the car's own note of the
   acknowledgement. The registry's database is what counts: the certificate and
   the registry never trust `ANCHORED` records to decide anything.

## What a restored copy looks like to the registry

- **Right after the restore** the car's head is behind the anchor: `ROLLBACK`.
- **If the restored car keeps running** it writes new records with record numbers
  the registry has already anchored, or past them, that do not chain from the
  anchored record: `FORK`. Two histories now exist for one car, and the registry
  holds the one it saw first.

Either way the anchor does not move and the device is flagged. A buyer's
certificate (`tools/cp-certificate.py`) for either copy says so.

## Demo

`tools/demo-rollback.sh` does the whole sequence against the Pi and logs it to
`results/a5-rollback.txt`:

1. Car running and reporting; registry `OK`.
2. Car stopped; a copy of `/data/cp` taken (`cp -a`), as a card image would be.
3. Car drives on; the registry anchors further records.
4. Car stopped; old copy put back; Pi rebooted.
5. Restored car boots and reports: `ROLLBACK`. Certificate:
   `results/a5-certificate-rollback.html`.
6. Restored car keeps writing past the anchored record number: `FORK`.
   Certificate: `results/a5-certificate-fork.html`.

Recorded run (2026-12-06, `results/a5-rollback.txt`): the registry anchored
seq 104, the restored copy rebooted at seq 83 and was flagged `ROLLBACK`; after 40
more checkpoints it reached seq 105 and was flagged `FORK`. No sensors were wired
yet, so every record reads 0.000 km and the rollback was caught by record number
alone; checkpoints were forced with `odo-ctl checkpoint`. The run will be
repeated with the Pico driving the wheel so the km drop shows as well.

The script restores a copy of the notary's directory rather than rewriting the
whole card. For the chain it is the same attack (key, chain and head files all go
back to the copy) and it takes seconds. The card-image version, for milestone
M10: image the card on the Mac (`dd`), put it back in the Pi, drive on, write the
image back, boot. Steps 5 and 6 are identical.

## Limits (A6)

- **Between uploads a rollback is undetectable.** The registry sees a restore at
  the car's next report, not before. With the demo's 30 s that is 30 s; with a
  regulator's interval it is that interval.
- **A car that stops reporting is only `STALE`.** Restoring a copy and then cutting
  the uplink leaves the registry with nothing to compare. The registry reports the
  silence; under a reporting obligation, silence is itself the signal.
- **Offline, nothing on this board can tell an old copy from the latest one.** A
  hardware monotonic counter would: a TPM NV counter or eMMC RPMB write counter
  that the notary increments with each checkpoint and signs into the record, so a
  restored copy carries a lower counter than the chip. The Raspberry Pi 5 has
  neither, so the registry is the only anchor here.
- **A stolen key defeats the device side.** With the key, an attacker can sign a
  fresh continuation. The registry still refuses anything that does not continue
  from its anchor, so the history up to the last report stays fixed, but readings
  after it can be forged. Production keeps the key in a secure element (HSM, SHE,
  TPM); on this demonstrator it is a file readable only by `cpnotary` (see
  `results/d2-write-paths.txt`).
- **Trust on first enroll** is only as good as the moment of enrollment.

## Uplink retry and planned backoff

The uplink re-sends the head every interval (10 s in production). The registry
classifies **every** upload, so while a rolled-back or forked card keeps
reporting, each retry is logged as its own refused upload: the head statement's
`rollback_count`/`fork_count` are refused-upload counts, not attack counts. In
the Dec 2026 rig run, one staged rollback and one staged fork produced 74 and
20 refused uploads for this reason (`results/rig/step5-rollback-fork-20261213-115918/`).

**Planned (not in this hackathon build): exponential backoff after a refusal**,
contained to `odo-uplink` (no notary change). After a `ROLLBACK`/`FORK` reply,
the uplink waits 10 s, doubling to a 600 s (10 min) cap, and resets to the base
interval on the next `OK`; a transient (registry unreachable) keeps the base
interval. The pure helper is one function:

```c
/* prev = last backoff (0 if the last upload was not refused) */
unsigned uplink_backoff(unsigned prev){ unsigned n = prev ? prev*2 : 10; return n>600?600:n; }
```

`upload_once` returns OK / refused (ROLLBACK·FORK) / transient; the main loop
sets `backoff = refused ? uplink_backoff(backoff) : 0` and sleeps
`backoff ? backoff : interval`. Deploying it rebuilds and re-pins `odo-uplink`.
