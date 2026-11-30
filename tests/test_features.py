import contextlib
import io
import json
import re
import tempfile
import unittest
import zipfile
from datetime import date, datetime
from pathlib import Path

from docvault import __main__ as cli
from docvault import convert, links, pipeline, samples, sarif
from docvault.scan import scan_text


def tmpdir():
    return Path(tempfile.mkdtemp())


def vault_bytes(root):
    """Every file in the vault, with the changing 'converted:' line removed."""
    out = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.name != pipeline.MANIFEST:
            out[p.relative_to(root).as_posix()] = re.sub(
                rb"converted: \S+", b"converted: X", p.read_bytes())
    return out


class IncrementalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.inp, self.out = self.tmp / "in", self.tmp / "out"
        samples.generate(self.inp)

    def run_inc(self, **kw):
        return pipeline.run(self.inp, self.out, max_chars=8000, incremental=True, **kw)

    def test_second_run_skips_everything(self):
        first = self.run_inc()
        self.assertEqual(len(first["converted"]), 7)
        second = self.run_inc()
        self.assertEqual(second["converted"], [])
        self.assertEqual(len(second["unchanged"]), 7)
        # Findings still cover the unchanged files.
        self.assertEqual(second["findings"], first["findings"])

    def test_only_changed_file_is_converted(self):
        self.run_inc()
        (self.inp / "finance" / "vendors.csv").write_text("vendor,terms\nNew Co,Net 10\n",
                                                          encoding="utf-8")
        s = self.run_inc()
        self.assertEqual([c["source"] for c in s["converted"]], ["finance/vendors.csv"])
        self.assertEqual(len(s["unchanged"]), 6)
        text = (self.out / "finance" / "vendors.csv.md").read_text(encoding="utf-8")
        self.assertIn("New Co", text)

    def test_deleted_source_removes_outputs_and_empty_folders(self):
        self.run_inc()
        parts = self.out / "engineering" / "big_log.txt.parts"
        self.assertTrue(parts.is_dir())
        (self.inp / "engineering" / "big_log.txt").unlink()
        (self.inp / "finance" / "vendors.csv").unlink()
        (self.inp / "finance" / "budget.xlsx").unlink()
        s = self.run_inc()
        self.assertEqual(s["removed"], ["engineering/big_log.txt", "finance/budget.xlsx",
                                        "finance/vendors.csv"])
        self.assertFalse(parts.exists())
        self.assertFalse((self.out / "engineering" / "big_log.txt.md").exists())
        self.assertFalse((self.out / "finance").exists())  # The folder is empty, so it goes.
        self.assertNotIn("finance/budget.xlsx", {f["source"] for f in s["findings"]})
        data = json.loads((self.out / pipeline.MANIFEST).read_text(encoding="utf-8"))
        self.assertNotIn("finance/vendors.csv", data["entries"])

    def test_missing_output_is_rebuilt(self):
        self.run_inc()
        (self.out / "finance" / "vendors.csv.md").unlink()
        s = self.run_inc()
        self.assertEqual([c["source"] for c in s["converted"]], ["finance/vendors.csv"])

    def test_changed_max_chars_rebuilds_all(self):
        self.run_inc()
        s = pipeline.run(self.inp, self.out, max_chars=4000, incremental=True)
        self.assertEqual(len(s["converted"]), 7)

    def test_plain_run_ignores_the_manifest(self):
        s = pipeline.run(self.inp, self.out, max_chars=8000)
        self.assertEqual(len(s["converted"]), 7)
        self.assertFalse((self.out / pipeline.MANIFEST).exists())

    def test_failing_source_drops_its_stale_output(self):
        self.run_inc()
        stale = self.out / "finance" / "budget.xlsx.md"
        self.assertTrue(stale.exists())
        (self.inp / "finance" / "budget.xlsx").write_bytes(b"not a zip")
        s = self.run_inc()
        self.assertEqual([e["file"] for e in s["errors"]], ["finance/budget.xlsx"])
        self.assertFalse(stale.exists())

    def test_tampered_manifest_cannot_delete_outside_the_vault(self):
        self.run_inc()
        victim = self.tmp / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        mp = self.out / pipeline.MANIFEST
        data = json.loads(mp.read_text(encoding="utf-8"))
        data["entries"]["gone.txt"] = {"sha256": "x", "outputs": ["../victim.txt"],
                                       "findings": [], "links": [], "tags": []}
        mp.write_text(json.dumps(data), encoding="utf-8")
        s = self.run_inc()
        self.assertEqual(s["removed"], ["gone.txt"])
        self.assertTrue(victim.exists())

    def test_corrupt_manifest_means_full_run(self):
        self.run_inc()
        (self.out / pipeline.MANIFEST).write_text("{broken", encoding="utf-8")
        s = self.run_inc()
        self.assertEqual(len(s["converted"]), 7)


class ConverterFeatureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def test_eml_plain_with_attachment(self):
        p = self.tmp / "a.eml"
        samples.make_eml(p, "Weekly | status", "ana@example.test", "bo@example.test, cy@example.test",
                         "Line one.\nLine two.", attachments=[("plan.pdf", b"%PDF-demo")])
        md = convert.eml_to_md(p)
        self.assertIn("# Weekly | status", md)
        self.assertIn("- **From:** ana@example.test", md)
        self.assertIn("- **To:** bo@example.test, cy@example.test", md)
        self.assertIn("- **Date:** Mon, 02 Mar 2026 09:30:00 +0000", md)
        self.assertIn("Line one.\nLine two.", md)
        self.assertIn("## Attachments", md)
        self.assertIn("- plan.pdf (application/octet-stream)", md)
        self.assertNotIn("%PDF-demo", md)

    def test_eml_html_only_body_and_encoded_subject(self):
        p = self.tmp / "b.eml"
        p.write_bytes(
            b"From: a@example.test\r\nTo: b@example.test\r\n"
            b"Subject: =?utf-8?q?Caf=C3=A9_menu?=\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            b"<html><body><h2>Menu</h2><ul><li>Soup</li></ul>"
            b"<a href='https://example.test/m?token=abc'>site</a></body></html>")
        md = convert.eml_to_md(p)
        self.assertIn("# Café menu", md)
        self.assertIn("## Menu", md)
        self.assertIn("- Soup", md)
        self.assertIn("[site](https://example.test/m?token=abc)", md)
        self.assertNotIn("Attachments", md)

    def test_eml_without_body_or_subject(self):
        p = self.tmp / "c.eml"
        p.write_bytes(b"From: a@example.test\r\n\r\n")
        self.assertIn("# (no subject)", convert.eml_to_md(p))

    def test_eml_is_converted_by_the_pipeline(self):
        (self.tmp / "in").mkdir()
        samples.make_eml(self.tmp / "in" / "m.eml", "Hi", "a@example.test", "b@example.test", "Body")
        s = pipeline.run(self.tmp / "in", self.tmp / "out")
        self.assertEqual(s["errors"], [])
        self.assertIn("# Hi", (self.tmp / "out" / "m.eml.md").read_text(encoding="utf-8"))

    def test_docx_header_footer_and_dedupe(self):
        p = self.tmp / "h.docx"
        samples.make_docx(p, [("Heading1", "Title"), (None, "Body text")],
                          header="Acme Header", footer="Page footer")
        md = convert.docx_to_md(p)
        self.assertTrue(md.startswith("> Header: Acme Header\n\n# Title"))
        self.assertTrue(md.endswith("> Footer: Page footer"))
        # A second header file with the same text must not repeat it.
        with zipfile.ZipFile(p) as zin:
            files = {n: zin.read(n) for n in zin.namelist()}
        files["word/header2.xml"] = files["word/header1.xml"]
        files["word/header3.xml"] = files["word/header1.xml"].replace(b"Acme Header", b"First page")
        samples._zip(p, files)
        md = convert.docx_to_md(p)
        self.assertEqual(md.count("Acme Header"), 1)
        self.assertIn("> Header: First page", md)

    def test_docx_table_merged_and_nested_cells(self):
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        xml = (f'<w:document {ns}><w:body><w:tbl>'
               '<w:tr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr><w:p><w:r><w:t>Wide</w:t></w:r></w:p></w:tc>'
               '<w:tc><w:p><w:r><w:t>C</w:t></w:r></w:p></w:tc></w:tr>'
               '<w:tr><w:tc><w:tcPr><w:vMerge w:val="restart"/></w:tcPr><w:p><w:r><w:t>Top</w:t></w:r></w:p></w:tc>'
               '<w:tc><w:p><w:r><w:t>one</w:t></w:r></w:p><w:p><w:r><w:t>two</w:t></w:r></w:p></w:tc>'
               '<w:tc><w:tbl><w:tr><w:tc><w:p><w:r><w:t>inner</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:tc></w:tr>'
               '<w:tr><w:tc><w:tcPr><w:vMerge/></w:tcPr><w:p><w:r><w:t>hidden</w:t></w:r></w:p></w:tc>'
               '<w:tc><w:p><w:r><w:t>x</w:t></w:r></w:p></w:tc><w:tc><w:p/></w:tc></w:tr>'
               '</w:tbl></w:body></w:document>')
        p = self.tmp / "t.docx"
        samples._zip(p, {"word/document.xml": xml})
        lines = convert.docx_to_md(p).split("\n")
        self.assertEqual(lines[0], "| Wide |  | C |")
        self.assertEqual(lines[2], "| Top | one two | inner |")
        self.assertEqual(lines[3], "|  | x |  |")
        self.assertNotIn("hidden", "\n".join(lines))

    def test_xlsx_dates(self):
        p = self.tmp / "d.xlsx"
        samples.make_xlsx(p, {"S": [
            ["when", "n"],
            [date(2026, 1, 15), 7],
            [datetime(2026, 3, 2, 9, 30, 15), 1.5],
            [samples.Fmt(0.75, "hh:mm"), samples.Fmt(46037, "dd/mm/yyyy")],
            [samples.Fmt(46037, '0.0 "days"'), samples.Fmt(1, "[hh]:mm")],
        ]})
        rows = convert.xlsx_to_md(p).split("\n")
        self.assertIn("| 2026-01-15 | 7 |", rows)
        self.assertIn("| 2026-03-02 09:30:15 | 1.5 |", rows)
        self.assertIn("| 18:00:00 | 2026-01-15 |", rows)
        self.assertIn("| 46037 | 00:00:00 |", rows)  # A plain number format stays raw.

    def test_xlsx_1904_system_and_bad_serials(self):
        p = self.tmp / "e.xlsx"
        samples.make_xlsx(p, {"S": [["d"], [date(2026, 1, 15)]]}, date1904=True)
        self.assertIn("| 2026-01-15 |", convert.xlsx_to_md(p))
        self.assertEqual(convert._serial_text("-5", "date", False), "-5")
        self.assertEqual(convert._serial_text("abc", "date", False), "abc")
        self.assertEqual(convert._serial_text("1e12", "date", False), "1e12")

    def test_number_format_classifier(self):
        k = convert._fmt_kind
        self.assertEqual(k("yyyy-mm-dd"), "date")
        self.assertEqual(k("d-mmm-yy"), "date")
        self.assertEqual(k("hh:mm:ss"), "time")
        self.assertEqual(k("h:mm AM/PM"), "time")
        self.assertEqual(k("yyyy-mm-dd hh:mm"), "datetime")
        self.assertEqual(k("[$-409]mmmm d, yyyy"), "date")
        self.assertEqual(k("[h]:mm"), "time")
        self.assertIsNone(k("General"))
        self.assertIsNone(k("#,##0.00"))
        self.assertIsNone(k('0.0 "days"'))
        self.assertIsNone(k("0.00E+00"))

    def test_html_anchor_becomes_markdown_link(self):
        p = self.tmp / "l.html"
        p.write_text('<p>See <a href="other page.html">the other</a>.</p>'
                     '<table><tr><td><a href="x.csv">x</a></td></tr></table>', encoding="utf-8")
        md = convert.html_to_md(p)
        self.assertIn("See [the other](other%20page.html).", md)
        self.assertIn("| [x](x.csv) |", md)


