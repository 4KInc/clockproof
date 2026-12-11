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


class Diff(unittest.TestCase):
    COUNTS = "ticks_a=1000 ticks_b=999 cycles=50000 missed=0 seconds=5.000 (expected cycles 50000 at 100 us)"

    def test_plain(self):
        self.assertEqual(rig.parse_diff(self.COUNTS + "\nlateness ...\n"), (1000, 999, 0, False))

    def test_sampler_restart_is_flagged_not_a_crash(self):
        out = "WARNING: the sampler restarted since the snapshot (pid 5 -> 9)\n" + self.COUNTS
        self.assertEqual(rig.parse_diff(out), (1000, 999, 0, True))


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

    def test_missing_marks(self):
        # trial 2's open mark is lost: trial 1 runs to trial 3's open, trial 2 fails cleanly
        marks = [(10 * S + 20_000_000, "trial 1 open"), (30 * S, "trial 3 open")]
        recs = [rec(5, "BLOCKER_SUSPECT", 12_150_000_000, a=200, b=243, aux=1, aux2=2150)]
        res = rig.m5_trials(recs, self.samples, marks, 3)
        self.assertTrue(res[0]["ok"])
        self.assertEqual((res[1]["why"], res[1]["a_period_ms"]), ("no open mark", None))
        self.assertEqual(res[2]["why"], "no BLOCKER_SUSPECT")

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

    def test_durable_seq_not_in_chain(self):
        r = rig.m7_check(self.chain(pl_aux2=77), {"seq": 41, "mm": 20800}, 0, 0.5, 0.2)
        self.assertFalse(r["ok"])
        self.assertIn("no seq 77", r["why"])

    def test_km_fallback(self):
        self.assertEqual(rig.status_mm({"km": 1.234}), 1234000)
        self.assertEqual(rig.status_mm({"km": 1.234, "mm": 1234567}), 1234567)


PLAN_OUT = "\n".join([
    "PLAN seg secs hz_b k n_b n_a b0 a0 hz_b_real hz_a_real",
    "PLAN 0 2.000 1000 1 2000 2000 0 0 1000.0 1000.0",
    "PLAN 1 6.000 1000 0.8 6000 4800 2000 2000 1000.0 800.0",
    "PLAN 2 3.000 1000 1 3000 3000 8000 6800 1000.0 1000.0",
    "PLAN total n_b=11000 n_a=9800 secs=11.000",
    "START clk=12500000 segments=3",
    "DONE A n=9800 | DONE B n=11000",
])


