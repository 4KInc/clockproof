# Pico pulse generator

The Pico is the ground truth for the tick-count tests. A PIO state machine emits
exactly N pulses at F Hz, 50 % duty, so the count does not depend on Python timing.

## Flash MicroPython (once)
1. Hold **BOOTSEL** while plugging the Pico into the Mac. A drive called `RPI-RP2` appears.
2. Download the RP2040 Pico firmware (`.uf2`) from https://micropython.org/download/RPI_PICO/
   and copy it onto `RPI-RP2`. The Pico reboots into MicroPython.
3. Check: `.venv/bin/mpremote exec "import sys; print(sys.implementation)"`

## Wiring
| Pico | Pi 5 | Analyzer |
|---|---|---|
| GP15 (pin 20) | GPIO 5, header pin 29 (in place of Hall A) | CH0 |
| GP14 (pin 19) | GPIO 6, header pin 31 (optional, B) | CH1 |
| GND (pin 18) | GND, e.g. header pin 30 | GND |

Both boards are 3.3 V, so they connect directly. Power the Pico from the Mac's USB only.
Connect it **before** taking the start snapshot, never during a run.

## Use
```sh
.venv/bin/mpremote cp pico/pulsegen.py :pulsegen.py
.venv/bin/mpremote exec "import pulsegen; pulsegen.go(1000, 1250)"            # M1: 1,000 on A
.venv/bin/mpremote exec "import pulsegen; pulsegen.go(1000000, 1250, both=True)"
```
It prints `START …`, progress every 10 s, then `DONE A n=… hz=… secs=…` per channel.
Limits: 31–20,000 Hz. `pulsegen.stop()` aborts and drives both lines low.

The whole M2 gate runs from the Mac with `tools/run-m2.sh` (see the script header).

## Ratio mode: A at k times B (scaled feed, blocker, training data)

`ratio(profile)` runs both channels through a list of segments `(seconds, B rate in Hz, k)`:
B pulses at the given rate, A at k times it (k = 1 healthy, 0.8 scaled to 80 %, 0 cut,
above 1 A ahead of B, up to 4). B rate 0 means parked: both lines stay low.

```sh
.venv/bin/mpremote cp pico/pulsegen.py :pulsegen.py
.venv/bin/mpremote exec "import pulsegen as p; p.ratio(p.scaled(0.8, hz=1000, before=10, during=20, after=10))"
.venv/bin/mpremote exec "import pulsegen as p; p.ratio(p.blocker(hz=1000))"   # A cut for 20 s
.venv/bin/mpremote exec "import pulsegen as p; p.ratio([(10, 500, 1), (10, 1250, 0.9), (5, 0, 0), (10, 800, 1)])"
```

Before starting it prints the plan, one line per segment with the exact pulse counts
(`n_b = round(secs x rate)`, `n_a = round(k x n_b)`) and where the segment starts in each
channel's count (`b0`, `a0`); then `START`, a `SEG` line as each channel finishes each
segment, and `DONE` with the totals. Every chain record stores both tick counts, so a
detection delay can be read from the chain: (B ticks at the `SCALED_FEED` record − `b0` of
the scaled segment) / B rate. No clock matching between the Pico and the Pi is needed.

How it keeps A and B exact and in step: one PIO program per channel takes segments from
its FIFO (pulse count, half-period, pulse or stay low), so segments run back to back; each
segment is split into two parts with adjacent half-periods so its length matches the plan;
both state machines are enabled in the same clock cycle. In a cycle-accurate simulation of
the program (`tools/test_pulsegen.py`) every count is exact and every segment ends within
1 cycle (80 ns at 12.5 MHz) of plan on both channels. (At the fastest half-period,
D = 0, a segment can end 2 cycles off: nothing is left to shorten.)

Not yet run on a Pico. The MicroPython details to confirm on the board: the `irq(rel(0))`
instruction with a hard `sm.irq` handler, `mov(pins, osr)` with `out_base`, and enabling
both state machines with one write to PIO1's `CTRL` register. Segments must be at least
0.05 s; rates 1 to 20,000 Hz on either channel.