class LinkTests(unittest.TestCase):
    def test_extract_links_and_tags(self):
        text = ("See [a](docs/a.docx), ![img](pics/p.png), [[Budget]], [[Budget|alias]], "
                "[site](https://user:pw@Example.test:8080/x/y?token=abc#frag) and [m](mailto:a@example.test?x=1).\n"
                "[anchor](#top) [up](../b.csv#sheet)\n"
                "Tags #Alpha #beta-two, not#this, `#code`, http://x.test/#frag.\n"
                "```\n#fenced\n```\n# Heading\n#42 #q1/plan-\n")
        found = links.extract_links(text)
        self.assertEqual(found, [
            {"kind": "md", "target": "docs/a.docx"},
            {"kind": "md", "target": "pics/p.png"},
            {"kind": "external", "target": "https://Example.test:8080/x/y"},
            {"kind": "external", "target": "mailto:a@example.test"},
            {"kind": "md", "target": "../b.csv"},
            {"kind": "wiki", "target": "Budget"},
        ])
        self.assertEqual(links.extract_tags(text), ["alpha", "beta-two", "q1/plan"])

    def test_external_link_drops_credentials(self):
        got = links.extract_links("[x](https://user:hunter22@host.test/p?apikey=abc)")
        self.assertEqual(got[0]["target"], "https://host.test/p")

    def entries(self, **docs):
        return {k: {"links": v.get("links", []), "tags": v.get("tags", [])} for k, v in docs.items()}

    def test_index_resolves_and_builds_backlinks(self):
        e = self.entries(**{
            "eng/a.txt": {"links": [{"kind": "md", "target": "../fin/b.xlsx.md"},
                                    {"kind": "wiki", "target": "c"},
                                    {"kind": "wiki", "target": "nope"},
                                    {"kind": "md", "target": "../../x.txt"},
                                    {"kind": "external", "target": "https://example.test/"}],
                          "tags": ["t1"]},
            "fin/b.xlsx": {"links": [{"kind": "md", "target": "/eng/a.txt"},
                                     {"kind": "wiki", "target": "b.xlsx"}], "tags": ["t1", "t2"]},
            "c.csv": {}, "c.html": {}, "z/d.txt": {"links": [{"kind": "wiki", "target": "z/d.txt"},
                                                            {"kind": "wiki", "target": "eng/a.txt"}]},
        })
        idx = links.build_index(e)
        docs = idx["documents"]
        kinds = {(x["target"], x["kind"], x["resolved"]) for x in docs["eng/a.txt"]["links"]}
        self.assertIn(("../fin/b.xlsx.md", "internal", "fin/b.xlsx"), kinds)
        self.assertIn(("c", "broken", None), kinds)  # c.csv and c.html: ambiguous.
        self.assertIn(("nope", "broken", None), kinds)
        self.assertIn(("../../x.txt", "broken", None), kinds)
        self.assertIn(("https://example.test/", "external", None), kinds)
        reasons = {x["target"]: x.get("reason") for x in docs["eng/a.txt"]["links"]}
        self.assertEqual(reasons["c"], "ambiguous")
        self.assertEqual(reasons["nope"], "not found")
        self.assertEqual(docs["eng/a.txt"]["backlinks"], ["fin/b.xlsx", "z/d.txt"])
        self.assertEqual(docs["fin/b.xlsx"]["backlinks"], ["eng/a.txt"])  # No self backlink.
        self.assertEqual(idx["tags"], {"t1": ["eng/a.txt", "fin/b.xlsx"], "t2": ["fin/b.xlsx"]})

    def test_pipeline_writes_index_files(self):
        tmp = tmpdir()
        samples.generate(tmp / "in", extras=True)
        pipeline.run(tmp / "in", tmp / "out")
        idx = json.loads((tmp / "out" / "links.json").read_text(encoding="utf-8"))
        docs = idx["documents"]
        self.assertEqual(docs["engineering/deploy_runbook.docx"]["backlinks"],
                         ["engineering/thread.eml"])
        self.assertEqual(docs["finance/budget.xlsx"]["backlinks"], ["engineering/thread.eml"])
        self.assertEqual(docs["engineering/thread.eml"]["backlinks"], ["engineering/legacy_notes.txt"])
        self.assertEqual(idx["tags"]["vendor-review"],
                         ["engineering/legacy_notes.txt", "engineering/thread.eml"])
        md = (tmp / "out" / "links.md").read_text(encoding="utf-8")
        self.assertIn("Broken links: 1.", md)
        self.assertIn("missing_page (not found)", md)

    def test_split_file_keeps_its_links(self):
        tmp = tmpdir()
        (tmp / "in").mkdir()
        (tmp / "in" / "a.txt").write_text("[[b]]\n" + "filler line\n" * 400 + "#late-tag\n",
                                          encoding="utf-8")
        (tmp / "in" / "b.txt").write_text("hello", encoding="utf-8")
        pipeline.run(tmp / "in", tmp / "out", max_chars=500)
        docs = json.loads((tmp / "out" / "links.json").read_text(encoding="utf-8"))["documents"]
        self.assertEqual(docs["b.txt"]["backlinks"], ["a.txt"])
        self.assertEqual(docs["a.txt"]["tags"], ["late-tag"])

    def test_link_urls_with_credentials_never_reach_the_index(self):
        tmp = tmpdir()
        (tmp / "in").mkdir()
        (tmp / "in" / "a.txt").write_text("[x](https://u:hunter22@host.test/p?key=zzz)",
                                          encoding="utf-8")
        pipeline.run(tmp / "in", tmp / "out")
        for name in ("links.json", "links.md"):
            text = (tmp / "out" / name).read_text(encoding="utf-8")
            self.assertNotIn("hunter22", text)
            self.assertNotIn("zzz", text)
            self.assertIn("https://host.test/p", text)


class SuppressionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.inp, self.out = self.tmp / "in", self.tmp / "out"
        self.inp.mkdir()

    def write(self, name, text):
        (self.inp / name).write_text(text, encoding="utf-8")

    def test_inline_markers(self):
        self.write("a.txt", (
            f"same line {samples.FAKE_AWS} docvault:ignore\n"
            "docvault:ignore-next-line\n"
            f"next line {samples.FAKE_AWS}\n"
            f"wrong kind {samples.FAKE_AWS} docvault:ignore[high_entropy]\n"
            f"right kind {samples.FAKE_AWS} docvault:ignore[bearer_token, cloud_access_key]\n"
            f"not covered {samples.FAKE_AWS}\n"))
        s = pipeline.run(self.inp, self.out)
        lines = sorted(f["line"] for f in s["findings"])
        # The output has 6 front matter lines, so source line N is output line N + 6.
        self.assertEqual(lines, [6 + 4, 6 + 6])
        self.assertEqual(sorted(x["line"] for x in s["suppressed"]), [6 + 1, 6 + 3, 6 + 5])
        self.assertTrue(all(x["reason"] == "inline" for x in s["suppressed"]))
        self.assertTrue(all("inline" not in f for f in s["findings"]))

    def test_inline_marker_in_a_table_cell(self):
        self.write("v.csv", f"key,note\n{samples.FAKE_AWS},docvault:ignore\n")
        s = pipeline.run(self.inp, self.out)
        self.assertEqual(s["findings"], [])
        self.assertEqual(len(s["suppressed"]), 1)

    def test_baseline_round_trip(self):
        self.write("a.txt", f"key {samples.FAKE_AWS}\n")
        base = self.tmp / "base.json"
        s = pipeline.run(self.inp, self.out, baseline=base, update_baseline=True)
        self.assertEqual(len(s["findings"]), 1)
        data = json.loads(base.read_text(encoding="utf-8"))
        self.assertEqual([(e["source"], e["kind"]) for e in data["findings"]],
                         [("a.txt", "cloud_access_key")])
        self.assertNotIn(samples.FAKE_AWS, base.read_text(encoding="utf-8"))
        # Known finding is hidden, even after the line moves.
        self.write("a.txt", f"new first line\n\n\nkey {samples.FAKE_AWS}\n")
        s = pipeline.run(self.inp, self.out, baseline=base)
        self.assertEqual(s["findings"], [])
        self.assertEqual([x["reason"] for x in s["suppressed"]], ["baseline"])
        self.assertEqual(s["baseline_stale"], 0)
        self.assertIn("Suppressed findings: 1", (self.out / "findings.md").read_text(encoding="utf-8"))

    def test_new_finding_and_stale_entries(self):
        self.write("a.txt", f"key {samples.FAKE_AWS}\n")
        base = self.tmp / "base.json"
        pipeline.run(self.inp, self.out, baseline=base, update_baseline=True)
        self.write("a.txt", f"key {samples.FAKE_AWS}\nalso {samples.FAKE_CONN}\n")
        self.write("b.txt", f"key {samples.FAKE_AWS}\n")  # Same secret, other source: new.
        s = pipeline.run(self.inp, self.out, baseline=base)
        got = sorted((f["source"], f["kind"]) for f in s["findings"])
        self.assertEqual(got, [("a.txt", "connection_password"), ("b.txt", "cloud_access_key")])
        # Remove the baselined secret: its entry is now stale.
        self.write("a.txt", "clean\n")
        s = pipeline.run(self.inp, self.out, baseline=base)
        self.assertEqual(s["baseline_stale"], 1)
        # Updating the baseline drops stale entries and adds new ones.
        pipeline.run(self.inp, self.out, baseline=base, update_baseline=True)
        data = json.loads(base.read_text(encoding="utf-8"))
        self.assertEqual([e["source"] for e in data["findings"]], ["b.txt"])

    def test_missing_baseline_is_an_error(self):
        self.write("a.txt", "x")
        with self.assertRaises(FileNotFoundError):
            pipeline.run(self.inp, self.out, baseline=self.tmp / "none.json")

    def test_fingerprint_is_stable_and_scoped(self):
        a = scan_text(f"x {samples.FAKE_AWS}", scope="a.txt")[0]["fingerprint"]
        b = scan_text(f"\n\ny {samples.FAKE_AWS}", scope="a.txt")[0]["fingerprint"]
        c = scan_text(f"x {samples.FAKE_AWS}", scope="b.txt")[0]["fingerprint"]
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        self.assertRegex(a, r"^[0-9a-f]{16}$")

    def test_suppression_works_with_incremental_runs(self):
        self.write("a.txt", f"key {samples.FAKE_AWS}\nkey2 {samples.FAKE_CONN} docvault:ignore\n")
        first = pipeline.run(self.inp, self.out, incremental=True)
        second = pipeline.run(self.inp, self.out, incremental=True)
        self.assertEqual(second["unchanged"], [{"source": "a.txt", "outputs": 1}])
        self.assertEqual(second["findings"], first["findings"])
        self.assertEqual(second["suppressed"], first["suppressed"])
        self.assertEqual(len(second["suppressed"]), 1)


class SarifAndCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.inp, self.out = self.tmp / "in", self.tmp / "out"
        samples.generate(self.inp)

    def cli(self, *args):
        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            try:
                code = cli.main(list(args))
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue(), err.getvalue()

    def test_sarif_structure(self):
        path = self.tmp / "out.sarif"
        s = pipeline.run(self.inp, self.out, max_chars=8000, sarif_path=path)
        log = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(log["version"], "2.1.0")
        run = log["runs"][0]
        self.assertEqual(run["tool"]["driver"]["name"], "docvault")
        rule_ids = {r["id"] for r in run["tool"]["driver"]["rules"]}
        self.assertEqual(len(run["results"]), len(s["findings"]))
        for r, f in zip(run["results"], s["findings"]):
            self.assertIn(r["ruleId"], rule_ids)
            loc = r["locations"][0]["physicalLocation"]
            self.assertEqual(loc["artifactLocation"]["uri"], f["file"])
            self.assertEqual(loc["region"]["startLine"], f["line"])
            self.assertEqual(r["partialFingerprints"]["docvaultFingerprint/v1"], f["fingerprint"])
            self.assertIn(r["level"], ("error", "warning"))
            self.assertNotIn(samples.FAKE_AWS, json.dumps(r))
            self.assertNotIn("suppressions", r)
        levels = {r["ruleId"]: r["level"] for r in run["results"]}
        self.assertEqual(levels["high_entropy"], "warning")
        self.assertEqual(levels["private_key"], "error")
        self.assertTrue(run["invocations"][0]["executionSuccessful"])

    def test_sarif_marks_suppressed_and_errors(self):
        (self.inp / "ok.txt").write_text(f"k {samples.FAKE_AWS} docvault:ignore\n", encoding="utf-8")
        (self.inp / "bad.docx").write_bytes(b"nope")
        s = pipeline.run(self.inp, self.out)
        log = sarif.to_sarif(s)
        sup = [r for r in log["runs"][0]["results"] if "suppressions" in r]
        self.assertEqual(len(sup), 1)
        self.assertEqual(sup[0]["suppressions"][0]["kind"], "inSource")
        inv = log["runs"][0]["invocations"][0]
        self.assertFalse(inv["executionSuccessful"])
        self.assertIn("bad.docx", inv["toolExecutionNotifications"][0]["message"]["text"])

    def test_cli_exit_codes(self):
        base = self.tmp / "base.json"
        code, out, _ = self.cli("convert", str(self.inp), str(self.out))
        self.assertEqual(code, 0)
        code, _, _ = self.cli("convert", str(self.inp), str(self.out), "--fail-on-findings")
        self.assertEqual(code, 3)
        code, _, _ = self.cli("convert", str(self.inp), str(self.out), "--fail-on-findings",
                              "--baseline", str(base), "--update-baseline")
        self.assertEqual(code, 0)
        code, out, _ = self.cli("convert", str(self.inp), str(self.out), "--fail-on-findings",
                                "--baseline", str(base))
        self.assertEqual(code, 0)
        self.assertIn("Suppressed: 5 (inline 0, baseline 5)", out)
        (self.inp / "new.txt").write_text(f"k {samples.FAKE_AWS}\n", encoding="utf-8")
        code, _, _ = self.cli("convert", str(self.inp), str(self.out), "--fail-on-findings",
                              "--baseline", str(base))
        self.assertEqual(code, 3)

    def test_cli_error_and_usage_codes(self):
        (self.inp / "bad.docx").write_bytes(b"nope")
        code, _, _ = self.cli("convert", str(self.inp), str(self.out), "--fail-on-findings")
        self.assertEqual(code, 1)  # A conversion error wins over findings.
        code, _, err = self.cli("convert", str(self.inp), str(self.out),
                                "--baseline", str(self.tmp / "missing.json"))
        self.assertEqual(code, 2)
        self.assertIn("baseline file not found", err)
        code, _, _ = self.cli("convert", str(self.inp), str(self.out), "--update-baseline")
        self.assertEqual(code, 2)

    def test_cli_writes_sarif_and_incremental(self):
        sar = self.tmp / "s.sarif"
        self.cli("convert", str(self.inp), str(self.out), "--incremental", "--sarif", str(sar))
        self.assertTrue(sar.exists())
        _, out, _ = self.cli("convert", str(self.inp), str(self.out), "--incremental")
        self.assertIn("Converted 0 files", out)
        self.assertIn("Incremental: unchanged 7, removed 0", out)


