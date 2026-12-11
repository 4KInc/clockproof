"""Certificate tests: verdicts and what the page says, from synthetic chains."""
import importlib.util
import os
import re
import sys
import tempfile
import unittest

from nacl.signing import SigningKey

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402
from test_registry import drive  # noqa: E402
from test_verify import build, good, NOW, REG_PK  # noqa: E402
import test_verify as tv  # noqa: E402

spec = importlib.util.spec_from_file_location("cpcert", os.path.join(HERE, "cp-certificate.py"))
cert = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cert)
reg = cert.reg

OTHER = SigningKey(bytes(32))


def episodes():
    """Healthy driving with a blocker episode, a scaled-feed episode, a tamper attempt and a power loss."""
    r = drive(10)
    d = r[-1]["dist"]
    r += [dict(rtype=7, boot=1, mono=20, ta=90, tb=90, dist=d, dist_b=d, aux=4242, aux2=1001 | (2 << 32) | (1 << 48)),
          dict(rtype=8, boot=1, mono=21, ta=90, tb=100, dist=d, dist_b=d + 8000, aux=1, aux2=8000),
          dict(rtype=12, boot=1, mono=22, ta=95, tb=140, dist=d + 250, dist_b=d + 40250, aux=1, aux2=40000),
          dict(rtype=15, boot=1, mono=23, ta=150, tb=230, dist=d + 3000, dist_b=d + 47000, aux=600000,
               aux2=10000 | (4000 << 32), flags=4),
          dict(rtype=16, boot=1, mono=24, ta=200, tb=330, dist=d + 5500, dist_b=d + 54500, aux=650000, aux2=9000),
          dict(rtype=5, boot=2, mono=1, ta=0, tb=0, dist=d + 5500, dist_b=d + 54500, aux2=14),
          dict(rtype=2, boot=2, mono=2, ta=10, tb=10, dist=d + 6000, dist_b=d + 55000)]
    return r


