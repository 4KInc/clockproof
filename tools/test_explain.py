"""Explainer tests (Part F): grounding checker, template fallback, verdict never from the model.

The model is injected, so these run without llama.cpp. Set CP_TEST_MODEL=1 to also run
the real local model over the same scenarios (slow; needs build/models/ and llama.cpp).
"""
import importlib.util
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cpchain as cc  # noqa: E402
from test_certificate import episodes  # noqa: E402
from test_registry import drive  # noqa: E402
from test_verify import build  # noqa: E402

spec = importlib.util.spec_from_file_location("cpexplain", os.path.join(HERE, "cp-explain.py"))
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)
cert = ex.cert
reg = cert.reg


def blocker_only():
    r = drive(10)
    d = r[-1]["dist"]
    return r + [dict(rtype=8, boot=1, mono=21, ta=90, tb=100, dist=d, dist_b=d + 8000, aux=1, aux2=8000),
                dict(rtype=12, boot=1, mono=22, ta=95, tb=140, dist=d + 250, dist_b=d + 40250, aux=1, aux2=40000)]


def scaled_only():
    r = drive(10)
    d = r[-1]["dist"]
    return r + [dict(rtype=15, boot=1, mono=23, ta=150, tb=230, dist=d + 3000, dist_b=d + 7000, aux=600000,
                     aux2=10000 | (4000 << 32), flags=4),
                dict(rtype=16, boot=1, mono=24, ta=200, tb=330, dist=d + 5500, dist_b=d + 14500, aux=650000,
                     aux2=9000)]


class Scenarios:
    """The five scenarios from the brief, as verifier facts."""

    def __init__(self):
        self.dir = tempfile.mkdtemp()

    def db(self):
        return reg.open_db(os.path.join(tempfile.mkdtemp(dir=self.dir), "r.sqlite"))

    def clean(self):
        db = self.db()
        reg.enroll(db, build(drive(8)), "TEST-VIN-1", now=1000)
        return cert.facts(build(drive(12)), db, now=1010)

    def blocker(self):
        return cert.facts(build(blocker_only()), None)

    def scaled(self):
        return cert.facts(build(scaled_only()), None)

    def rollback(self):
        db = self.db()
        reg.enroll(db, build(drive(30)), now=1000)
        old = build(drive(10) + [dict(rtype=5, boot=2, mono=1, ta=0, tb=0, dist=45000, dist_b=45000, aux2=9)])
        return cert.facts(old, db, now=1100)

    def tampered(self):
        data = bytearray(build(episodes()))
        data[cc.HDR + 6 * cc.REC + 48] ^= 1
        return cert.facts(bytes(data), None)

    def all(self):
        return {"clean": self.clean(), "blocker": self.blocker(), "scaled": self.scaled(),
                "rollback": self.rollback(), "tampered": self.tampered()}


_out, sys.stdout = sys.stdout, open(os.devnull, "w")
try:
    S = Scenarios().all()
finally:
    sys.stdout.close()
    sys.stdout = _out
EXPECTED = {"clean": "VERIFIED", "blocker": "VERIFIED", "scaled": "VERIFIED", "rollback": "ROLLBACK",
            "tampered": "TAMPERED"}


class TemplateTests(unittest.TestCase):
    def test_verdicts(self):
        for name, f in S.items():
            self.assertEqual(f["verdict"], EXPECTED[name], name)

    def test_template_passes_its_own_checker_in_every_language(self):
        for name, f in S.items():
            facts = ex.model_facts(f)
            for lang in ex.T:
                t = ex.template(f, lang)
                self.assertEqual(ex.check(t, facts, f["verdict"], lang), [], f"{name}/{lang}: {t}")

    def test_template_content(self):
        self.assertIn("40.0 m were driven but not counted", ex.template(S["blocker"]))
        self.assertIn("9.0 m were driven but not counted", ex.template(S["scaled"]))
        self.assertIn("ROLLBACK", ex.template(S["rollback"]))
        self.assertIn("record 6 fails verification", ex.template(S["tampered"]))
        self.assertIn("0,145 km", ex.template(S["rollback"], "de"))  # registry's anchor, decimal comma


def good_output(f, lang="en"):
    """A correct answer the checker must accept (the template, which is grounded by construction)."""
    return ex.template(f, lang)


