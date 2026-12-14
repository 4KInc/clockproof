"""cp-claims.py: every claim matches its document, and drift is caught."""
import importlib.util
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

spec = importlib.util.spec_from_file_location("cp_claims", os.path.join(HERE, "cp-claims.py"))
claims = importlib.util.module_from_spec(spec)
spec.loader.exec_module(claims)


def docs():
    return {doc: open(os.path.join(ROOT, doc)).read() for doc, *_ in claims.CLAIMS}


class ClaimsTests(unittest.TestCase):
    def test_there_are_claims(self):
        self.assertGreater(len(claims.CLAIMS), 0)

    def test_all_claims_match_their_documents(self):
        d = docs()
        missing = [(doc, what, text) for doc, what, _f, text in claims.CLAIMS if text not in d[doc]]
        self.assertEqual(missing, [], f"claims not found in their documents: {missing}")

    def test_drift_is_caught(self):
        # Removing a claim's exact text from its (in-memory) document must make the check fail.
        doc, what, _f, text = claims.CLAIMS[0]
        d = docs()
        d[doc] = d[doc].replace(text, "XXDRIFTXX", 1)
        bad = [c for c in claims.CLAIMS if c[3] not in d[c[0]]]
        self.assertTrue(any(c[1] == what for c in bad), "a drifted claim was not caught")


if __name__ == "__main__":
    unittest.main()