def make_bomb(path, name="word/document.xml", size=3 * 1024 * 1024, extra=None):
    """A docx whose document part is highly compressible zeros."""
    files = {name: b"0" * size}
    files.update(extra or {})
    samples._zip(path, files)


class ZipGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()

    def test_high_ratio_entry_is_refused(self):
        p = self.tmp / "bomb.docx"
        make_bomb(p)
        with self.assertRaises(convert.ZipBombError) as cm:
            convert.docx_to_md(p)
        self.assertIn("compression ratio", str(cm.exception))

    def test_total_size_limit(self):
        p = self.tmp / "big.docx"
        samples.make_docx(p, [(None, "x" * 5000)])
        with self.assertRaises(convert.ZipBombError) as cm:
            convert.docx_to_md(p, {"max_unzipped": 1000})
        self.assertIn("unzipped size", str(cm.exception))

    def test_entry_count_limit(self):
        p = self.tmp / "many.docx"
        samples._zip(p, {f"f{i}.txt": b"a" for i in range(20)})
        with self.assertRaises(convert.ZipBombError):
            convert.docx_to_md(p, {"max_entries": 10})

    def test_all_zip_converters_check(self):
        for name, fn in (("a.xlsx", convert.xlsx_to_md), ("a.pptx", convert.pptx_to_md)):
            p = self.tmp / name
            make_bomb(p, "ppt/slides/slide1.xml")
            with self.assertRaises(convert.ZipBombError):
                fn(p)

    def test_normal_documents_pass_and_limit_can_be_raised(self):
        files = {p.name: p for p in samples.generate(self.tmp / "s")}
        self.assertIn("Acme", convert.docx_to_md(files["deploy_runbook.docx"]))
        p = self.tmp / "ok.docx"
        make_bomb(p, extra={"word/document.xml": (
            b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b"<w:body><w:p><w:r><w:t>hi</w:t></w:r></w:p></w:body></w:document>")})
        self.assertEqual(convert.docx_to_md(p), "hi")  # The small real part replaces the zeros.
        q = self.tmp / "pad.docx"
        samples._zip(q, {"word/document.xml": files_xml(), "word/pad.bin": b"0" * 3 * 1024 * 1024})
        with self.assertRaises(convert.ZipBombError):
            convert.docx_to_md(q)
        self.assertEqual(convert.docx_to_md(q, {"max_ratio": 100000}), "hi")

    def test_false_header_size_cannot_force_a_big_read(self):
        import struct
        p = self.tmp / "liar.docx"
        make_bomb(p, size=300000)
        b = bytearray(p.read_bytes())
        i = b.index(b"PK")
        struct.pack_into("<I", b, i + 24, 1000)  # Central directory says 1000 bytes.
        p.write_bytes(bytes(b))
        with zipfile.ZipFile(p) as z:
            with self.assertRaises(zipfile.BadZipFile):
                z.read("word/document.xml")  # Python stops at 1000 bytes and fails the CRC.

    def test_pipeline_records_the_bomb_and_continues(self):
        (self.tmp / "in").mkdir()
        make_bomb(self.tmp / "in" / "bomb.docx")
        (self.tmp / "in" / "ok.txt").write_text("fine", encoding="utf-8")
        s = pipeline.run(self.tmp / "in", self.tmp / "out")
        self.assertEqual([e["file"] for e in s["errors"]], ["bomb.docx"])
        self.assertIn("ZipBombError", s["errors"][0]["error"])
        self.assertEqual([c["source"] for c in s["converted"]], ["ok.txt"])
        self.assertFalse((self.tmp / "out" / "bomb.docx.md").exists())

    def test_cli_limit_flags(self):
        (self.tmp / "in").mkdir()
        samples.make_docx(self.tmp / "in" / "a.docx", [(None, "x" * 5000)])
        args = ["convert", str(self.tmp / "in"), str(self.tmp / "o")]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(args), 0)
            self.assertEqual(cli.main(args + ["--max-unzipped-mb", "1"]), 0)
        # Limits reach the converter: a 0 MB limit refuses the document.
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(args + ["--max-unzipped-mb", "0"]), 1)
        self.assertIn("ZipBombError", buf.getvalue())


