"""Host integration test: the C uplink (build/host/odo-uplink) against the registry server.

The chain export is a file here instead of /dev/odo/chain; on the Mac the uplink
prints the ANCHORED request instead of sending the devctl.
"""
import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_registry import DEV, drive  # noqa: E402
from test_verify import build  # noqa: E402

spec = importlib.util.spec_from_file_location("cpreg", os.path.join(HERE, "cp-registry.py"))
reg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reg)

UPLINK = os.path.join(HERE, "..", "build", "host", "odo-uplink")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(os.path.exists(UPLINK), "run make host-test (builds build/host/odo-uplink)")
class UplinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp, "r.sqlite")
        self.chain = os.path.join(self.tmp, "chain.bin")
        self.port = free_port()
        self.srv = None
        self._out = sys.stdout
        sys.stdout = open(os.devnull, "w")

    def tearDown(self):
        self.stop()
        sys.stdout.close()
        sys.stdout = self._out

    def start(self):
        self.srv = reg.make_server(self.db_path, "127.0.0.1", self.port)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def stop(self):
        if self.srv:
            self.srv.shutdown()
            self.srv.server_close()
            self.srv = None

    def write(self, specs):
        with open(self.chain, "wb") as f:
            f.write(build(specs))

    def uplink(self, batch=4096):
        p = subprocess.run([UPLINK, "-H", "127.0.0.1", "-p", str(self.port), "-c", self.chain,
                            "-n", "1", "-b", str(batch)], capture_output=True, text=True, timeout=30)
        return p.returncode, p.stdout

    def anchor(self):
        db = reg.open_db(self.db_path)
        return db.execute("SELECT seq FROM anchor WHERE device_id=?", (DEV,)).fetchone()["seq"]

    def test_continue_rollback_fork_and_outage(self):
        self.write(drive(10))
        db = reg.open_db(self.db_path)
        reg.enroll(db, build(drive(10)))
        db.close()
        self.start()

        # Drive on: new records are anchored, and the notary would sign ANCHORED.
        self.write(drive(25))
        rc, out = self.uplink(batch=4)  # several batches
        self.assertEqual(rc, 0, out)
        self.assertIn("OK, anchored seq 24", out)
        self.assertIn("would ask the notary to sign ANCHORED for seq 24", out)
        self.assertEqual(self.anchor(), 24)

        # Nothing new: still uploads (liveness), no new ANCHORED request.
        rc, out = self.uplink()
        self.assertEqual(rc, 0, out)
        self.assertIn("sent seq 24..24: OK", out)
        self.assertNotIn("would ask", out)

        # Registry down: keeps the backlog, says so, then sends everything when back.
        self.stop()
        self.write(drive(40))
        rc, out = self.uplink()
        self.assertEqual(rc, 1)
        self.assertIn("unreachable", out)
        self.start()
        rc, out = self.uplink()
        self.assertEqual(rc, 0, out)
        self.assertIn("sent seq 25..39: OK, anchored seq 39", out)

        # Card restored to the copy taken at seq 9, then driven a little.
        restored = drive(10) + [dict(rtype=5, boot=2, mono=1, ta=0, tb=0, dist=45000, dist_b=45000, aux2=9),
                                dict(rtype=2, boot=2, mono=2, ta=10, tb=10, dist=50000, dist_b=50000)]
        self.write(restored)
        rc, out = self.uplink()
        self.assertEqual(rc, 1)
        self.assertIn("ROLLBACK", out)
        self.assertNotIn("would ask", out)
        self.assertEqual(self.anchor(), 39)

        # A diverging history past the anchor, with more km than the anchor.
        alt = drive(45, extra={k: dict(dist=k * 6000, dist_b=k * 6000) for k in range(20, 45)})
        self.write(alt)
        rc, out = self.uplink()
        self.assertEqual(rc, 1)
        self.assertIn("FORK", out)
        self.assertEqual(self.anchor(), 39)

    def test_not_enrolled(self):
        self.write(drive(5))
        self.start()
        rc, out = self.uplink()
        self.assertEqual(rc, 1)
        self.assertIn("NOT_ENROLLED", out)


if __name__ == "__main__":
    unittest.main()
