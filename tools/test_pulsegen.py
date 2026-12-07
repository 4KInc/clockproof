#!/usr/bin/env python3
"""Tests for the Pico ratio mode (pico/pulsegen.py), run on the Mac.

The planner is plain Python. The PIO program cannot run here, so _PIO below is a
cycle-accurate interpreter of the same 13 instructions (kept in step with _ratio in
pulsegen.py): it checks that the FIFO words the planner produces give exactly the
planned pulses per segment, in the planned time, with A and B aligned.
"""
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("pulsegen", os.path.join(HERE, "..", "pico", "pulsegen.py"))
pg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pg)

CLK = 125_000_000 // pg.CLK_DIV  # 12.5 MHz, the Pico's default system clock / 10
MASK = 0xFFFFFFFF


class _PIO:
    """_ratio, instruction by instruction:
        0 pull   1 mov x,osr   2 pull   3 mov isr,osr   4 pull
        5 mov pins,osr   6 mov y,isr   7 jmp y-- 7   8 mov pins,null   9 mov y,isr
        10 jmp y-- 10   11 jmp x-- 5   12 irq   (wrap to 0)
    The TX FIFO is unbounded here (the Pico keeps 8 words queued); the run ends when
    pull finds it empty. Returns rising-edge cycles and irq cycles."""

    def __init__(self, words):
        self.fifo, self.pc, self.cycle = list(words), 0, 0
        self.x = self.y = self.isr = self.osr = 0
        self.pin, self.rises, self.irqs = 0, [], []

    def run(self):
        while True:
            pc = self.pc
            if pc in (0, 2, 4):
                if not self.fifo:
                    return self
                self.osr = self.fifo.pop(0)
            elif pc == 1:
                self.x = self.osr
            elif pc == 3:
                self.isr = self.osr
            elif pc in (5, 8):
                v = (self.osr & 1) if pc == 5 else 0
                if v and not self.pin:
                    self.rises.append(self.cycle)
                self.pin = v
            elif pc in (6, 9):
                self.y = self.isr
            elif pc in (7, 10):        # jmp y-- to itself: y+1 cycles, then y wraps
                self.cycle += self.y + 1
                self.y = MASK
                self.pc += 1
                continue
            elif pc == 11:
                if self.x:
                    self.x -= 1
                    self.cycle += 1
                    self.pc = 5
                    continue
                self.x = MASK
            elif pc == 12:
                self.irqs.append(self.cycle)
            self.cycle += 1
            self.pc = 0 if pc == 12 else pc + 1


def simulate(segs, key):
    return _PIO(pg.words([p for g in segs for p in g[key]])).run()


def per_segment(segs, sim, key):
    """Rising edges per profile segment, using the irq times of each segment's last part."""
    ends, k = [], 0
    for g in segs:
        k += len(g[key])
        ends.append(sim.irqs[k - 1])
    counts, start = [], -1
    for e in ends:
        counts.append(sum(1 for r in sim.rises if start < r <= e))
        start = e
    return counts, ends


