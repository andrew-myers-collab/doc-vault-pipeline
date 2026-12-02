"""Tests for the detector rule file, baseline expiry, the verify command and the nested archive guard."""
import contextlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from docvault import __main__ as cli
from docvault import convert, pipeline, samples


def tmpdir():
    return Path(tempfile.mkdtemp())


def run_cli(*args):
    """Run the command line. Return (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = cli.main([str(a) for a in args])
        except SystemExit as exc:  # argparse exits on a usage error.
            code = exc.code
    return code, out.getvalue(), err.getvalue()


CUSTOM_KEY = "DEMO-KEY-ABCD1234"


class DetectorFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.inp = self.tmp / "in"
        self.inp.mkdir()
        (self.inp / "a.txt").write_text(
            f"Ticket key: {CUSTOM_KEY}\nCloud key: {samples.FAKE_AWS}\n", encoding="utf-8")

    def rules(self, data):
        p = self.tmp / "rules.json"
        p.write_text(json.dumps(data), encoding="utf-8")
        return p

    def good(self, severity="error"):
        return self.rules({"detectors": [{"name": "demo_key", "pattern": r"DEMO-KEY-[A-Z0-9]{8}",
                                          "severity": severity}]})

    def test_custom_kind_found_after_built_ins(self):
        s = pipeline.run(self.inp, self.tmp / "out", detectors=self.good())
        self.assertEqual([(x["kind"], x["line"]) for x in s["findings"]],
                         [("demo_key", 7), ("cloud_access_key", 8)])  # Lines of the output file.
        self.assertIn("DEMO[REDACTED:17]", s["findings"][0]["preview"])
        self.assertNotIn(CUSTOM_KEY, json.dumps(s))
        self.assertEqual(s["detectors"], {"names": ["demo_key"], "disable": []})
        # Without the file the custom key is not a finding.
        plain = pipeline.run(self.inp, self.tmp / "out2")
        self.assertEqual([x["kind"] for x in plain["findings"]], ["cloud_access_key"])

    def test_disable_a_built_in_kind(self):
        p = self.rules({"disable": ["cloud_access_key"]})
        s = pipeline.run(self.inp, self.tmp / "out", detectors=p)
        self.assertEqual(s["findings"], [])

    def test_bad_regex_exits_2(self):
        p = self.rules({"detectors": [{"name": "bad_one", "pattern": "([unclosed"}]})
        code, _, err = run_cli("convert", self.inp, self.tmp / "o", "--detectors", p)
        self.assertEqual(code, 2)
        self.assertIn("bad pattern", err)

    def test_unknown_key_exits_2(self):
        for data in ({"detector": []},
                     {"detectors": [{"name": "x_y", "pattern": "abc", "level": "error"}]},
                     {"disable": ["no_such_kind"]},
                     {"detectors": [{"name": "x_y", "pattern": "abc", "severity": "fatal"}]},
                     {"detectors": [{"name": "private_key", "pattern": "abc"}]}):
            code, _, err = run_cli("convert", self.inp, self.tmp / "o", "--detectors",
                                   self.rules(data))
            self.assertEqual(code, 2, data)
            self.assertIn("detector file", err)

    def test_sarif_level_comes_from_severity(self):
        for sev in ("error", "note"):
            sarif = self.tmp / f"{sev}.sarif"
            pipeline.run(self.inp, self.tmp / "out", detectors=self.good(sev), sarif_path=sarif)
            run = json.loads(sarif.read_text(encoding="utf-8"))["runs"][0]
            levels = {r["ruleId"]: r["level"] for r in run["results"]}
            self.assertEqual(levels, {"demo_key": sev, "cloud_access_key": "error"})
            self.assertIn("demo_key", [r["id"] for r in run["tool"]["driver"]["rules"]])

    def test_baseline_and_inline_marker_work_with_a_custom_kind(self):
        base = self.tmp / "base.json"
        det = self.good()
        out = self.tmp / "out"
        s = pipeline.run(self.inp, out, detectors=det, baseline=base, update_baseline=True)
        self.assertEqual(len(s["findings"]), 2)
        saved = json.loads(base.read_text(encoding="utf-8"))["findings"]
        self.assertIn("demo_key", [e["kind"] for e in saved])
        s = pipeline.run(self.inp, out, detectors=det, baseline=base)
        self.assertEqual(s["findings"], [])
        self.assertEqual({x["kind"] for x in s["suppressed"]}, {"demo_key", "cloud_access_key"})
        (self.inp / "a.txt").write_text(f"{CUSTOM_KEY} docvault:ignore[demo_key]\n", encoding="utf-8")
        s = pipeline.run(self.inp, self.tmp / "out3", detectors=det)
        self.assertEqual([x["reason"] for x in s["suppressed"]], ["inline"])

    def test_changed_detectors_convert_again_in_incremental_mode(self):
        out = self.tmp / "out"
        pipeline.run(self.inp, out, incremental=True)
        self.assertEqual(pipeline.run(self.inp, out, incremental=True)["converted"], [])
        s = pipeline.run(self.inp, out, incremental=True, detectors=self.good())
        self.assertEqual(len(s["converted"]), 1)
        self.assertIn("demo_key", [x["kind"] for x in s["findings"]])


class BaselineExpiryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.inp = self.tmp / "in"
        self.inp.mkdir()
        (self.inp / "a.txt").write_text(f"Key: {samples.FAKE_AWS}\n", encoding="utf-8")
        self.base = self.tmp / "base.json"
        pipeline.run(self.inp, self.tmp / "o0", baseline=self.base, update_baseline=True)

    def set_until(self, until):
        data = json.loads(self.base.read_text(encoding="utf-8"))
        for e in data["findings"]:
            if until is not None:
                e["until"] = until
        self.base.write_text(json.dumps(data), encoding="utf-8")

    def run_at(self, today):
        return pipeline.run(self.inp, self.tmp / "out", baseline=self.base, today=today)

    def test_entry_hides_through_its_last_day(self):
        self.set_until("2026-12-31")
        for day in ("2026-06-01", "2026-12-31"):
            s = self.run_at(day)
            self.assertEqual(s["findings"], [])
            self.assertEqual(len(s["suppressed"]), 1)
            self.assertEqual(s["baseline_expired"], [])

    def test_expired_entry_shows_the_finding_and_is_listed(self):
        self.set_until("2026-12-31")
        s = self.run_at("2027-01-01")
        self.assertEqual([x["kind"] for x in s["findings"]], ["cloud_access_key"])
        self.assertEqual(s["suppressed"], [])
        self.assertEqual([(e["source"], e["kind"], e["until"]) for e in s["baseline_expired"]],
                         [("a.txt", "cloud_access_key", "2026-12-31")])

    def test_entry_without_until_never_expires(self):
        self.set_until(None)
        s = self.run_at("2999-01-01")
        self.assertEqual(s["findings"], [])
        self.assertEqual(s["baseline_expired"], [])

    def test_cli_lists_expired_entries_and_checks_the_date(self):
        self.set_until("2026-12-31")
        args = ["convert", self.inp, self.tmp / "out", "--baseline", self.base]
        code, out, _ = run_cli(*args, "--today", "2027-01-01", "--fail-on-findings")
        self.assertEqual(code, 3)
        self.assertIn("Baseline entries expired: 1", out)
        self.assertIn("EXPIRED a.txt [cloud_access_key] until 2026-12-31", out)
        self.assertEqual(run_cli(*args, "--today", "2026-12-31", "--fail-on-findings")[0], 0)
        self.assertEqual(run_cli(*args, "--today", "next week")[0], 2)
        self.set_until("soon")
        self.assertEqual(run_cli(*args)[0], 2)

    def test_update_baseline_keeps_the_until_date(self):
        self.set_until("2026-12-31")
        pipeline.run(self.inp, self.tmp / "out", baseline=self.base, update_baseline=True,
                     today="2027-01-01")
        saved = json.loads(self.base.read_text(encoding="utf-8"))["findings"]
        self.assertEqual([e["until"] for e in saved], ["2026-12-31"])


class VerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.inp = self.tmp / "in"
        self.out = self.tmp / "out"
        samples.generate(self.inp)
        pipeline.run(self.inp, self.out, max_chars=8000, incremental=True)

    def test_good_vault(self):
        code, text, _ = run_cli("verify", self.out)
        self.assertEqual(code, 0)
        self.assertIn("0 problems", text)
        manifest = json.loads((self.out / pipeline.MANIFEST).read_text(encoding="utf-8"))
        for e in manifest["entries"].values():
            self.assertEqual(sorted(e["out_sha256"]), sorted(e["outputs"]))
            self.assertIn("sha256", e)  # Old fields stay.

    def test_edited_output(self):
        p = self.out / "finance" / "vendors.csv.md"
        p.write_text(p.read_text(encoding="utf-8") + "tampered\n", encoding="utf-8")
        code, text, _ = run_cli("verify", self.out)
        self.assertEqual(code, 1)
        self.assertIn("MODIFIED finance/vendors.csv.md", text)

    def test_missing_output(self):
        (self.out / "engineering" / "big_log.txt.parts" / "big_log.txt.part02.md").unlink()
        code, text, _ = run_cli("verify", self.out)
        self.assertEqual(code, 1)
        self.assertIn("MISSING engineering/big_log.txt.parts/big_log.txt.part02.md", text)

    def test_old_manifest_checks_existence_only(self):
        mp = self.out / pipeline.MANIFEST
        data = json.loads(mp.read_text(encoding="utf-8"))
        for e in data["entries"].values():
            del e["out_sha256"]
        mp.write_text(json.dumps(data), encoding="utf-8")
        p = self.out / "finance" / "vendors.csv.md"
        p.write_text("edited", encoding="utf-8")
        code, text, _ = run_cli("verify", self.out)
        self.assertEqual(code, 0)  # An edit cannot be seen without a hash.
        self.assertIn("existence only", text.lower())
        p.unlink()
        self.assertEqual(run_cli("verify", self.out)[0], 1)

    def test_no_or_damaged_manifest_fails(self):
        (self.out / pipeline.MANIFEST).write_text("{broken", encoding="utf-8")
        code, _, err = run_cli("verify", self.out)
        self.assertEqual((code, "no usable manifest" in err), (1, True))
        self.assertEqual(run_cli("verify", self.tmp / "nothing")[0], 1)

    def test_rerun_rewrites_a_damaged_output(self):
        p = self.out / "finance" / "vendors.csv.md"
        good = p.read_text(encoding="utf-8")
        p.write_text("damaged", encoding="utf-8")
        # Plain incremental mode trusts the file. With --verify-outputs it converts again.
        self.assertEqual(pipeline.run(self.inp, self.out, 8000, incremental=True)["converted"], [])
        s = pipeline.run(self.inp, self.out, 8000, incremental=True, verify_outputs=True)
        self.assertEqual([c["source"] for c in s["converted"]], ["finance/vendors.csv"])
        self.assertEqual(p.read_text(encoding="utf-8").split("---")[2], good.split("---")[2])
        self.assertEqual(run_cli("verify", self.out)[0], 0)
        s = pipeline.run(self.inp, self.out, 8000, incremental=True, verify_outputs=True)
        self.assertEqual(s["converted"], [])
        self.assertEqual(run_cli("convert", self.inp, self.out, "--verify-outputs")[0], 2)


def add_parts(path, parts):
    """Rewrite a zip with extra parts."""
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    files.update(parts)
    samples._zip(path, files)


def zip_bytes(tmp, name, files):
    p = tmp / name
    samples._zip(p, files)
    return p.read_bytes()


class NestedArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.p = self.tmp / "a.docx"
        samples.make_docx(self.p, [(None, "Body text")])

    def test_nested_bomb_is_rejected(self):
        inner = zip_bytes(self.tmp, "inner.zip", {"zeros.bin": b"0" * 3 * 1024 * 1024})
        self.assertLess(len(inner), 20000)  # The outer part looks small and harmless.
        add_parts(self.p, {"word/embeddings/inner.zip": inner})
        with self.assertRaises(convert.ZipBombError) as cm:
            convert.docx_to_md(self.p)
        self.assertIn("word/embeddings/inner.zip/zeros.bin", str(cm.exception))
        self.assertIn("compression ratio", str(cm.exception))

    def test_normal_embedded_file_passes(self):
        xlsx = self.tmp / "e.xlsx"
        samples.make_xlsx(xlsx, {"S": [["a", "b"], [1, 2]]})
        add_parts(self.p, {"word/embeddings/e.xlsx": xlsx.read_bytes(),
                           "word/embeddings/broken.zip": b"not a zip"})
        self.assertEqual(convert.docx_to_md(self.p), "Body text")

    def test_depth_is_limited_to_one_level(self):
        deep = zip_bytes(self.tmp, "deep.zip", {"x.txt": b"hi"})
        mid = zip_bytes(self.tmp, "mid.zip", {"deep.zip": deep})
        add_parts(self.p, {"word/embeddings/mid.zip": mid})
        with self.assertRaises(convert.ZipBombError) as cm:
            convert.docx_to_md(self.p)
        self.assertIn("one level", str(cm.exception))

    def test_nested_size_and_entries_add_to_the_total(self):
        inner = zip_bytes(self.tmp, "inner.zip", {f"f{i}.txt": b"a" * 400 for i in range(5)})
        add_parts(self.p, {"word/embeddings/inner.zip": inner})
        with zipfile.ZipFile(self.p) as z:
            outer = sum(i.file_size for i in z.infolist())
            outer_n = len(z.infolist())
        # The outer total (with the inner file as one part) fits. The 2000 nested bytes do not.
        self.assertEqual(convert.docx_to_md(self.p, {"max_unzipped": outer + 2000}), "Body text")
        with self.assertRaises(convert.ZipBombError) as cm:
            convert.docx_to_md(self.p, {"max_unzipped": outer + 1999})
        self.assertIn("with nested archives", str(cm.exception))
        self.assertEqual(convert.docx_to_md(self.p, {"max_entries": outer_n + 5}), "Body text")
        with self.assertRaises(convert.ZipBombError):
            convert.docx_to_md(self.p, {"max_entries": outer_n + 4})


if __name__ == "__main__":
    unittest.main()
