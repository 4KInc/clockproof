#!/usr/bin/env python3
"""Tests for the rig-test analysis in cp-rig.py (synthetic traces and records)."""
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("cprig", os.path.join(HERE, "cp-rig.py"))
rig = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rig)
S = 1_000_000_000


def rec(seq, name, t, a=0, b=0, aux=0, aux2=0, mm=0):
    return {"seq": seq, "name": name, "mono_ns": t, "ticks_a": a, "ticks_b": b, "aux": aux, "aux2": aux2,
            "dist_mm": mm}


def wheel(t0, t1, hz_a, hz_b, a0=0, b0=0, step=10_000_000):
    """Trace samples every 10 ms with A and B ticking at the given rates."""
    out, t = [], t0
    while t <= t1:
        out.append((t, a0 + int((t - t0) * hz_a // S), b0 + int((t - t0) * hz_b // S), 0))
        t += step
    return out


class Trace(unittest.TestCase):
    def test_parse(self):
        lines = ["# odo-ticks trace every 10 ms: T mono_ns ticks_a ticks_b level",
                 "T 200 5 6 3", "M 150 trial 1 open", "T 100 4 5 1", "garbage"]
        samples, marks = rig.parse_trace(lines)
        self.assertEqual(samples, [(100, 4, 5, 1), (200, 5, 6, 3)])
        self.assertEqual(marks, [(150, "trial 1 open")])


class M5(unittest.TestCase):
    def setUp(self):
        # A and B at 20 ticks/s until 10 s; switch opens at 10.02 s: A stops at 200 ticks, B goes on.
        self.samples = wheel(0, 10 * S, 20, 20) + wheel(10 * S + 10_000_000, 20 * S, 0, 20, a0=200, b0=200)
        self.marks = [(10 * S + 20_000_000, "trial 1 open"), (15 * S, "trial 1 close"),
                      (21 * S, "normal start"), (30 * S, "normal end")]
        self.samples += wheel(21 * S, 30 * S, 20, 20, a0=200, b0=420)

    def test_latency_from_as_last_tick(self):
        # first sample showing A = 200 is at exactly 10 s; suspect signed at 12.15 s with B at 243
        recs = [rec(5, "BLOCKER_SUSPECT", 12_150_000_000, a=200, b=243, aux=1, aux2=2150),
                rec(6, "BLOCKER_CLEAR", 15_100_000_000, aux=1, aux2=5000)]
        r = rig.m5_trials(recs, self.samples, self.marks, 1)[0]
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(r["latency_s"], 2.15)
        self.assertEqual(r["b_ticks"], 43)
        self.assertEqual((r["mm_not_counted"], r["clear_mm"], r["seq"]), (2150, 5000, 5))
        self.assertAlmostEqual(r["a_period_ms"], 50.0, delta=1)

    def test_too_late_and_missing(self):
        late = [rec(5, "BLOCKER_SUSPECT", 12_600_000_000, a=200, b=252, aux=1)]
        r = rig.m5_trials(late, self.samples, self.marks, 1)[0]
        self.assertFalse(r["ok"])
        self.assertIn("later than 2.5 s", r["why"])
        r = rig.m5_trials([], self.samples, self.marks, 1)[0]
        self.assertEqual(r["why"], "no BLOCKER_SUSPECT")
        imu = [rec(5, "BLOCKER_SUSPECT", 12 * S, a=200, aux=2)]   # source IMU is not this test
        self.assertEqual(rig.m5_trials(imu, self.samples, self.marks, 1)[0]["why"], "no BLOCKER_SUSPECT")

    def test_records_outside_the_trial_window_ignored(self):
        recs = [rec(9, "BLOCKER_SUSPECT", 22 * S, a=200, b=400, aux=1)]   # during normal running
        self.assertFalse(rig.m5_trials(recs, self.samples, self.marks, 1)[0]["ok"])
        nm = rig.m5_normal(recs, self.samples, self.marks)
        self.assertEqual(nm["alarms"], [(9, "BLOCKER_SUSPECT")])
        self.assertFalse(nm["ok"])

    def test_normal_running(self):
        nm = rig.m5_normal([rec(9, "CHECKPOINT", 25 * S)], self.samples, self.marks)
        self.assertTrue(nm["ok"])
        self.assertEqual((nm["ticks_a"], nm["ticks_b"]), (180, 180))
        still = [(t, a, 420, l) for t, a, b, l in self.samples]   # B never moves: proves nothing
        self.assertFalse(rig.m5_normal([], still, self.marks)["ok"])


class M7(unittest.TestCase):
    def chain(self, pl_aux2=41, extra_pl=0):
        recs = [rec(i, "CHECKPOINT", i * S, mm=i * 500) for i in range(1, 42)]
        recs += [rec(100 + k, "POWERLOSS", 0, aux2=0) for k in range(extra_pl)]
        recs.append(rec(42, "POWERLOSS", 1 * S, aux2=pl_aux2, mm=pl_aux2 * 500))
        return recs

    def test_pass(self):
        # last status: seq 41, 20.800 m; durable seq 41 at 20.500 m; 0.5 m/s
        r = rig.m7_check(self.chain(), {"seq": 41, "km": 0.021, "mm": 20800}, 0, 0.5, 0.2)
        self.assertTrue(r["ok"], r)
        self.assertAlmostEqual(r["loss_m"], 0.3)
        self.assertAlmostEqual(r["allowed_m"], 5.1)   # min(100 m, 10 s x 0.5) + 0.2 s x 0.5

    def test_reported_record_lost(self):
        r = rig.m7_check(self.chain(pl_aux2=40), {"seq": 41, "mm": 20800}, 0, 0.5, 0.2)
        self.assertFalse(r["ok"])
        self.assertIn("only 40 survived", r["why"])

    def test_loss_too_large_and_powerloss_count(self):
        r = rig.m7_check(self.chain(), {"seq": 41, "mm": 30000}, 0, 0.5, 0.2)
        self.assertFalse(r["ok"])
        self.assertIn("more than one checkpoint interval", r["why"])
        r = rig.m7_check(self.chain(extra_pl=1), {"seq": 41, "mm": 20800}, 0, 0.5, 0.2)
        self.assertIn("exactly 1 new POWERLOSS, found 2", r["why"])

    def test_km_fallback(self):
        self.assertEqual(rig.status_mm({"km": 1.234}), 1234000)
        self.assertEqual(rig.status_mm({"km": 1.234, "mm": 1234567}), 1234567)


if __name__ == "__main__":
    unittest.main()
