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
