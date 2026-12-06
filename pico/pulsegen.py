"""Clockproof ground-truth pulse generator for a Raspberry Pi Pico (RP2040), MicroPython.

A PIO state machine emits exactly N pulses at F Hz, 50 % duty, on GP15 (channel A)
and optionally GP14 (channel B), then reports DONE. The pulse count is a hardware
loop counter in the PIO, so Python timing can't add or drop a pulse.

Use from the Mac (see pico/README.md):
    mpremote cp pico/pulsegen.py :pulsegen.py
    mpremote exec "import pulsegen; pulsegen.go(1000, 1250)"
    mpremote exec "import pulsegen; pulsegen.go(1000000, 1250, both=True)"

Lines idle LOW between runs. The Pi has its pull-up on, so connect the Pico
before starting the sampler snapshot, never during a run.
"""
import time

import rp2
from machine import Pin

PIN_A = 15
PIN_B = 14
CYCLES_PER_PULSE = 64  # PIO cycles per pulse period (32 high + 32 low)
MIN_HZ = 31     # PIO clock divider limit: 125 MHz / 65536 = 1907 Hz = 29.8 pulses/s at 64 cycles
MAX_HZ = 20000


# Pulse loop, X = N - 1 pulses left:
#   high: set(1) + 31 delay            = 32 cycles
#   low:  set(0) + 30 delay + jmp(1)   = 32 cycles
# jmp(x_dec) loops while X != 0 before decrementing, so X = N-1 gives exactly N pulses.
# After the loop, push the (empty) ISR to tell Python we're done, then wrap
# to pull(block) and wait for the next run with the line low.
@rp2.asm_pio(set_init=rp2.PIO.OUT_LOW)
def _pulses():
    pull(block)
    mov(x, osr)
    label("loop")
    set(pins, 1)[31]
    set(pins, 0)[30]
    jmp(x_dec, "loop")
    push(noblock)


_sm = {}


def _machine(idx, pin, hz):
    sm = rp2.StateMachine(idx, _pulses, freq=hz * CYCLES_PER_PULSE, set_base=Pin(pin))
    sm.active(0)
    sm.restart()
    while sm.rx_fifo():
        sm.get()
    return sm


def go(n, hz=1250, both=False, n_b=None, hz_b=None):
    """Emit n pulses at hz on GP15; with both=True also on GP14 (n_b/hz_b override B).

    Blocks until every channel is done and prints one line per channel:
        DONE A n=<n> hz=<hz> secs=<elapsed>
    """
    if n < 1 or not (MIN_HZ <= hz <= MAX_HZ):
        raise ValueError("n >= 1 and %d <= hz <= %d" % (MIN_HZ, MAX_HZ))
    runs = [("A", 0, PIN_A, n, hz)]
    if both or n_b is not None or hz_b is not None:
        nb, hb = (n_b or n), (hz_b or hz)
        if nb < 1 or not (MIN_HZ <= hb <= MAX_HZ):
            raise ValueError("bad n_b / hz_b")
        runs.append(("B", 1, PIN_B, nb, hb))

    sms = []
    for name, idx, pin, cnt, f in runs:
        sm = _machine(idx, pin, f)
        sm.put(cnt - 1)
        sms.append((name, sm, cnt, f))
    t0 = time.ticks_ms()
    for _, sm, _, _ in sms:  # start back to back; B may lag A by a few microseconds
        sm.active(1)
    print("START n=%d hz=%d%s" % (n, hz, " +B" if len(sms) > 1 else ""))

    pending = {name for name, _, _, _ in sms}
    last_report = t0
    try:
        _wait(sms, pending, t0, last_report)
    except KeyboardInterrupt:
        stop()
        raise
    for _, sm, _, _ in sms:
        sm.active(0)


def _wait(sms, pending, t0, last_report):
    while pending:
        for name, sm, cnt, f in sms:
            if name in pending and sm.rx_fifo():
                sm.get()
                pending.discard(name)
                print("DONE %s n=%d hz=%d secs=%.3f" % (name, cnt, f, time.ticks_diff(time.ticks_ms(), t0) / 1000))
        now = time.ticks_ms()
        if pending and time.ticks_diff(now, last_report) >= 10000:
            last_report = now
            print("... %d s" % (time.ticks_diff(now, t0) // 1000))
        time.sleep_ms(5)


def stop():
    """Abort a run (Ctrl-C first if go() is blocking) and drive both lines low."""
    for idx, pin in ((0, PIN_A), (1, PIN_B)):
        sm = rp2.StateMachine(idx)
        sm.active(0)
        Pin(pin, Pin.OUT, value=0)
    print("STOPPED")


def check(seconds=1, hz=1000):
    """Short self-test: a few pulses you can see on an LED or the analyzer."""
    go(max(1, int(seconds * hz)), max(MIN_HZ, hz))
