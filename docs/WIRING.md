# Wiring (Raspberry Pi 5, Clockproof rig, as built)

The bench as wired on Dec 10 2026: one Raspberry Pi 5 running the QNX 8.0 odo stack, a spinning wheel on a TT
gear motor with two Hall sensors reading it — **Hall A** the spoofable odometer "cluster feed", **Hall B** an
independent "ABS" witness — an **SPST toggle in Hall A's signal line** (the tamper), and an **MPU-6050 IMU** on
I2C that tells "the wheel is turning" from vibration. A Raspberry Pi Pico is on the bench as an alternate tick
source for M1-pico and M9. GPIO numbers are BCM; pin numbers are the 40-pin header's.

Two things are the whole idea: the notary cross-checks A (what the dash would trust) against B (what it can't
reach), so cutting A while the wheel turns is caught as `BLOCKER_SUSPECT{1}`; and if **both** feeds are cut, the
IMU still feels the motor, so that is caught as `BLOCKER_SUSPECT{2}`.

## Power map — read this first

The Pi 5 has only **two 3.3 V pins** (1 and 17) and **both are used**, one per Hall sensor. There are **two
separate breadboards**, and they must never be confused:

- **Motor breadboard** — the 4×AA pack (~**6 V**) feeds its rails, which drive the TT motor. **Never put a
  3.3 V device (sensor, MPU, Pico) on it** — its `+` rail is 6 V and would destroy the part and back-feed the
  Pi. Its ground is **separate** from the Pi; the only motor↔Pi coupling is the magnets (magnetic, not
  electrical).
- **Spare breadboard = a 3.3 V/GND bus.** Pi **pin 17 → its `+` rail**, a free Pi **GND pin → its `−` rail**.
  Hall A's VCC and the MPU's VCC both tap the `+` rail; the MPU's GND/AD0 tap the `−` rail.

| 3.3 V consumer | Source |
|---|---|
| Hall **B** VCC | Pi **pin 1** (direct) |
| Hall **A** VCC | spare-breadboard **+ rail** (fed from Pi **pin 17**) |
| MPU-6050 VCC | spare-breadboard **+ rail** |
| Hall B GND | Pi **pin 9** |
| Hall A GND | a Pi GND pin |
| MPU GND + AD0 | spare-breadboard **− rail** (fed from a free Pi GND pin) |

## Parts

| Part | Role |
|---|---|
| Raspberry Pi 5 | runs the odo stack on QNX 8.0 (odo-sampler / odo-notary / odo-uplink) |
| KY-003 Hall sensor (HW-477, A3144) — **A** | odometer "cluster feed" (spoofable), signal on GPIO 5 / pin 29 |
| KY-003 Hall sensor (HW-477, A3144) — **B** | independent "ABS" witness, signal on GPIO 6 / pin 31 |
| SPST mini toggle (Taiss MTS-101) ×1–2 | blocker: opens Hall A's signal (M5/M7); a second on B cuts both feeds (M6) |
| MPU-6050 (GY-521) IMU | "wheel is turning" from vibration; I2C1, address 0x68 |
| TT gear motor (~200 RPM @ 6 V) + 65 mm wheel + 2 neodymium magnets | the turning wheel, 2 ticks/rev |
| 4×AA battery pack with switch | motor power **only** (on its own breadboard) |
| Raspberry Pi Pico (RP2040) | alternate tick source for M1-pico / M9 |
| 2 × breadboard | one for motor power (6 V), one as the 3.3 V/GND bus for Hall A + the MPU |

## Pi header — pins used

| Signal | GPIO | Pin | Goes to |
|---|---|---|---|
| 3.3 V | | **1** | Hall **B** VCC (direct) |
| SDA | 2 | **3** | MPU-6050 SDA |
| SCL | 3 | **5** | MPU-6050 SCL |
| GND | | **9** | Hall **B** GND |
| 3.3 V | | **17** | spare-breadboard **+ rail** → Hall **A** VCC + MPU VCC |
| Hall A "cluster feed" | 5 | **29** | KY-003 A **S** → **blocker switch** → pin 29 (internal pull-up on) |
| Hall B "ABS" | 6 | **31** | KY-003 B **S** → pin 31 (internal pull-up on; a second toggle here for M6) |
| Marker | 26 | **37** | output: sampler toggles it every 10,000 ticks of A (timing ref) |
| GND (various) | | 6/14/20/… | spare-breadboard **− rail**; Hall A GND; Pico GND |