def files_xml():
    return (b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            b"<w:body><w:p><w:r><w:t>hi</w:t></w:r></w:p></w:body></w:document>")


class ParallelTests(unittest.TestCase):
    def test_parallel_output_equals_serial_output(self):
        tmp = tmpdir()
        samples.generate(tmp / "in", extras=True)
        for i in range(12):  # More files than workers, so the work really splits.
            (tmp / "in" / f"n{i:02d}.txt").write_text(f"note {i} [[n{(i + 1) % 12:02d}]] #t{i % 3}\n"
                                                      + (samples.FAKE_AWS if i % 4 == 0 else ""),
                                                      encoding="utf-8")
        a = pipeline.run(tmp / "in", tmp / "serial", max_chars=8000, jobs=1)
        b = pipeline.run(tmp / "in", tmp / "par", max_chars=8000, jobs=4)
        self.assertEqual(vault_bytes(tmp / "serial"), vault_bytes(tmp / "par"))
        self.assertEqual(a, b)
        sources = [c["source"] for c in b["converted"]]
        self.assertEqual(sources, sorted(sources))
        self.assertEqual(len(sources), 21)

    def test_parallel_errors_keep_order_and_run_continues(self):
        tmp = tmpdir()
        (tmp / "in").mkdir()
        for name in ("c.docx", "a.docx"):
            (tmp / "in" / name).write_bytes(b"nope")
        (tmp / "in" / "b.txt").write_text("ok", encoding="utf-8")
        s = pipeline.run(tmp / "in", tmp / "out", jobs=3)
        self.assertEqual([e["file"] for e in s["errors"]], ["a.docx", "c.docx"])
        self.assertEqual([c["source"] for c in s["converted"]], ["b.txt"])

    def test_parallel_incremental(self):
        tmp = tmpdir()
        samples.generate(tmp / "in")
        pipeline.run(tmp / "in", tmp / "out", incremental=True, jobs=2)
        (tmp / "in" / "finance" / "vendors.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        s = pipeline.run(tmp / "in", tmp / "out", incremental=True, jobs=2)
        self.assertEqual([c["source"] for c in s["converted"]], ["finance/vendors.csv"])

    def test_jobs_below_one_runs_serial(self):
        tmp = tmpdir()
        samples.generate(tmp / "in")
        s = pipeline.run(tmp / "in", tmp / "out", jobs=0)
        self.assertEqual(len(s["converted"]), 7)


if __name__ == "__main__":
    unittest.main()
