#!/usr/bin/env python3
"""Tests for cp-dash.py: levels, the event list, rates and the --once output."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("cpdash", os.path.join(HERE, "cp-dash.py"))
d = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(d)

BASE = {"km": 1.25, "km_b": 1.25, "boot": 3, "seq": 40, "hash": "ab" * 32, "anchor": 38, "in_gap": 0,
        "blocker": 0, "scaled": 0, "ratio_ppm": 1000000, "model": "none", "events": 6,
        "last_event": "ANCHORED", "tamper_signed": 0, "tamper_suppressed": 0, "sampler_pid": 77,
        "sampler_late_max_ns": 2963, "sampler_gap_max_ns": 101481, "sampler_missed": 0,
        "notary_uid": 2101, "abilities_denied": 91}


def st(**kw):
    s = dict(BASE)
    s.update(kw)
    return s


class Levels(unittest.TestCase):
    def test_clean_is_ok(self):
        self.assertEqual(d.assess(st(), 0.5), (d.OK, []))

    def test_blocker_and_scaled_are_amber(self):
        self.assertEqual(d.assess(st(blocker=1), 0.5)[0], d.WARN)
        lv, why = d.assess(st(scaled=1, ratio_ppm=800000), 0.5)
        self.assertEqual(lv, d.WARN)
        self.assertIn("0.800", why[0])

    def test_gap_and_missed_are_amber(self):
        self.assertEqual(d.assess(st(in_gap=1), 0.5)[0], d.WARN)
        self.assertEqual(d.assess(st(sampler_missed=3), 0.5)[0], d.WARN)

    def test_tamper_is_red_and_outranks_blocker(self):
        self.assertEqual(d.assess(st(tamper_signed=1, blocker=1), 0.5)[0], d.ALERT)
        self.assertEqual(d.assess(st(tamper_suppressed=2), 0.5)[0], d.ALERT)

    def test_tamper_stays_red_after_later_events(self):
        self.assertEqual(d.assess(st(tamper_signed=1, last_event="CHECKPOINT"), 0.5)[0], d.ALERT)

    def test_older_notary_without_counter(self):
        s = st(last_event="TAMPER_ATTEMPT")
        del s["tamper_signed"]
        self.assertEqual(d.assess(s, 0.5)[0], d.ALERT)

    def test_stale_or_missing_is_amber(self):
        self.assertEqual(d.assess(st(), 10)[0], d.WARN)
        self.assertEqual(d.assess(None, None)[0], d.WARN)
        self.assertIn("not running", d.assess({"down": 1}, 0.5)[1][0])

    def test_parse(self):
        self.assertEqual(d.parse(json.dumps(BASE))["seq"], 40)
        self.assertIsNone(d.parse("cat: /dev/odo/status: No such file"))
        self.assertIsNone(d.parse("   "))
        self.assertIsNone(d.parse("[1, 2]"))


class Events(unittest.TestCase):
    def setUp(self):
        self.m = d.Model(clock=lambda: 0)
        self.m.update(st(), when=100)

    def texts(self):
        return [t for _, t in self.m.log]

    def test_first_status_noted(self):
        self.assertIn("notary up: boot 3, head seq 40, 6 events", self.texts())

    def test_blocker_on_and_off(self):
        self.m.update(st(blocker=1, events=7, seq=41, last_event="BLOCKER_SUSPECT"), when=101)
        self.m.update(st(blocker=0, events=8, seq=42, last_event="BLOCKER_CLEAR"), when=102)
        t = self.texts()
        self.assertIn("BLOCKER_SUSPECT (head seq 41)", t)
        self.assertIn("BLOCKER suspected", t)
        self.assertIn("blocker cleared", t)

    def test_several_events_between_polls(self):
        self.m.update(st(events=9, seq=45, last_event="TAMPER_ATTEMPT", tamper_signed=3), when=101)
        t = self.texts()
        self.assertIn("3 events, last TAMPER_ATTEMPT (head seq 45)", t)
        self.assertIn("refused write: +3 (signed 3, rate-limited 0)", t)

    def test_anchor_and_restart(self):
        self.m.update(st(anchor=40, seq=41, events=7, last_event="ANCHORED"), when=101)
        self.m.update(st(boot=4, seq=12, events=2), when=102)
        t = self.texts()
        self.assertIn("car signed ANCHORED: registry has seq 40", t)
        self.assertNotIn("ANCHORED (head seq 41)", t)
        self.assertIn("notary restarted: boot 4, head seq 12", t)

    def test_anchor_with_other_events(self):
        self.m.update(st(anchor=42, seq=43, events=9, last_event="ANCHORED", tamper_signed=2), when=101)
        t = self.texts()
        self.assertIn("car signed ANCHORED: registry has seq 42", t)
        self.assertIn("2 more events before it (head seq 43)", t)

    def test_notary_down_then_up(self):
        self.m.update({"down": 1}, when=101)
        self.m.update({"down": 1}, when=102)
        self.m.update(st(), when=103)
        t = self.texts()
        self.assertEqual(t.count("odo-notary not running"), 1)
        self.assertEqual(t.count("notary up: boot 3, head seq 40, 6 events"), 2)

    def test_link_noted_once_per_change(self):
        self.m.link(True)
        self.m.link(True)
        self.m.link(False, "ssh exited")
        self.assertEqual(self.texts()[-2:], ["connected to the Pi", "connection lost: ssh exited"])

    def test_log_is_bounded(self):
        for i in range(30):
            self.m.update(st(events=7 + i, seq=41 + i, last_event="CHECKPOINT"), when=101 + i)
        self.assertEqual(len(self.m.log), 10)

    def test_rates(self):
        m = d.Model()
        m.update(st(km=1.000, km_b=1.000), when=10)
        m.update(st(km=1.002, km_b=1.004), when=12)
        a, b = m.rates()
        self.assertAlmostEqual(a, 1.0)
        self.assertAlmostEqual(b, 2.0)


class Frame(unittest.TestCase):
    def test_frame_shows_status(self):
        m = d.Model()
        m.update(st(tamper_signed=2), when=50)
        text = "\n".join(t for t, _ in d.frame(m, "pi", now=50.5))
        self.assertIn("TAMPER", text)
        self.assertIn("1.250 km", text)
        self.assertIn("seq 38, 2 records since", text)
        self.assertIn("A/B ratio 1.000", text)
        self.assertIn("late max 3.0 us   gap max 101.5 us   missed 0", text)
        self.assertIn("2 signed, 0 rate-limited", text)
        self.assertNotIn("IMU ", text)   # older notary: no IMU fields, no line

    def test_frame_imu_line(self):
        m = d.Model()
        m.update(st(imu="absent", imu_windows=0, imu_resets=0, motion_q15=-1, motion_model="none"), when=50)
        text = "\n".join(t for t, _ in d.frame(m, "pi", now=50.5))
        self.assertIn("IMU            absent   P(moving) n/a   windows 0   FIFO resets 0   model none", text)
        m.update(st(imu="ok", imu_windows=12, imu_resets=1, motion_q15=32767, motion_model="x"), when=51)
        text = "\n".join(t for t, _ in d.frame(m, "pi", now=51.5))
        self.assertIn("IMU            ok   P(moving) 1.000   windows 12", text)

    def test_frame_without_data(self):
        text = "\n".join(t for t, _ in d.frame(d.Model(), "pi", now=5))
        self.assertIn("CHECK", text)
        self.assertIn("no status from the Pi for ever", text)

    def test_no_ratio_yet(self):
        m = d.Model()
        m.update(st(ratio_ppm=0, anchor=-1), when=1)
        text = "\n".join(t for t, _ in d.frame(m, "pi", now=1))
        self.assertIn("A/B ratio -", text)
        self.assertIn("none signed yet", text)

    def test_once_with_replay(self):
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write("junk line\n" + json.dumps(st(blocker=1)) + "\n")
        try:
            out = subprocess.run([sys.executable, os.path.join(HERE, "cp-dash.py"), "--replay", f.name,
                                  "--interval", "0.01", "--once", "--plain"],
                                 capture_output=True, text=True, timeout=30)
        finally:
            os.unlink(f.name)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("BLOCKER suspected", out.stdout)
        self.assertNotIn("\033[", out.stdout)


if __name__ == "__main__":
    unittest.main()