class Plan(unittest.TestCase):
    def test_counts_and_offsets(self):
        segs = pg.plan(pg.scaled(0.8, hz=1000, before=10, during=20, after=10), CLK)
        self.assertEqual([g["n_b"] for g in segs], [10000, 20000, 10000])
        self.assertEqual([g["n_a"] for g in segs], [10000, 16000, 10000])
        self.assertEqual([g["b0"] for g in segs], [0, 10000, 30000])
        self.assertEqual([g["a0"] for g in segs], [0, 10000, 26000])

    def test_rounding_is_to_nearest(self):
        g = pg.plan([(1.001, 1000, 0.9)], CLK)[0]
        self.assertEqual((g["n_b"], g["n_a"]), (1001, 901))   # 900.9 -> 901

    def test_blocker_profile(self):
        segs = pg.plan(pg.blocker(hz=500, before=2, during=3, after=2), CLK)
        self.assertEqual([g["n_a"] for g in segs], [1000, 0, 1000])
        self.assertEqual(segs[1]["parts_a"][0][2], 0)   # silent, not pulsing

    def test_rejects_bad_profiles(self):
        for bad in ([(0.01, 1000, 1)], [(1, 1000, 5)], [(1, 30000, 1)], [(1, 10000, 3)],
                    [(1, 0.5, 1)], [(1, 1000, -0.1)]):
            with self.assertRaises(ValueError, msg=str(bad)):
                pg.plan(bad, CLK)

    def test_split_fills_the_segment(self):
        def total(parts):
            return sum(k * (2 * d + pg.CYCLES_FIXED) + pg.SEG_OVERHEAD for k, d, _ in parts)
        # one part would be exactly one overhead short: split in two of the same width
        p = pg._split(387, 125013, 1)
        self.assertEqual(total(p), 125013)
        self.assertEqual(sum(k for k, _, _ in p), 387)
        for n in range(1, 400, 7):
            for cycles in range(n * 9 + 2 * pg.SEG_OVERHEAD, n * 9 + 2 * pg.SEG_OVERHEAD + 6 * n + 40, 3):
                p = pg._split(n, cycles, 0)
                self.assertEqual(sum(k for k, _, _ in p), n)
                if p[0][1] >= 1:   # at the fastest width (D = 0) nothing is left to shorten
                    self.assertLessEqual(abs(total(p) - cycles), 1, (n, cycles, p))

    def test_plan_lines(self):
        lines = pg.plan_lines(pg.plan(pg.scaled(0.6, hz=1250, before=1, during=2, after=1), CLK))
        self.assertEqual(lines[0], "PLAN seg secs hz_b k n_b n_a b0 a0 hz_b_real hz_a_real")
        self.assertTrue(lines[2].startswith("PLAN 1 2.000 1250 0.6 2500 1500 1250 1250 "))
        self.assertEqual(lines[-1], "PLAN total n_b=5000 n_a=4000 secs=4.000")


class Simulated(unittest.TestCase):
    def check(self, profile, slack=12):
        segs = pg.plan(profile, CLK)
        a, b = simulate(segs, "parts_a"), simulate(segs, "parts_b")
        ca, ea = per_segment(segs, a, "parts_a")
        cb, eb = per_segment(segs, b, "parts_b")
        self.assertEqual(ca, [g["n_a"] for g in segs])
        self.assertEqual(cb, [g["n_b"] for g in segs])
        planned = 0
        for g, x, y in zip(segs, ea, eb):
            planned += g["cycles"]
            self.assertLessEqual(abs(x - planned), slack, "A segment %d ends off plan" % g["i"])
            self.assertLessEqual(abs(y - planned), slack, "B segment %d ends off plan" % g["i"])
        return segs, a, b

    def test_scaled_feed_m9_settings(self):
        for k in (0.9, 0.8, 0.6):
            for hz in (250, 1000, 1250):
                self.check(pg.scaled(k, hz=hz, before=2, during=3, after=2))

    def test_odd_rates_stay_aligned(self):
        segs, a, b = self.check([(1.37, 777, 1), (2.11, 1033, 0.93), (0.5, 1250, 1.07), (1.0, 1250, 1)])
        # every gap between rises is its part's period, 2D + 7 cycles, except one gap at
        # each change of part, which adds the SEG_OVERHEAD cycles between parts
        parts = [p for g in segs for p in g["parts_a"]]
        periods = [2 * d + pg.CYCLES_FIXED for n, d, lv in parts for _ in range(n)]
        gaps = [y - x for x, y in zip(a.rises, a.rises[1:])]
        off = [i for i, (g, p) in enumerate(zip(gaps, periods)) if g != p]
        self.assertEqual(len(off), len(parts) - 1)
        for i in off:
            self.assertEqual(gaps[i] - periods[i], pg.SEG_OVERHEAD)

    def test_blocker_and_parked(self):
        segs, a, b = self.check([(1, 1000, 1), (2, 1000, 0), (1, 0, 0), (1, 1000, 1)])
        self.assertEqual(per_segment(segs, a, "parts_a")[0], [1000, 0, 0, 1000])
        self.assertEqual(per_segment(segs, b, "parts_b")[0], [1000, 2000, 0, 1000])

    def test_fastest_rate(self):
        self.check([(0.2, pg.MAX_HZ, 1), (0.2, pg.MAX_HZ // 4, 4)])

    def test_rate_matches_plan(self):
        segs, a, b = self.check([(2, 1250, 0.8)])
        span = (a.rises[-1] - a.rises[0]) / CLK
        self.assertAlmostEqual((len(a.rises) - 1) / span, 1000.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
