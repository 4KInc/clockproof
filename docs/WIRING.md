# Wiring (Raspberry Pi 5, Clockproof rig, as built)

The bench as wired on Dec 9 2026: one Raspberry Pi 5 running the QNX 8.0 odo stack, a spinning wheel on a TT
gear motor with two Hall sensors reading it — **Hall A** the spoofable odometer "cluster feed", **Hall B** an
independent "ABS" witness — and an **SPST toggle in Hall A's signal line** that stands in for the tamper. A
Raspberry Pi Pico is on the bench as an alternate tick source for M1-pico and M9. GPIO numbers are BCM; pin
numbers are the 40-pin header's.

The two channels are the whole idea: the notary cross-checks A (what the dash would trust) against B (what it
can't reach), so cutting A while the wheel still turns is caught as `BLOCKER_SUSPECT`.

## Parts

| Part | Role |
|---|---|
| Raspberry Pi 5 | runs the odo stack on QNX 8.0 (odo-sampler / odo-notary / odo-uplink) |
| KY-003 Hall sensor (HW-477, A3144) — **A** | odometer "cluster feed" (the spoofable channel), GPIO 5 / pin 29 |
| KY-003 Hall sensor (HW-477, A3144) — **B** | independent "ABS" witness, GPIO 6 / pin 31 |
| SPST mini toggle (Taiss MTS-101, 2 lug) | the blocker: opens Hall A's signal line = the tamper under test |
| TT gear motor (~200 RPM @ 6 V) + 65 mm wheel | the turning wheel |
| 2 × neodymium disc magnets | on the wheel's outer rim, 180° apart, same pole out (2 ticks per revolution) |
| 4×AA battery pack with on/off switch | motor power **only** — never the Pi |
| Raspberry Pi Pico (RP2040, MicroPython) | alternate tick source: drives A/B in place of the Hall sensors for M1-pico and M9 |
| USB power bank | Pico power only |
| ELEGOO 400-point breadboard | motor power rails, sensor 3.3 V / GND fan-out, the blocker switch |
| 8-channel logic analyzer (optional) | A, B and the marker, measured outside the Pi |

## Pi header

Only the far end is used: 3.3 V, two tick inputs, a marker output, and ground. The 5 V pins (2, 4) are never
used — the Pi powers the 3.3 V Hall sensors, and the motor has its own battery.

| Use | Name | Pin | Pin | Name | Use |
|---:|---|:---:|:---:|---|---|
| 🟧 3.3 V → sensor VCC (both +), breadboard + rail | 3V3 | **1** | 2 | 5V | unused |
| | | … | … | | |
| 🟩 Hall A (via blocker switch) | GPIO5 | **29** | 30 | GND | ⬛ Pico GND / sensor GND |
| 🟦 Hall B (ABS witness) | GPIO6 | **31** | 32 | GPIO12 | |
| | GPIO13 | 33 | 34 | GND | ⬛ |
| 🟪 marker (every 10,000 A ticks) | GPIO26 | **37** | 38 | GPIO20 | |
| | GND | 39 | 40 | GPIO21 | |

🟧 power · 🟩 tick A (odometer) · 🟦 tick B (witness) · 🟥 blocker switch (cuts A) · 🟪 marker/analyzer · ⬛ ground.

| Signal | GPIO | Pin | Goes to | Analyzer |
|---|---|---|---|---|
| 3.3 V | | 1 | sensor VCC (both KY-003 **+**), breadboard **+** rail; also the Pico if used | |
| Hall A "cluster feed" | 5 | 29 | KY-003 A **S** → **blocker switch** → pin 29 (internal pull-up on) | CH0 (D0) |
| Hall B "ABS" | 6 | 31 | KY-003 B **S** → pin 31 (internal pull-up on) | CH1 (D1) |
| Marker | 26 | 37 | output: the sampler toggles it every 10,000 ticks of A (timing reference) | CH2 (D2) |
| GND | | 30 / 39 | sensor GND (both **−**), Pico GND | GND |

The sampler sets GPIO 5 and 6 as inputs **with the internal pull-up enabled** (`rp1_gpio_input(&g, pin, true)`),
so an open blocker switch leaves Hall A's line held HIGH — a clean "no ticks", not a floating input.

## Signal diagram

```mermaid
flowchart LR
  subgraph PI["Raspberry Pi 5 (QNX odo stack)"]
    P1["pin 1 · 3.3 V"]
    P29["pin 29 · GPIO5 · Hall A"]
    P31["pin 31 · GPIO6 · Hall B"]
    P37["pin 37 · GPIO26 · marker"]
    PG["pin 30/39 · GND"]
  end

  HA["KY-003 Hall A<br/>odometer cluster feed"]
  HB["KY-003 Hall B<br/>ABS witness"]
  SW["SPST toggle (MTS-101)<br/>ON = A ticks<br/>OFF = A cut → BLOCKER_SUSPECT"]

  subgraph WHEEL["Wheel on TT motor"]
    MAG["2 magnets · 180° apart<br/>2 ticks / revolution"]
  end

  MAG -.->|magnet passes| HA
  MAG -.->|magnet passes| HB
  HA -->|"S"| SW
  SW -->|"to pin 29"| P29
  HB -->|"S"| P31
  P1 -.->|"+ 3.3 V"| HA
  P1 -.->|"+ 3.3 V"| HB
  PG -.->|"−"| HA
  PG -.->|"−"| HB

  PICO["Pi Pico (alt. source)<br/>M1-pico / M9 only<br/>GP15→pin29, GP14→pin31"]
  PICO -.->|"one source at a time"| P29

  classDef pi fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20
  classDef a fill:#e8f5e9,stroke:#2e7d32,color:#1b5e20
  classDef b fill:#e3f2fd,stroke:#1565c0,color:#0d47a1
  classDef cut fill:#ffebee,stroke:#c62828,color:#b71c1c
  classDef gnd fill:#eceff1,stroke:#455a64,color:#263238
  class P1,P29,P31,P37 pi
  class PG gnd
  class HA a
  class HB,PICO b
  class SW cut
```

## The Hall sensors (KY-003 / HW-477)

Three pins, read with the board's text upright and pins pointing down:

| Pin | Label | Connect to |
|---|---|---|
| left | **−** (GND) | Pi GND |
| middle | **+** (VCC) | Pi 3.3 V (**never 5 V** — A3144 output must stay ≤ 3.3 V for the Pi's inputs) |
| right | **S** (signal) | Hall A → **blocker switch** → pin 29 · Hall B → pin 31 |

Idle output is HIGH; a magnet of the correct pole pulls it LOW (one tick). The A3144 is **unipolar** — only one
magnet pole triggers it, so if a sensor sees nothing, flip the magnet. The on-board LED lights whenever the
sensor sees a magnet; during an OFF trial Hall A's LED still lights (the sensor works) while its **signal** is
cut by the switch — exactly the realistic tamper.

## The blocker switch (M5 / M7)

SPST (MTS-101), 2 lugs, symmetric — either lug for either wire. It sits **only in Hall A's S line**:

```
KY-003 A  S  →  lug 1 [ TOGGLE ] lug 2  →  Pi pin 29        (VCC and GND untouched)
```

- **ON** (closed): A's ticks reach the Pi — normal running, A ≈ B.
- **OFF** (open): A's line is broken; the internal pull-up holds pin 29 HIGH, so A goes silent while B keeps
  moving → the notary signs `BLOCKER_SUSPECT` within ~2.2 s (the rule's 2 s A-silent window plus up to one B step).

On the bench the lugs were joined with alligator-clip leads (A's free S jumper ↔ lug 1, lug 2 ↔ a spare jumper
plugged into pin 29) so no clip ever touches the dense Pi header.

## The wheel

- 2 neodymium magnets on the **flat outer rim** (the band between tire and spokes), **180° apart**, **same pole
  out**, hot-glued → 2 ticks per revolution.
- Hall A and Hall B fixed **3–5 mm** from the circle the magnets sweep, aimed at the magnet face.
- At ~200 RPM the wheel gives ≈ 6–7 ticks/s on each channel, comfortably above the blocker rule's
  `blk_min_mtps` = 2000 (2 ticks/s) floor for B.
- Rig: the motor is glued to one box with the wheel overhanging the edge (spins free, touches nothing); the
  sensors are fixed to a second box at the gap. Both boxes taped down so the gap can't change.

## Motor power (separate from the Pi)

| From | To |
|---|---|
| battery pack **+** (switched) | breadboard **+** rail → motor wire 1 |
| battery pack **−** | breadboard **−** rail → motor wire 2 |

The motor runs from its **own 4×AA pack** and its ground stays **separate from the Pi** — the only coupling
between motor and Pi is the magnets (magnetic, not electrical). Keeping the grounds apart keeps the motor's
brush noise off the Pi.

## Pico (alternate tick source — M1-pico, M9)

| Pico | Pi 5 | Note |
|---|---|---|
| GP15 (pin 20) | GPIO 5, header pin 29 (in place of Hall A) | A |
| GP14 (pin 19) | GPIO 6, header pin 31 | B (optional) |
| GND (pin 18) | GND, header pin 30 | |

Both boards are 3.3 V, so they connect directly; power the Pico from USB only. The Pico and the Hall sensors
both drive GPIO 5/6, so **connect one source at a time** — Hall sensors for M1-magnet / M5 / M7, the Pico for
M1-pico / M9.

## Rules

- Every sensor's **+** goes to **3.3 V**, never 5 V: the Pi 5's pins are 3.3 V only, and the A3144's output must
  stay in range.
- The motor runs from its **own battery**, never the Pi's 5 V pins; its ground stays separate.
- Internal pull-ups are on for A and B, so an **open blocker switch = stable HIGH = clean "no ticks."**
- The blocker switch goes **only in Hall A's S line**; VCC and GND are never switched.
- **Only one tick source on GPIO 5/6 at a time** (the two Hall sensors, or the Pico).
- **Nothing conductive may touch a sensor's pins.** A magnet (nickel-plated, conductive) or the wheel bridging a
  sensor's **+** and **−** shorts 3.3 V to ground and browns out the Pi. Hold the 3–5 mm gap, mount the sensors
  rigidly so they can't be shoved into the wheel, and tape over the sensors' back pins.
- Wiring changes only with the stack stopped and the Pi powered down (`cp-run.sh stop`, then power off).

## Bring-up order (stack stopped)

1. Power the Pi. The stack does **not** auto-start after boot.
2. Start it: `sudo sh ~qnxuser/cp/cp-run.sh start <registry-host-ip> <vin>` (it continues the chain if
   `/data/cp/key` exists, else writes GENESIS).
3. Check: `cat /dev/odo/status` shows the sampler running with `missed 0`; `cp/odo-ticks -s /tmp/x.snap` shows
   both channels idle at **level 1** (HIGH) with no stray ticks.
4. Spin the wheel: A and B both tick, A ≈ B.
5. Run a milestone from the Mac in **Terminal.app** (the prompts need a real TTY):
   `cd ~/Projects/clockproof && ./.venv/bin/python tools/cp-rig.py m5` (or `m7`, `m1 magnet`, `m9`).