class CertificateTests(unittest.TestCase):
    def setUp(self):
        self.db = reg.open_db(os.path.join(tempfile.mkdtemp(), "r.sqlite"))
        self._out = sys.stdout
        sys.stdout = open(os.devnull, "w")

    def tearDown(self):
        sys.stdout.close()
        sys.stdout = self._out

    def page(self, f):
        h = cert.render_html(f)
        # Static, self-contained: no scripts, no external URLs.
        self.assertNotIn("<script", h)
        self.assertIsNone(re.search(r'(src|href)\s*=\s*"(https?:)?//', h))
        self.assertNotIn("@import", h)
        self.assertIn('name="viewport"', h)
        return h

    def test_clean_verified_with_registry(self):
        data = build(episodes())
        reg.enroll(self.db, build(episodes()[:12]), "TEST-VIN-1", now=1000)
        f = cert.facts(data, self.db, now=1050)
        self.assertEqual(f["verdict"], "VERIFIED")
        self.assertTrue(f["key_matches_enrolled"])
        self.assertEqual(f["registry"]["anchored_seq"], 11)
        self.assertEqual(f["uncounted_m"], 49.0)  # 40 m blocker + 9 m scaled, from the signed episodes
        self.assertTrue(any("verified by signature only" in t and "Records 12 to 16" in t for t in f["not_checked"]))
        h = self.page(f)
        self.assertIn("VERIFIED", h)
        self.assertIn("40.0 m not counted", h)
        self.assertIn("refused with EPERM", h)  # errno 1 stored in the record
        self.assertIn("TEST-VIN-1", h)

    def test_tampered(self):
        data = bytearray(build(episodes()))
        data[cc.HDR + 6 * cc.REC + 48] ^= 1
        reg.enroll(self.db, build(episodes()[:5]), now=1000)
        f = cert.facts(bytes(data), self.db, now=1050)
        self.assertEqual(f["verdict"], "TAMPERED")
        self.assertEqual(f["bad_seq"], 6)
        self.assertIn("Record 6 fails verification", f["reason"])
        h = self.page(f)
        self.assertIn("TAMPERED", h)
        self.assertIn("Records 0 to 5", h)

    def test_rolled_back(self):
        reg.enroll(self.db, build(drive(10)), now=1000)
        self.assertEqual(reg.classify(self.db, cc.device_id_for("TEST-VIN-1").hex(), None,
                                      cc.split_export(build(drive(30)))[1][10:], now=1100)["status"], "OK")
        restored = build(drive(10) + [dict(rtype=5, boot=2, mono=1, ta=0, tb=0, dist=45000, dist_b=45000, aux2=9)])
        f = cert.facts(restored, self.db, now=1200)
        self.assertEqual(f["verdict"], "ROLLBACK")
        self.assertIn("older copy", f["reason"])
        self.assertIn("0.145 km", f["reason"])  # what the registry saw
        h = self.page(f)
        self.assertIn("ROLLBACK", h)
        # The certificate never moves the registry's anchor.
        a = self.db.execute("SELECT seq FROM anchor").fetchone()["seq"]
        self.assertEqual(a, 29)

    def test_fork(self):
        reg.enroll(self.db, build(drive(20)), now=1000)
        alt = build(drive(25, extra={k: dict(dist=k * 6000, dist_b=k * 6000) for k in range(12, 25)}))
        f = cert.facts(alt, self.db, now=1100)
        self.assertEqual(f["verdict"], "FORK")
        self.page(f)

    def test_unknown_key(self):
        reg.enroll(self.db, build(drive(10)), now=1000)
        f = cert.facts(build(drive(15), OTHER), self.db, now=1100)
        self.assertEqual(f["verdict"], "UNKNOWN KEY")
        self.assertFalse(f["key_matches_enrolled"])
        h = self.page(f)
        self.assertIn("does NOT match", h)

    def test_enrolled_by_vin_hash_says_so(self):
        seed = open(os.path.join(HERE, "fixtures", "test-registry.seed"), "rb").read()
        tmp = tempfile.mkdtemp()
        db = reg.open_db(os.path.join(tmp, "r.sqlite"))
        reg.keygen(os.path.join(tmp, "registry.key"), seed)
        data = build(episodes()[:12])
        dev = cc.device_id_for("TEST-VIN-1").hex()
        reg.enroll(db, data, vin_hash=dev, now=tv.NOW - 100)
        statement = reg.issue_statement(db, dev, now=tv.NOW - 50)
        f = cert.facts(data, db, registry_pub=tv.REG_PK, statement=statement, now=tv.NOW - 40)
        self.assertTrue(any("VIN not presented" in n for n in f["not_checked"]), f["not_checked"])
        self.assertIn("VIN not presented", self.page(f))

    def test_enrolled_by_vin_has_no_hash_caveat(self):
        seed = open(os.path.join(HERE, "fixtures", "test-registry.seed"), "rb").read()
        tmp = tempfile.mkdtemp()
        db = reg.open_db(os.path.join(tmp, "r.sqlite"))
        reg.keygen(os.path.join(tmp, "registry.key"), seed)
        data = build(episodes()[:12])
        dev = cc.device_id_for("TEST-VIN-1").hex()
        reg.enroll(db, data, "TEST-VIN-1", now=tv.NOW - 100)
        statement = reg.issue_statement(db, dev, now=tv.NOW - 50)
        f = cert.facts(data, db, registry_pub=tv.REG_PK, statement=statement, now=tv.NOW - 40)
        self.assertFalse(any("VIN not presented" in n for n in f["not_checked"]), f["not_checked"])

    def test_resumed_by_device_id_says_so(self):
        r = drive(8)
        d = r[-1]["dist"]
        r.append(dict(rtype=10, boot=1, mono=20, ta=80, tb=80, dist=d, dist_b=d, aux=2, aux2=0))
        r.append(dict(rtype=2, boot=1, mono=21, ta=90, tb=90, dist=d + 5000, dist_b=d + 5000))
        f = cert.facts(build(r), None)
        self.assertTrue(any("resumed by device ID" in n for n in f["not_checked"]), f["not_checked"])
        details = [e["detail"] for e in f["events"]]
        self.assertIn("resumed by device id (VIN not presented)", details)
        self.assertIn("resumed by device ID", self.page(f))

    def test_no_registry_says_so(self):
        f = cert.facts(build(drive(10)), None)
        self.assertEqual(f["verdict"], "VERIFIED")
        self.assertTrue(any("older copy" in t for t in f["not_checked"]))
        self.assertTrue(any("self" in c["text"] and "not independently trusted" in c["text"] for c in f["checks"]))
        self.page(f)

    def test_not_enrolled(self):
        f = cert.facts(build(drive(10)), self.db)
        self.assertEqual(f["verdict"], "VERIFIED")
        self.assertTrue(any(not c["ok"] and "enrolled" in c["text"] for c in f["checks"]))

    def test_stale_is_reported(self):
        reg.enroll(self.db, build(drive(10)), now=1000)
        f = cert.facts(build(drive(10)), self.db, stale_s=120, now=5000)
        self.assertEqual(f["verdict"], "VERIFIED")
        self.assertTrue(any("has not reported" in t for t in f["not_checked"]))

    def test_html_escapes_untrusted_text(self):
        self.db.execute("INSERT INTO devices (device_id, pubkey, vin, enrolled_at) VALUES (?,?,?,?)",
                        (cc.device_id_for("TEST-VIN-1").hex(), bytes(SigningKey(bytes(range(32))).verify_key).hex(),
                         "<img src=x onerror=alert(1)>", 1000))
        self.db.execute("INSERT INTO anchor (device_id, seq, boot_id, dist_mm, dist_b_mm, hash, raw, time)"
                        " VALUES (?,?,?,?,?,?,?,?)", (cc.device_id_for("TEST-VIN-1").hex(), 0, 1, 0, 0,
                                                      cc.parse(cc.split_export(build(drive(5)))[1][0])["hash"].hex(),
                                                      cc.split_export(build(drive(5)))[1][0], 1000))
        h = self.page(cert.facts(build(drive(5)), self.db, now=1001))
        self.assertNotIn("<img src=x", h)
        self.assertIn("&lt;img src=x", h)

    def test_truncated_export(self):
        f = cert.facts(build(drive(5))[:-7], None)
        self.assertEqual(f["verdict"], "TAMPERED")
        self.page(f)


