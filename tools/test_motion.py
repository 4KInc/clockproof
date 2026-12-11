#!/usr/bin/env python3
"""End-to-end test of the IMU training pipeline on SYNTHETIC recordings.

Synthetic data proves the plumbing (recording format -> the car's C features ->
training -> generated header -> C inference matching Python), not that the
classifier works on the rig. The model it trains is written to a temp directory and
never to include/. Real accuracy comes only from recordings on the rig (M6).
"""
import importlib.util
import os
import subprocess
import tempfile
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
_spec = importlib.util.spec_from_file_location("train_motion", os.path.join(HERE, "train_motion.py"))
tm = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tm)
BIN = os.path.join(REPO, "build", "host", "imu-features")
HZ, ACC, GYR = 200, 8192.0, 65.5


def synth(path, kind, secs=60, seed=0, reset_at=None):
    """Raw recording in odo-imu's format. kinds: still, motor, tapped, carried."""
    rng = np.random.default_rng(seed)
    n = secs * HZ
    t = np.arange(n) / HZ
    g = rng.normal(size=3)
    g /= np.linalg.norm(g)
    acc = np.tile(g, (n, 1)) + rng.normal(0, 0.004, (n, 3))
    gyr = rng.normal(0, 0.05, (n, 3)) + rng.normal(0, 1.0, 3)
    if kind == "motor":
        f = rng.uniform(25, 45) * (1 + 0.1 * np.sin(2 * np.pi * t / rng.uniform(5, 15)))
        ph = 2 * np.pi * np.cumsum(f) / HZ
        ax = rng.normal(size=3)
        ax /= np.linalg.norm(ax)
        amp = rng.uniform(0.02, 0.08)
        acc += np.outer(amp * np.sin(ph) + 0.3 * amp * np.sin(2 * ph), ax)
        gyr += np.outer(rng.uniform(0.5, 2) * np.sin(ph + 1), ax)
    elif kind == "tapped":
        k = 0
        while k < n:
            k += int(rng.uniform(0.5, 3) * HZ)
            m = min(n, k + 40)
            tt = np.arange(m - k) / HZ
            acc[k:m, 2] += 0.3 * np.exp(-tt / 0.03) * np.sin(2 * np.pi * 60 * tt)
    elif kind == "carried":
        acc += np.outer(0.1 * np.sin(2 * np.pi * rng.uniform(0.5, 2) * t), rng.normal(size=3))
        gyr += np.outer(rng.uniform(5, 20) * np.sin(2 * np.pi * rng.uniform(0.5, 1.5) * t), rng.normal(size=3))
    a = np.clip(np.rint(acc * ACC), -32768, 32767).astype(int)
    w = np.clip(np.rint(gyr * GYR), -32768, 32767).astype(int)
    with open(path, "w") as fh:
        fh.write("# odo-imu record v1 hz=200 acc_lsb_g=8192 gyro_lsb_dps=65.5 who=0x68 secs=%d (SYNTHETIC: %s)\n" % (secs, kind))
        for i in range(n):
            if reset_at is not None and i == reset_at:
                fh.write("# reset (FIFO overflow)\n")
            fh.write("%d,%d,%d,%d,%d,%d,%d\n" % (i, *a[i], *w[i]))


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(["make", "-s", "-C", REPO, "build/host/imu-features"], check=True)
        cls.td = tempfile.TemporaryDirectory()
        d = cls.td.name
        cls.moving = []
        cls.still = []
        for s in range(6):   # several speeds, as the rig recordings will be
            p = os.path.join(d, "motor-%d.csv" % s)
            synth(p, "motor", seed=10 + s)
            cls.moving.append(p)
        for s, kind in enumerate(["still", "still", "tapped", "tapped", "carried", "carried"]):
            p = os.path.join(d, "%s-%d.csv" % (kind, s))
            synth(p, kind, seed=20 + s)
            cls.still.append(p)

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_train_and_c_agrees(self):
        out = os.path.join(self.td.name, "model.h")   # any name: the C check must still use it
        installed = os.path.join(REPO, "include", "cp_motion_model_gen.h")
        before = open(installed, "rb").read() if os.path.exists(installed) else None
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = tm.main(["--moving", *self.moving, "--still", *self.still, "--out", out,
                          "--label", 'synthetic, 12" wheel \\ \u00e9'])   # must still compile
        text = buf.getvalue()
        self.assertEqual(rc, 0, text)
        self.assertLessEqual(int(text.split("differ by at most ")[1].split()[0]), 1, text)
        acc = float(text.split("Held-out accuracy: ")[1].split()[0])
        self.assertGreaterEqual(acc, 0.9, text)
        with open(out) as f:
            h = f.read()
        self.assertIn("CP_MOTION_MODEL_INIT", h)
        self.assertIn('(synthetic, 12\\" wheel \\\\ \\303\\251)', h)
        # The test trains to a temp --out; it must never create or modify the
        # installed include/cp_motion_model_gen.h (a committed model is tolerated,
        # as test_no_model_means_no_verdict also assumes).
        after = open(installed, "rb").read() if os.path.exists(installed) else None
        self.assertEqual(after, before,
                         "the tests must not create or modify include/cp_motion_model_gen.h")

    def test_rejected_header_leaves_the_old_one(self):
        out = os.path.join(self.td.name, "keep.h")
        with open(out, "w") as f:
            f.write("previous model\n")
        real = tm.c_check
        tm.c_check = lambda path, recs, m: (5, 10)   # C and Python disagree by 5 LSB
        try:
            import contextlib
            import io
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                rc = tm.main(["--moving", *self.moving, "--still", *self.still, "--out", out])
        finally:
            tm.c_check = real
        self.assertEqual(rc, 1)
        with open(out) as f:
            self.assertEqual(f.read(), "previous model\n")
        self.assertFalse(os.path.exists(out + ".tmp"))

    def test_needs_two_recordings_per_class(self):
        with self.assertRaises(SystemExit):
            with open(os.devnull, "w") as dn:
                import contextlib
                with contextlib.redirect_stderr(dn):
                    tm.main(["--moving", self.moving[0], "--still", *self.still, "--out", os.devnull])

    def test_reset_restarts_the_window(self):
        p = os.path.join(self.td.name, "reset.csv")
        synth(p, "still", secs=3, seed=1, reset_at=250)
        out = subprocess.run([BIN, p], check=True, capture_output=True, text=True).stdout
        firsts = [int(l.split(",")[1]) for l in out.splitlines() if l[:1].isdigit()]
        self.assertEqual(firsts, [0, 250])   # the 50 samples before the reset are dropped; 600 total -> 2 windows

    def test_no_model_means_no_verdict(self):
        if os.path.exists(os.path.join(REPO, "include", "cp_motion_model_gen.h")):
            self.skipTest("a trained model is installed")
        out = subprocess.run([BIN, self.moving[0]], check=True, capture_output=True, text=True).stdout
        self.assertIn("# model: none", out)
        self.assertTrue(all(l.endswith(",-1") for l in out.splitlines() if l[:1].isdigit()))


if __name__ == "__main__":
    unittest.main()
