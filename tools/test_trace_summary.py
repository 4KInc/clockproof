#!/usr/bin/env python3
"""Tests for cp-trace-summary.py on a small synthetic traceprinter text (1 MHz clock)."""
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("cpts", os.path.join(HERE, "cp-trace-summary.py"))
ts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ts)

HEADER = """TRACEPRINTER version 1.02
 -- HEADER FILE INFORMATION --
            TRACE_DATE:: Sun Dec  6 22:26:15 2026
  TRACE_CYCLES_PER_SEC:: 1000000
         TRACE_CPU_NUM:: 4
         TRACE_MACHINE:: RaspberryPi5
TRACE_TRACELOGGER_ARGS:: tracelogger -s 1
 -- KERNEL EVENTS --
"""


def ev(t, cpu, cls, name, rest=""):
    return "t:0x%x CPU:%02d %-16s:%-18s %s\n" % (t, cpu, cls, name, rest)


def names():
    s = ev(0, 0, "PROCESS", "PROCCREATE_NAME") + "                       pid:1\n                      name:/proc/boot/procnto-smp-instr\n"
    s += ev(0, 0, "PROCESS", "PROCTHREAD_NAME") + "                       pid:1\n                       tid:12\n                      name:clock_cpu_3\n"
    s += ev(0, 0, "PROCESS", "PROCCREATE_NAME") + "                       pid:500\n                      name:/data/opt/clockproof/odo-sampler\n"
    s += ev(0, 0, "PROCESS", "PROCCREATE_NAME") + "                       pid:700\n                      name:system/bin/drm-rpi5\n"
    return s


def trace(body):
    return ts.parse((HEADER + names() + body).splitlines(True))


class Summary(unittest.TestCase):
    def test_displacements_measured_and_merged(self):
        body = (ev(10, 3, "THREAD", "THRUNNING", "pid:500 tid:1")
                + ev(100, 3, "INTERRUPT", "INT_DELIVER", "")
                + ev(100, 3, "THREAD", "THRUNNING", "pid:1 tid:12")      # 20 us clock
                + ev(120, 3, "THREAD", "THRUNNING", "pid:700 tid:38")    # then 30 us drm: one 50 us displacement
                + ev(150, 3, "THREAD", "THRUNNING", "pid:500 tid:1")
                + ev(400, 3, "THREAD", "THRUNNING", "pid:1 tid:12")      # 5 us
                + ev(405, 3, "THREAD", "THRUNNING", "pid:500 tid:1")
                + ev(1010, 3, "CONTROL", "BUFFER_END", ""))
        text, r = ts.summary(trace(body))
        self.assertEqual(r["displacements"], 2)
        self.assertAlmostEqual(r["total_us"], 55.0)
        self.assertAlmostEqual(r["max_us"], 50.0)
        self.assertAlmostEqual(r["held_pct"], 100.0 * (1010 - 10 - 55) / 1010, places=3)
        self.assertIn("drm-rpi5 700/38", text)
        self.assertIn("procnto-smp-instr 1/12 (clock_cpu_3)", text)
        self.assertIn("INT_DELIVER per CPU: CPU 0: 0, CPU 3: 1", text)
        self.assertIn("over 100 us: 0", text)

    def test_other_cpus_do_not_count(self):
        body = (ev(0, 3, "THREAD", "THRUNNING", "pid:500 tid:1")
                + ev(50, 2, "THREAD", "THRUNNING", "pid:700 tid:38")
                + ev(90, 2, "THREAD", "THRUNNING", "pid:1 tid:3")
                + ev(1000, 3, "CONTROL", "BUFFER_END", ""))
        _, r = ts.summary(trace(body))
        self.assertEqual(r["displacements"], 0)
        self.assertAlmostEqual(r["held_pct"], 100.0)

    def test_no_data_for_the_cpu(self):
        body = ev(0, 2, "THREAD", "THRUNNING", "pid:500 tid:1") + ev(10, 2, "THREAD", "THRUNNING", "pid:1 tid:3")
        text, r = ts.summary(trace(body))
        self.assertIsNone(r)
        self.assertIn("No thread switches recorded on CPU 3", text)

    def test_sampler_missing(self):
        body = ev(0, 3, "THREAD", "THRUNNING", "pid:700 tid:38")
        text, r = ts.summary(trace(body), name="odo-nothing")
        self.assertIsNone(r)
        self.assertIn("odo-nothing not found", text)

    def test_rejects_non_trace(self):
        with self.assertRaises(ValueError):
            ts.parse(["hello\n", "world\n"])


if __name__ == "__main__":
    unittest.main()