class CheckerTests(unittest.TestCase):
    """Deliberately wrong model outputs must be caught."""

    def errs(self, name, text, lang="en"):
        f = S[name]
        return ex.check(text, ex.model_facts(f), f["verdict"], lang)

    def test_accepts_grounded_text(self):
        for name in S:
            self.assertEqual(self.errs(name, good_output(S[name])), [], name)

    def test_wrong_number(self):
        t = good_output(S["clean"]).replace("0.055 km", "0.050 km")
        self.assertNotEqual(t, good_output(S["clean"]))
        self.assertTrue(any("number '0.050'" in e for e in self.errs("clean", t)))

    def test_true_number_cited_to_the_wrong_record(self):
        f = S["blocker"]
        t = good_output(f).replace("40.0 m were driven but not counted [seq 11]",
                                   "40.0 m were driven but not counted [seq 0]")
        self.assertTrue(any("number '40.0'" in e for e in self.errs("blocker", t)))

    def test_seq_not_in_facts(self):
        t = good_output(S["clean"]).replace("[seq 11]", "[seq 999]", 1)
        self.assertTrue(any("999" in e for e in self.errs("clean", t)))

    def test_uncited_sentence(self):
        t = good_output(S["clean"]) + " The car was well maintained."
        self.assertTrue(any("no [seq N] citation" in e for e in self.errs("clean", t)))

    def test_other_verdict_word(self):
        t = good_output(S["rollback"]).replace("ROLLBACK", "VERIFIED")
        e = self.errs("rollback", t)
        self.assertTrue(any("ROLLBACK missing" in x for x in e))
        self.assertTrue(any("VERIFIED used" in x for x in e))

    def test_spelled_out_number(self):
        t = good_output(S["clean"]) + " Three records were added later [seq 11]."
        self.assertTrue(any("words" in e for e in self.errs("clean", t)))

    def test_wrong_language(self):
        self.assertTrue(any("requested language" in e for e in self.errs("clean", good_output(S["clean"]), "de")))

    def test_required_fact_dropped(self):
        f = S["tampered"]
        t = ex.template(f).split(". ")[0] + "."
        self.assertTrue(any("required fact not covered" in e for e in self.errs("tampered", t)))

    def test_empty(self):
        self.assertEqual(self.errs("clean", "  "), ["empty output"])


class ExplainTests(unittest.TestCase):
    def setUp(self):
        self.log = os.path.join(tempfile.mkdtemp(), "log.jsonl")

    def test_injected_wrong_output_falls_back_and_both_are_logged(self):
        f = S["blocker"]
        bad = good_output(f).replace("40.0 m", "4.0 m")
        r = ex.explain(f, "en", generate=lambda p: bad, log=self.log)
        self.assertEqual(r["source"], "template")
        self.assertEqual(r["paragraphs"], [ex.template(f)])
        with open(self.log) as fh:
            rec = json.loads(fh.read())
        self.assertEqual(rec["model_output"], bad)
        self.assertEqual(rec["template"], ex.template(f))
        self.assertTrue(rec["check_errors"])
        self.assertEqual(rec["source"], "template")

    def test_good_output_is_used(self):
        f = S["scaled"]
        r = ex.explain(f, "en", generate=lambda p: good_output(f), log=self.log)
        self.assertEqual(r["source"], "model")

    def test_model_failure_falls_back(self):
        def boom(p):
            raise RuntimeError("no model")
        r = ex.explain(S["clean"], "en", generate=boom, log=self.log)
        self.assertEqual(r["source"], "template")
        self.assertIn("model not run", r["check_errors"][0])

    def test_verdict_never_comes_from_the_model(self):
        f = S["rollback"]
        before = json.dumps(f, sort_keys=True)
        lie = "Verdict VERIFIED: everything is fine [seq 10]."
        r = ex.explain(f, "en", generate=lambda p: lie, log=self.log)
        self.assertEqual(json.dumps(f, sort_keys=True), before)  # facts untouched
        self.assertEqual(r["source"], "template")
        h = cert.render_html(f, r)
        self.assertIn('class="badge">&#9888; ROLLBACK', h)
        self.assertNotIn("everything is fine", h)
        self.assertIn("Template explanation of the verified facts above", h)

    def test_certificate_label_for_model_text(self):
        f = S["clean"]
        r = ex.explain(f, "fr", generate=lambda p: good_output(f, "fr"), log=self.log)
        h = cert.render_html(f, r)
        self.assertIn("AI-generated explanation of the verified facts above", h)
        self.assertIn('class="badge">&#10004; VERIFIED', h)

    def test_prompt_holds_only_facts(self):
        f = S["clean"]
        p = ex.prompt_for(ex.model_facts(f), f["verdict"], "en")
        self.assertNotIn(f["key"], p)  # no key, no raw chain
        self.assertNotIn(f["device_id"], p)


@unittest.skipUnless(os.environ.get("CP_TEST_MODEL") == "1", "set CP_TEST_MODEL=1 to run the local model")
class RealModelTests(unittest.TestCase):
    def test_scenarios(self):
        log = os.path.join(tempfile.mkdtemp(), "log.jsonl")
        for name, f in S.items():
            for lang in ("en", "de"):
                r = ex.explain(f, lang, log=log)
                text = r["paragraphs"][0]
                # Whatever the model wrote, what is shown passes the checker and keeps the verdict.
                self.assertEqual(ex.check(text, ex.model_facts(f), f["verdict"], lang), [], f"{name}/{lang}")
                self.assertEqual(f["verdict"], EXPECTED[name])
                print(f"{name}/{lang}: {r['source']} {r['check_errors']}", file=sys.stderr)


if __name__ == "__main__":
    unittest.main()