The sampler sets GPIO 5 and 6 as inputs **with the internal pull-up enabled**, so an open toggle leaves that
line held HIGH — a clean "no ticks", not a floating input.

## Signal diagram

```mermaid
flowchart LR
  subgraph PI["Raspberry Pi 5 (QNX odo stack)"]
    P1["pin 1 · 3.3 V"]
    P17["pin 17 · 3.3 V"]
    P3["pin 3 · GPIO2 SDA"]
    P5["pin 5 · GPIO3 SCL"]
    P29["pin 29 · GPIO5 · Hall A"]
    P31["pin 31 · GPIO6 · Hall B"]
    PG["GND pins (9, 6/14…)"]
  end

  subgraph BUS["Spare breadboard · 3.3 V bus"]
    PR["+ rail (3.3 V, from pin 17)"]
    NR["- rail (GND)"]
  end

  HA["KY-003 Hall A<br/>cluster feed"]
  HB["KY-003 Hall B<br/>ABS witness"]
  SWA["toggle A (ON/OFF)"]
  SWB["toggle B (M6)"]
  MPU["MPU-6050<br/>0x68 · I2C1"]
  subgraph WHEEL["Wheel on TT motor"]
    MAG["2 magnets · 2 ticks/rev"]
  end

  P17 --> PR
  PG --> NR
  PR -->|3.3 V| HA
  PR -->|3.3 V| MPU
  NR --> MPU
  P1 -->|3.3 V| HB
  PG -->|GND| HB
  MAG -.->|magnet| HA
  MAG -.->|magnet| HB
  MAG -.->|vibration| MPU
  HA -->|S| SWA --> P29
  HB -->|S| SWB --> P31
  P3 -->|SDA| MPU
  P5 -->|SCL| MPU

  classDef pi fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20
  classDef bus fill:#fff3e0,stroke:#e65100,color:#bf360c
  classDef cut fill:#ffebee,stroke:#c62828,color:#b71c1c
  classDef i2c fill:#e3f2fd,stroke:#1565c0,color:#0d47a1
  class P1,P17,P3,P5,P29,P31,PG pi
  class PR,NR bus
  class SWA,SWB cut
  class MPU i2c
```

## The Hall sensors (KY-003 / HW-477)

Three pins, by the printed symbols (not left/right): **+** = VCC (the **middle** pin), **S** = signal, **−** = GND.

| Pin | Connect to |
|---|---|
| **+** (middle) | 3.3 V — Hall B to Pi pin 1; Hall A to the spare-breadboard + rail. **Never 5 V.** |
| **S** | Hall A → blocker toggle → pin 29 · Hall B → (toggle for M6) → pin 31 |
| **−** | a Pi GND |

Idle output is HIGH; a magnet of the correct pole pulls it LOW (one tick). The A3144 is **unipolar** — flip the
magnet if a sensor sees nothing. The on-board LED lights on a magnet even while the switch cuts the signal.

## The blocker switches (M5 / M7 / M6)

SPST (MTS-101), symmetric lugs, in a sensor's **S** line only (VCC/GND untouched), joined with alligator clips
so nothing touches the Pi header:

```
KY-003 S  →  lug 1 [ TOGGLE ] lug 2  →  Pi signal pin
```

- **A toggle** (pin 29): ON = A ticks; OFF = A cut → internal pull-up holds pin 29 HIGH → `BLOCKER_SUSPECT{1}`
  (A silent while B still moves) within ~2.2 s. Used for M5 and M7.
- **B toggle** (pin 31), added for M6: flip **both** off with the motor running → A and B both silent while the
  IMU still feels the motor → `BLOCKER_SUSPECT{2}` within ~5 s. Motor off → P(moving) low → no false alarm.

