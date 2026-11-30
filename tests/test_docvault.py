import tempfile
import unittest
from pathlib import Path

from docvault import convert, pipeline, samples
from docvault.scan import scan_text
from docvault.split import split_text


class ConverterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.files = {p.name: p for p in samples.generate(self.tmp)}

    def test_docx(self):
        md = convert.docx_to_md(self.files["deploy_runbook.docx"])
        self.assertIn("# Acme Distribution Deploy Runbook", md)
        self.assertIn("## Credentials", md)
        self.assertIn("| Stage build | Team A |", md)

    def test_xlsx(self):
        md = convert.xlsx_to_md(self.files["budget.xlsx"])
        self.assertIn("## Q1", md)
        self.assertIn("| Pallets | 1200 |", md)
        self.assertIn("## Notes", md)

    def test_pptx(self):
        md = convert.pptx_to_md(self.files["kickoff.pptx"])
        self.assertIn("## Slide 1: Project Kickoff", md)
        self.assertIn("- Goal: sync DEMO-1001 orders", md)
        self.assertIn("## Slide 2: Access", md)

    def test_csv(self):
        md = convert.csv_to_md(self.files["vendors.csv"])
        self.assertIn("| vendor | terms |", md)
        self.assertIn("| Acme Supply | Net 30 |", md)

    def test_txt(self):
        self.assertIn("Meeting notes", convert.txt_to_md(self.files["notes.txt"]))

    def test_html(self):
        md = convert.html_to_md(self.files["status.html"])
        self.assertIn("# Status", md)
        self.assertIn("- Queue empty", md)
        self.assertIn("| sync | up |", md)
        self.assertNotIn("p{}", md)  # Style content is dropped.


class SplitTests(unittest.TestCase):
    def test_short_text_stays_whole(self):
        self.assertEqual(split_text("abc", 10), ["abc"])

    def test_long_text_splits_and_keeps_content(self):
        text = "\n".join(f"line {i}" for i in range(100))
        chunks = split_text(text, 120)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 120 for c in chunks))
        self.assertEqual("\n".join(chunks), text)

    def test_single_long_line_is_cut(self):
        chunks = split_text("x" * 50, 20)
        self.assertEqual([len(c) for c in chunks], [20, 20, 10])


class DetectorTests(unittest.TestCase):
    def kinds(self, text):
        return [f["kind"] for f in scan_text(text)]

    def test_private_key(self):
        f = scan_text("a\n" + samples.fake_key() + "\nb")
        self.assertEqual([x["kind"] for x in f], ["private_key"])
        self.assertEqual(f[0]["line"], 2)
        self.assertNotIn("ABCD", f[0]["preview"])

    def test_cloud_access_key(self):
        f = scan_text(f"key {samples.FAKE_AWS} end")
        self.assertEqual([x["kind"] for x in f], ["cloud_access_key"])
        self.assertNotIn(samples.FAKE_AWS, f[0]["preview"])

    def test_connection_password(self):
        f = scan_text(samples.FAKE_CONN)
        self.assertEqual([x["kind"] for x in f], ["connection_password"])
        self.assertNotIn("Dem0P@ssw0rd", f[0]["preview"])
        self.assertEqual(self.kinds("postgres://app:hunter22@db.example.test/x"),
                         ["connection_password"])

    def test_bearer_token(self):
        f = scan_text(f"Authorization: {samples.FAKE_BEARER}")
        self.assertEqual([x["kind"] for x in f], ["bearer_token"])
        self.assertNotIn("ZmFrZS1wYXlsb2FkLW5vdC1yZWFs", f[0]["preview"])

    def test_high_entropy(self):
        f = scan_text(f"secret: {samples.FAKE_ENTROPY}")
        self.assertEqual([x["kind"] for x in f], ["high_entropy"])
        self.assertNotIn(samples.FAKE_ENTROPY, f[0]["preview"])

    def test_no_false_positives(self):
        text = ("Plain prose about DEMO-1001 and a_long_identifier_name_without_digits.\n"
                "sha256: " + "a" * 64 + "\nSee https://example.test/docs/overview-page.\n"
                "Password policy: rotate every 90 days.")
        self.assertEqual(scan_text(text), [])


class PipelineTests(unittest.TestCase):
    def test_end_to_end(self):
        tmp = Path(tempfile.mkdtemp())
        samples.generate(tmp / "in")
        s = pipeline.run(tmp / "in", tmp / "out", max_chars=8000)
        self.assertEqual(len(s["converted"]), 7)
        self.assertEqual(s["skipped"], ["engineering/image.bin"])
        self.assertEqual(s["errors"], [])
        kinds = {f["kind"] for f in s["findings"]}
        self.assertEqual(kinds, {"private_key", "cloud_access_key", "connection_password",
                                 "bearer_token", "high_entropy"})
        # Oversized file: index stub plus numbered parts.
        stub = tmp / "out" / "engineering" / "big_log.txt.md"
        parts = sorted((tmp / "out" / "engineering" / "big_log.txt.parts").glob("*.md"))
        self.assertGreater(len(parts), 1)
        self.assertEqual(parts[0].name, "big_log.txt.part01.md")
        self.assertIn("big_log.txt.part01.md", stub.read_text(encoding="utf-8"))
        # Front matter has source, hash and date.
        head = (tmp / "out" / "finance" / "vendors.csv.md").read_text(encoding="utf-8")
        for key in ("source: finance/vendors.csv", "sha256: ", "converted: "):
            self.assertIn(key, head)
        # The report holds no raw secrets.
        report = (tmp / "out" / "findings.md").read_text(encoding="utf-8")
        self.assertNotIn(samples.FAKE_AWS, report)
        self.assertNotIn("Dem0P@ssw0rd", report)

    def test_bad_file_is_reported_not_fatal(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "in").mkdir()
        (tmp / "in" / "broken.docx").write_bytes(b"not a zip")
        (tmp / "in" / "ok.txt").write_text("fine", encoding="utf-8")
        s = pipeline.run(tmp / "in", tmp / "out")
        self.assertEqual(len(s["errors"]), 1)
        self.assertEqual(len(s["converted"]), 1)


if __name__ == "__main__":
    unittest.main()