class BundleTests(unittest.TestCase):
    """The portable registry bundle: receipts sidecar + head statement, pinned registry key."""

    def setUp(self):
        self.av = tv.AnchorVerdictTests()
        self.e = self.av.entry()
        self.data = build(good() + [tv.AnchorVerdictTests.anchor(self.e)])
        self.recs, _, _ = cc.verify_export(self.data, tv.PK)
        self.kw = dict(registry_pub=REG_PK, receipts=self.e, now=NOW)

    def stmt(self, **kw):
        return self.av.stmt(seq=4, **kw)

    def test_receipt_verified_and_fingerprint(self):
        f = cert.facts(self.data, **self.kw, statement=self.stmt())
        self.assertEqual(f["verdict"], "VERIFIED")
        self.assertEqual(f["receipts"]["anchors"][0]["verdict"], "VERIFIED")
        h = cert.render_html(f)
        self.assertIn("receipt verified", h)
        self.assertIn(cc.fingerprint(REG_PK), h)
        self.assertIn("registry state as of", h)

    def test_stale_statement_is_not_a_clean_pass(self):
        f = cert.facts(self.data, **self.kw, statement=self.stmt(issued=NOW - 90000))
        self.assertEqual(f["receipts"]["statement"]["verdict"], "STALE STATEMENT")
        self.assertEqual(f["verdict"], "STALE STATEMENT")
        self.assertIn("STALE STATEMENT", cert.render_html(f))

    def test_incident_history_shown_on_consistent_chain(self):
        f = cert.facts(self.data, **self.kw, statement=self.stmt(rollback_count=2, fork_count=1,
                                                                 latest_incident_time=NOW - 500))
        self.assertEqual(f["verdict"], "VERIFIED")
        self.assertEqual(f["receipts"]["incidents"]["rollback_count"], 2)
        h = cert.render_html(f)
        self.assertIn("2 rollback(s)", h)
        self.assertIn("1 fork(s)", h)

    def test_plain_certificate_has_no_receipts_section(self):
        f = cert.facts(self.data, now=NOW)
        self.assertIsNone(f["receipts"])
        self.assertNotIn("Anchor receipts", cert.render_html(f))
        self.assertFalse(any("receipts" in t for t in f["not_checked"]))

    def test_without_registry_key(self):
        f = cert.facts(self.data, receipts=self.e, now=NOW)
        self.assertEqual(f["verdict"], "VERIFIED")
        self.assertEqual(f["receipts"]["anchors"][0]["verdict"], "not verified (no registry key)")
        self.assertIn("not verified (no registry key)", cert.render_html(f))

    def test_malformed_bundle_raises_and_cli_is_clean(self):
        with self.assertRaises(cc.ReceiptError):
            cert.facts(self.data, registry_pub=REG_PK, receipts=self.e[:-1], now=NOW)
        d = tempfile.mkdtemp()
        for name, blob in (("c.bin", self.data), ("r.bin", self.e[:-1]), ("k.pub", REG_PK)):
            with open(os.path.join(d, name), "wb") as fh:
                fh.write(blob)
        import subprocess
        p = subprocess.run([sys.executable, os.path.join(HERE, "cp-certificate.py"), os.path.join(d, "c.bin"),
                            "--registry-pub", os.path.join(d, "k.pub"), "--receipts", os.path.join(d, "r.bin")],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertNotIn("Traceback", p.stderr)
        self.assertIn("registry bundle", p.stderr)


if __name__ == "__main__":
    unittest.main()