## The MPU-6050 IMU (M6)

GY-521 board on the Pi's I2C bus 1. It must be **taped firmly to the rig** (the motor's box) so it feels the
motor's vibration — the IMU senses vibration, not steady motion.

| MPU pin | → |
|---|---|
| VCC | spare-breadboard **+ rail** (3.3 V, from pin 17) |
| GND | spare-breadboard **− rail** |
| AD0 | **− rail** (ties low → address **0x68**) |
| SDA | Pi **pin 3** (GPIO2) |
| SCL | Pi **pin 5** (GPIO3) |
| XDA, XCL, INT | unused |

Check: `~qnxuser/cp/odo-imu probe` → `WHO_AM_I 0x68 at 0x68 on /dev/i2c1`, ~200 Hz, FIFO resets 0 (qnxuser is in
group `i2c`). The notary's IMU thread classifies 1 s windows into P(moving); the model is built in from
`include/cp_motion_model_gen.h` (trained by `tools/train_motion.py` on `odo-imu record` CSVs).

## The wheel and motor power

- 2 neodymium magnets on the flat outer rim, **180° apart**, same pole out → 2 ticks/rev. Hall A and B fixed
  **3–5 mm** from the magnet circle. ~200 RPM → ≈ 6–7 ticks/s per channel.
- Motor runs from its **own 4×AA pack via its own breadboard** (~6 V). Battery `+` (switched) → that board's `+`
  rail → motor; battery `−` → `−` rail → motor. Its ground stays **separate from the Pi**.

## Pico (alternate tick source — M1-pico, M9)

| Pico | Pi 5 | Note |
|---|---|---|
| GP15 (pin 20) | GPIO 5, pin 29 (in place of Hall A) | A |
| GP14 (pin 19) | GPIO 6, pin 31 | B (optional) |
| GND (pin 18) | GND, pin 30 | |

3.3 V, direct; power the Pico from USB only. The Pico and the Hall sensors both drive GPIO 5/6 — **connect one
source at a time** (Hall sensors for M1-magnet / M5 / M7 / M6, the Pico for M1-pico / M9).

## Rules

- Every sensor/MPU **+** goes to **3.3 V**, never 5 V (the Pi 5's pins are 3.3 V only).
- **The motor breadboard is 6 V** — never put a 3.3 V device on it; its ground stays separate from the Pi.
- The Pi's two 3.3 V pins (1, 17) are both used by the Hall sensors; extra 3.3 V devices share the **spare
  breadboard 3.3 V bus** fed from pin 17.
- Internal pull-ups are on for A and B, so an **open toggle = stable HIGH = clean "no ticks."**
- A toggle goes **only in a sensor's S line**; VCC and GND are never switched.
- **Only one tick source on GPIO 5/6 at a time** (the two Hall sensors, or the Pico).
- **Nothing conductive may touch a sensor's pins** — a magnet or the wheel bridging **+** and **−** shorts 3.3 V
  and browns out the Pi. Hold the 3–5 mm gap; mount rigidly; tape the back pins.
- Wiring changes only with the stack stopped and the Pi powered **off at the strip switch** (`shutdown` reboots
  the Pi 5 rather than halting it).

## Bring-up order (stack stopped)

1. Power the Pi. The stack does **not** auto-start after boot.
2. Start it: `sudo sh ~qnxuser/cp/cp-run.sh start <registry-host-ip> <vin>` (add `NOTARY_ARGS="-I none"` to run
   without the IMU, e.g. while recording training data so `odo-imu` has the I2C bus to itself).
3. Check: `cat /dev/odo/status` shows the sampler running `missed 0`, and `imu: ok` with the model loaded;
   `cp/odo-ticks -s /tmp/x.snap` shows both channels idle at **level 1**.
4. Spin the wheel: A and B both tick, A ≈ B. With the motor on, `motion_q15` climbs to ~0.97–1.0.
5. Run a milestone from the Mac in **Terminal.app**: `tools/cp-rig.py m5` / `m7` / `m1 magnet` / `m9`.