def btrace(t1, hz_b=1000, step=10_000_000):
    """Trace samples every 10 ms with B ticking at hz_b (A irrelevant to the onset)."""
    out, t = [], 0
    while t <= t1:
        out.append((t, 0, int(t * hz_b // S), 0))
        t += step
    return out


class M9(unittest.TestCase):
    UPT = 5000   # 5 mm per tick

    def setUp(self):
        # before 2 s (b0=2000), during 6 s at k=0.8 (nb=6000, na=4800 -> 1200 ticks = 6000 mm not counted)
        self.samples = btrace(12 * S)
        self.marks = [(0, "ep k0.8_hz1000_1 start b0=2000 nb=6000 na=4800"),
                      (11 * S, "ep k0.8_hz1000_1 end")]

    def episode(self, recs):
        return rig.m9_episodes(recs, self.samples, self.marks, self.UPT)[0]

    def test_parse_pico_plan(self):
        seg = rig.parse_pico_plan(PLAN_OUT)
        self.assertEqual((seg["k"], seg["n_b"], seg["n_a"], seg["b0"]), (0.8, 6000, 4800, 2000))
        self.assertIsNone(rig.parse_pico_plan("PLAN 0 2 1000 1 2000 2000 0 0 x x\nDONE"))  # only healthy segs

    def test_pass(self):
        # onset is where B passes base_b + 2000 ~ 2.01 s; SCALED_FEED ~1 s later, closes with 6000 mm
        recs = [rec(5, "SCALED_FEED", 3_010_000_000, aux=800000, aux2=6000),
                rec(6, "SCALED_FEED_CLEAR", 7_010_000_000, aux=800000, aux2=6000)]
        r = self.episode(recs)
        self.assertTrue(r["ok"], r)
        self.assertAlmostEqual(r["latency_s"], 1.0, places=2)
        self.assertEqual(r["not_counted_mm"], 6000)
        self.assertEqual(r["expected_mm"], 6000)
        self.assertEqual(r["err_mm"], 0)

    def test_no_scaled_feed(self):
        self.assertEqual(self.episode([])["why"], "no SCALED_FEED")

    def test_too_late(self):
        recs = [rec(5, "SCALED_FEED", 5_600_000_000, aux=800000),   # ~3.6 s after onset
                rec(6, "SCALED_FEED_CLEAR", 7_010_000_000, aux2=6000)]
        r = self.episode(recs)
        self.assertFalse(r["ok"])
        self.assertIn("later than", r["why"])

    def test_wrong_distance(self):
        recs = [rec(5, "SCALED_FEED", 3_010_000_000, aux=800000),
                rec(6, "SCALED_FEED_CLEAR", 7_010_000_000, aux2=6500)]   # 500 mm off, > one tick (5 mm)
        r = self.episode(recs)
        self.assertFalse(r["ok"])
        self.assertIn("off by", r["why"])

    def test_within_one_tick_ok(self):
        recs = [rec(5, "SCALED_FEED", 3_010_000_000, aux=800000),
                rec(6, "SCALED_FEED_CLEAR", 7_010_000_000, aux2=6004)]   # 4 mm off, within one tick
        self.assertTrue(self.episode(recs)["ok"])

    def test_no_clear(self):
        recs = [rec(5, "SCALED_FEED", 3_010_000_000, aux=800000)]
        self.assertEqual(self.episode(recs)["why"], "episode did not close (no SCALED_FEED_CLEAR)")

    def test_record_outside_window_ignored(self):
        recs = [rec(9, "SCALED_FEED", 20 * S, aux=800000)]   # after the end mark
        self.assertEqual(self.episode(recs)["why"], "no SCALED_FEED")


class M6(unittest.TestCase):
    def setUp(self):
        # A and B both tick at 20/s until 10 s; both feeds cut at 10.01 s -> both freeze at 200.
        self.samples = (wheel(0, 10 * S, 20, 20)
                        + wheel(10 * S + 10_000_000, 20 * S, 0, 0, a0=200, b0=200))
        self.marks = [(10 * S + 20_000_000, "trial 1 open"), (16 * S, "trial 1 close"),
                      (17 * S, "motoroff start"), (120 * S, "motoroff end")]

    def test_both_feeds_fire(self):
        # first sample at A=200 and at B=200 is 10 s; {2} signed at 15.1 s -> 5.1 s from both-silent
        recs = [rec(5, "BLOCKER_SUSPECT", 15_100_000_000, a=200, b=200, aux=2)]
        r = rig.m6_trials(recs, self.samples, self.marks, 1)[0]
        self.assertTrue(r["ok"])
        self.assertAlmostEqual(r["latency_s"], 5.1)
        self.assertEqual(r["seq"], 5)

    def test_single_feed_is_not_a_both_feeds_fire(self):
        # a {1} (A-only) in the window must not count as the {2} both-feeds fire
        one = [rec(5, "BLOCKER_SUSPECT", 13 * S, a=200, b=260, aux=1)]
        self.assertEqual(rig.m6_trials(one, self.samples, self.marks, 1)[0]["why"], "no {2} fire")

    def test_fire_during_motor_off_is_outside_the_trial(self):
        # the trial window ends at the motor-off mark, so a later {2} is not a trial fire
        late = [rec(7, "BLOCKER_SUSPECT", 100 * S, a=200, b=200, aux=2)]
        self.assertEqual(rig.m6_trials(late, self.samples, self.marks, 1)[0]["why"], "no {2} fire")

    def test_missing_open_mark(self):
        res = rig.m6_trials([], self.samples, [], 1)
        self.assertEqual(res[0]["why"], "no open mark")

    def test_motor_off_clean_and_false_alarm(self):
        clean = rig.m6_motoroff([], self.marks)
        self.assertTrue(clean["ok"])
        self.assertEqual(clean["fires"], [])
        alarm = rig.m6_motoroff([rec(7, "BLOCKER_SUSPECT", 100 * S, aux=2)], self.marks)
        self.assertFalse(alarm["ok"])
        self.assertEqual(alarm["fires"], [7])


if __name__ == "__main__":
    unittest.main()
