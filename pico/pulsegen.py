"""Clockproof ground-truth pulse generator for a Raspberry Pi Pico (RP2040), MicroPython.

A PIO state machine emits exactly N pulses at F Hz, 50 % duty, on GP15 (channel A)
and optionally GP14 (channel B), then reports DONE. The pulse count is a hardware
loop counter in the PIO, so Python timing can't add or drop a pulse.

Use from the Mac (see pico/README.md):
    mpremote cp pico/pulsegen.py :pulsegen.py
    mpremote exec "import pulsegen; pulsegen.go(1000, 1250)"
    mpremote exec "import pulsegen; pulsegen.go(1000000, 1250, both=True)"

Ratio mode (B3): A runs at k times B through a profile of segments, for the
scaled-feed tests (M9), the ratio-model recordings (B2) and, with k = 0, a cut
feed (blocker). See ratio() below. The planning is plain Python and is tested on
the Mac (tools/test_pulsegen.py); only go(), ratio() and stop() need the Pico.

Lines idle LOW between runs. The Pi has its pull-up on, so connect the Pico
before starting the sampler snapshot, never during a run.
"""
import time

try:
    import rp2
    from machine import Pin
    import machine
except ImportError:  # CPython on the Mac: planning only
    rp2 = Pin = machine = None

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
if rp2:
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
    for idx, pin in ((0, PIN_A), (1, PIN_B), (RATIO_SM_A, PIN_A), (RATIO_SM_B, PIN_B)):
        sm = rp2.StateMachine(idx)
        sm.active(0)
        Pin(pin, Pin.OUT, value=0)
    print("STOPPED")


def check(seconds=1, hz=1000):
    """Short self-test: a few pulses you can see on an LED or the analyzer."""
    go(max(1, int(seconds * hz)), max(MIN_HZ, hz))


# ---- ratio mode (B3) ----------------------------------------------------------------
#
# One PIO program per channel takes segments from its TX FIFO, three words each:
#   N-1 (pulses), D (half-period delay), L (1 = pulse, 0 = stay low for the same time).
# Per pulse: mov pins,osr (1) + mov y,isr (1) + D+1 loop, then mov pins,null (1) +
# mov y,isr (1) + D+1 loop + jmp x-- (1)  =  2*D + 7 cycles.
# Per segment, outside the pulses: pull, mov, pull, mov, pull, irq = SEG_OVERHEAD cycles.
# The TX FIFO is joined (8 words, so the next part is always queued); that disables the
# RX FIFO, so a part's end is signalled with irq, counted by a hard interrupt handler.
# Python keeps the FIFO fed, so parts run back to back. A and B are enabled in the same
# cycle through PIO1's CTRL register.
#
# Each profile segment lasts T cycles on both channels. A channel emits n pulses in it;
# integer D alone would make the segment up to n cycles too long or short and A and B
# would drift apart, so the segment is split into n1 pulses at D and n2 at D + 1, with
# n1 * (2D+7) + n2 * (2D+9) + overhead as close to T as possible. In the Mac test's
# simulation of this program, every segment ends within 1 cycle (80 ns) of plan on
# both channels; not yet measured on a Pico. The planner alone, swept over 50,000
# random segments, is within 1 cycle except at the fastest width (D = 0): 2 cases,
# 2 cycles off.

RATIO_SM_A, RATIO_SM_B = 4, 5          # PIO1 state machines 0 and 1
PIO1_CTRL_SET = 0x50300000 + 0x2000    # RP2040 PIO1 CTRL, atomic set alias
SEG_OVERHEAD = 6
CYCLES_FIXED = 7
MAX_K = 4.0
MIN_SEG_S = 0.05                       # keeps the FIFO ahead of the state machine
IDLE_HZ = 1000                         # timing unit for silent segments with hz_b = 0
CLK_DIV = 10                           # state-machine clock = system clock / 10 (12.5 MHz)

