import json, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import g7_observe as g


class Redaction(unittest.TestCase):
    def test_query_keeps_only_public_values(self):
        q = g.redact_query("https://x.wanruxia.com/xky-api/firmware/checkUpdate?devicePlan=10&number=88216&token=SECRET&mac=AA")
        self.assertEqual(q, {"devicePlan": "10", "number": "88216", "token": "<redacted>", "mac": "<redacted>"})

    def test_json_keeps_public_fields_only(self):
        r = g.redact_json({"code": 200, "data": {"version": "V1.77.1", "versionNum": 870001, "apiKey": "K", "userId": 5}})
        self.assertEqual(r["data"]["version"], "V1.77.1")
        self.assertEqual(r["data"]["versionNum"], 870001)
        self.assertEqual(r["data"]["apiKey"], "<str>")
        self.assertEqual(r["data"]["userId"], "<int>")
        self.assertEqual(r["code"], "<int>")

    def test_check_path_match(self):
        self.assertTrue(g.CHECK_RE.search("/xky-api/firmware/checkUpdate"))
        self.assertFalse(g.CHECK_RE.search("/xky-api/firmware/checkUpdateX"))
        self.assertFalse(g.CHECK_RE.search("/xky-api/user/login"))

    def test_files_are_private_and_verdicts(self):
        a = g.G7Observe()
        with tempfile.TemporaryDirectory() as d:
            a.out = d
            self.assertTrue(a.verdict().startswith("NOTHING-YET"))
            a.tls_fail["dt1pro.wanruxia.com"] += 1
            self.assertTrue(a.verdict().startswith("PINNED"))
            a.checks.append({"x": 1})
            a._flush()
            self.assertTrue(a.verdict().startswith("OBSERVED"))
            for f in os.listdir(d):
                self.assertEqual(os.stat(os.path.join(d, f)).st_mode & 0o777, 0o600, f)
            self.assertIn("OBSERVED", open(os.path.join(d, "summary.txt")).read())

    def test_addon_never_modifies(self):
        src = open(g.__file__).read()
        for bad in ("flow.response.content =", "flow.response.text =", "set_text(", "flow.request.url =",
                    "flow.kill(", "flow.response = ", "flow.request.host ="):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