if rp2:
    @rp2.asm_pio(out_init=rp2.PIO.OUT_LOW, fifo_join=rp2.PIO.JOIN_TX)
    def _ratio():
        wrap_target()
        pull(block)
        mov(x, osr)
        pull(block)
        mov(isr, osr)
        pull(block)
        label("pulse")
        mov(pins, osr)
        mov(y, isr)
        label("hi")
        jmp(y_dec, "hi")
        mov(pins, null)
        mov(y, isr)
        label("lo")
        jmp(y_dec, "lo")
        jmp(x_dec, "pulse")
        irq(rel(0))
        wrap()


_done = [0, 0]


def _irq_a(sm):
    _done[0] += 1


def _irq_b(sm):
    _done[1] += 1


def _split(n, cycles, level):
    """n pulses (or silent units) filling `cycles` -> [(count, D, level)], 1 or 2 parts.

    Each part costs SEG_OVERHEAD cycles besides its pulses (count * (2D + CYCLES_FIXED)),
    so a one-part plan and a two-part plan have different budgets. Candidates: one
    part at the widest D that fits; for the two widest D, two parts of width D and
    D + 1, and two parts of the same width D (when only the second overhead is
    missing); the plan whose exact total is closest to `cycles` wins (fewer parts on a tie).
    """
    if n < 1:
        raise ValueError("a channel segment needs at least one pulse or silent unit")

    def total(parts):
        return sum(k * (2 * d + CYCLES_FIXED) + SEG_OVERHEAD for k, d, _ in parts)

    top = ((cycles - SEG_OVERHEAD) // n - CYCLES_FIXED) // 2
    if top < 0:
        raise ValueError("too fast: %d pulses in %d cycles" % (n, cycles))
    cands = [[(n, top, level)]]
    avail = cycles - 2 * SEG_OVERHEAD
    for d in (top, top - 1):
        if d < 0 or n < 2:
            continue
        cands.append([(n - 1, d, level), (1, d, level)])   # same width: only the overhead is added
        n2 = (avail - n * (2 * d + CYCLES_FIXED) + 1) // 2
        if 0 < n2 < n:
            cands.append([(n - n2, d, level), (n2, d + 1, level)])
    return min(cands, key=lambda p: (abs(total(p) - cycles), len(p)))


def plan(profile, clk):
    """Profile [(secs, hz_b, k), ...] and state-machine clock -> list of segment dicts.

    hz_b is B's pulse rate in the segment (0 = car parked: both lines silent);
    k is A's pulses per B pulse (1 = healthy, 0.8 = scaled to 80 %, 0 = A cut).
    Counts are exact integers: n_b = round(secs * hz_b), n_a = round(k * n_b).
    Each dict: i, secs, hz_b, k, n_a, n_b, a0, b0 (cumulative counts at the segment's
    start), cycles, parts_a, parts_b, hz_a_real, hz_b_real.
    """
    segs, t_cum, a0, b0, start = [], 0.0, 0, 0, 0
    for i, item in enumerate(profile):
        secs, hz_b, k = float(item[0]), float(item[1]), float(item[2])
        if secs < MIN_SEG_S:
            raise ValueError("segment %d: at least %.2f s" % (i, MIN_SEG_S))
        if hz_b < 0 or hz_b > MAX_HZ or (0 < hz_b < 1):
            raise ValueError("segment %d: hz_b 0 or 1..%d" % (i, MAX_HZ))
        if not (0 <= k <= MAX_K) or k * hz_b > MAX_HZ:
            raise ValueError("segment %d: 0 <= k <= %g and k * hz_b <= %d" % (i, MAX_K, MAX_HZ))
        t_cum += secs
        end = int(round(t_cum * clk))
        cycles = end - start
        start = end
        n_b = int(round(secs * hz_b))
        n_a = int(round(k * n_b))
        idle = max(1, int(round(secs * IDLE_HZ)))
        parts_b = _split(n_b, cycles, 1) if n_b else _split(idle, cycles, 0)
        parts_a = _split(n_a, cycles, 1) if n_a else _split(n_b or idle, cycles, 0)
        segs.append({"i": i, "secs": secs, "hz_b": hz_b, "k": k, "n_a": n_a, "n_b": n_b,
                     "a0": a0, "b0": b0, "cycles": cycles, "parts_a": parts_a, "parts_b": parts_b,
                     "hz_a_real": n_a * clk / cycles, "hz_b_real": n_b * clk / cycles})
        a0 += n_a
        b0 += n_b
    return segs


def words(parts_list):
    """[(count, D, level), ...] -> FIFO words for the PIO program."""
    out = []
    for count, d, level in parts_list:
        out += [count - 1, d, level]
    return out


def plan_lines(segs):
    out = ["PLAN seg secs hz_b k n_b n_a b0 a0 hz_b_real hz_a_real"]
    for g in segs:
        out.append("PLAN %d %.3f %g %g %d %d %d %d %.3f %.3f" % (
            g["i"], g["secs"], g["hz_b"], g["k"], g["n_b"], g["n_a"], g["b0"], g["a0"], g["hz_b_real"], g["hz_a_real"]))
    out.append("PLAN total n_b=%d n_a=%d secs=%.3f" % (sum(g["n_b"] for g in segs), sum(g["n_a"] for g in segs),
                                                     sum(g["secs"] for g in segs)))
    return out


def scaled(k, hz=1000, before=10, during=20, after=10):
    """Profile: healthy, then A at k times B, then healthy again."""
    return [(before, hz, 1), (during, hz, k), (after, hz, 1)]


def blocker(hz=1000, before=10, during=20, after=10):
    """Profile: A cut (k = 0) while B keeps going, as the blocker switch does."""
    return scaled(0, hz, before, during, after)


def ratio(profile):
    """Run a profile on the Pico: A on GP15, B on GP14, A = k x B per segment.

    Prints the PLAN (exact counts per segment and where each starts in B's count),
    START, one SEG line as each channel finishes each segment, then DONE with totals.
    """
    clk = machine.freq() // CLK_DIV
    segs = plan(profile, clk)
    for line in plan_lines(segs):
        print(line)
    q = {}
    _done[0] = _done[1] = 0
    for name, idx, pin, key, slot, handler in (("A", RATIO_SM_A, PIN_A, "parts_a", 0, _irq_a),
                                                ("B", RATIO_SM_B, PIN_B, "parts_b", 1, _irq_b)):
        sm = rp2.StateMachine(idx, _ratio, freq=clk, out_base=Pin(pin))
        sm.active(0)
        sm.restart()
        sm.irq(handler, hard=True)
        w, owner = [], []
        for g in segs:
            w += words(g[key])
            owner += [g["i"]] * len(g[key])
        q[name] = {"sm": sm, "w": w, "pos": 0, "owner": owner, "done": 0, "slot": slot}
        while sm.tx_fifo() < 8 and q[name]["pos"] < len(w):
            sm.put(w[q[name]["pos"]])
            q[name]["pos"] += 1
    t0 = time.ticks_ms()
    machine.mem32[PIO1_CTRL_SET] = 0x303   # enable SM0 and SM1 of PIO1 and restart their clock dividers together
    print("START clk=%d segments=%d" % (clk, len(segs)))
    try:
        while any(c["done"] < len(c["owner"]) for c in q.values()):
            for name, c in q.items():
                sm = c["sm"]
                while sm.tx_fifo() < 8 and c["pos"] < len(c["w"]):
                    sm.put(c["w"][c["pos"]])
                    c["pos"] += 1
                while c["done"] < _done[c["slot"]]:
                    seg = c["owner"][c["done"]]
                    c["done"] += 1
                    if c["done"] == len(c["owner"]) or c["owner"][c["done"]] != seg:
                        print("SEG %s %d ms=%d" % (name, seg, time.ticks_diff(time.ticks_ms(), t0)))
            time.sleep_ms(2)
    except KeyboardInterrupt:
        stop()
        raise
    for c in q.values():
        c["sm"].active(0)
        c["sm"].irq(None)
    print("DONE A n=%d B n=%d secs=%.3f" % (sum(g["n_a"] for g in segs), sum(g["n_b"] for g in segs),
                                          time.ticks_diff(time.ticks_ms(), t0) / 1000))
