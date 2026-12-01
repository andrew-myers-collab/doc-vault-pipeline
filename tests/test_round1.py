"""Tests for Word links, footnotes and comments, Excel formulas and formats, PowerPoint notes,
email attachments and Word content controls."""
import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from docvault import __main__ as cli
from docvault import convert, links, pipeline, samples


def tmpdir():
    return Path(tempfile.mkdtemp())


W_NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def sdt(inner):
    return f"<w:sdt><w:sdtPr/><w:sdtContent>{inner}</w:sdtContent></w:sdt>"


def para(text):
    return f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"


class WordPartsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.p = self.tmp / "a.docx"

    def test_hyperlink_appears_and_feeds_the_link_index(self):
        samples.make_docx(self.p, [(None, "Intro")],
                          links=[("Design wiki", "https://wiki.example.test/page")])
        md = convert.docx_to_md(self.p)
        self.assertIn("[Design wiki](https://wiki.example.test/page)", md)
        self.assertIn({"kind": "external", "target": "https://wiki.example.test/page"},
                      links.extract_links(md))

    def test_credential_in_url_is_dropped_from_the_index(self):
        url = "https://demo_user:Secr3tPass@wiki.example.test/x?token=abc123"
        samples.make_docx(self.p, [(None, "Intro")], links=[("Wiki", url)])
        out = self.tmp / "out"
        pipeline.run(self.tmp, out)
        index = (out / "links.json").read_text(encoding="utf-8")
        self.assertIn("https://wiki.example.test/x", index)
        self.assertNotIn("Secr3tPass", index)
        self.assertNotIn("abc123", index)
        self.assertNotIn("Secr3tPass", (out / "links.md").read_text(encoding="utf-8"))

    def test_footnote(self):
        samples.make_docx(self.p, [(None, "Body")], footnotes=["First note.", "Second note."])
        md = convert.docx_to_md(self.p)
        self.assertIn("## Footnotes\n\n1. First note.\n2. Second note.", md)
        self.assertNotIn("separator", md)

    def test_comment(self):
        samples.make_docx(self.p, [(None, "Body")], comments=[("Reviewer A", "Check this.")])
        md = convert.docx_to_md(self.p)
        self.assertIn("## Comments\n\n- Reviewer A: Check this.", md)

    def test_no_comments_option(self):
        samples.make_docx(self.p, [(None, "Body")], comments=[("Reviewer A", "Check this.")],
                          footnotes=["A note."])
        md = convert.docx_to_md(self.p, comments=False)
        self.assertNotIn("Comments", md)
        self.assertNotIn("Check this", md)
        self.assertIn("A note.", md)  # Footnotes stay.
        out = self.tmp / "out"
        pipeline.run(self.tmp, out, comments=False)
        self.assertNotIn("Check this", (out / "a.docx.md").read_text(encoding="utf-8"))
        self.assertIn("Check this", self.run_default(self.tmp / "out2"))

    def run_default(self, out):
        pipeline.run(self.tmp, out)
        return (out / "a.docx.md").read_text(encoding="utf-8")

    def test_file_without_these_parts_is_unchanged(self):
        samples.make_docx(self.p, [("Heading1", "Title"), (None, "Text")],
                          table=[["a", "b"], ["1", "2"]], header="Head", footer="Foot")
        md = convert.docx_to_md(self.p)
        self.assertEqual(md, "> Header: Head\n\n# Title\n\nText\n\n| a | b |\n| --- | --- |\n"
                             "| 1 | 2 |\n\n> Footer: Foot")

    def test_secret_in_a_comment_is_found(self):
        samples.make_docx(self.p, [(None, "Body")],
                          comments=[("Reviewer A", f"Use key {samples.FAKE_AWS} for the test.")])
        s = pipeline.run(self.tmp, self.tmp / "out")
        self.assertEqual([x["kind"] for x in s["findings"]], ["cloud_access_key"])

    def test_hyperlink_in_a_table_cell(self):
        cell = ('<w:tbl><w:tr><w:tc><w:p><w:hyperlink r:id="rIdL1"><w:r><w:t>cell</w:t></w:r>'
                "</w:hyperlink></w:p></w:tc></w:tr></w:tbl>")
        samples.make_docx(self.p, [(None, "Body")], links=[("x", "https://a.example.test")],
                          raw_body=cell)
        self.assertIn("| [cell](https://a.example.test) |", convert.docx_to_md(self.p))


class ContentControlTests(unittest.TestCase):
    def setUp(self):
        self.p = tmpdir() / "a.docx"

    def test_table_in_sdt(self):
        tbl = "<w:tbl><w:tr><w:tc>" + para("h1") + "</w:tc><w:tc>" + para("h2") + "</w:tc></w:tr>" \
              "<w:tr><w:tc>" + para("a") + "</w:tc><w:tc>" + para("b") + "</w:tc></w:tr></w:tbl>"
        samples.make_docx(self.p, [], raw_body=sdt(tbl))
        self.assertEqual(convert.docx_to_md(self.p), "| h1 | h2 |\n| --- | --- |\n| a | b |")

    def test_paragraph_in_sdt(self):
        samples.make_docx(self.p, [(None, "Before")], raw_body=sdt(para("Inside")) + para("After"))
        self.assertEqual(convert.docx_to_md(self.p), "Before\n\nInside\n\nAfter")

    def test_nested_sdt(self):
        tbl = "<w:tbl><w:tr><w:tc>" + para("deep") + "</w:tc></w:tr></w:tbl>"
        samples.make_docx(self.p, [], raw_body=sdt(sdt(para("outer") + sdt(tbl))))
        self.assertEqual(convert.docx_to_md(self.p), "outer\n\n| deep |\n| --- |")


class ExcelFormatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.p = self.tmp / "a.xlsx"

    def cells(self, row, **kw):
        samples.make_xlsx(self.p, {"S": [["h"] * len(row), row]})
        return convert.xlsx_to_md(self.p, **kw).split("\n")[-1]

    def test_formula_shown(self):
        row = self.cells([samples.Formula(30, "A2+B2"), samples.Formula("ab", 'CONCAT("a","b")')],
                         formulas=True)
        self.assertEqual(row, '| 30 (=A2+B2) | ab (=CONCAT("a","b")) |')

    def test_formula_off_by_default(self):
        row = self.cells([samples.Formula(30, "A2+B2"), 5])
        self.assertEqual(row, "| 30 | 5 |")

    def test_percent(self):
        row = self.cells([samples.Fmt(0.125, 10), samples.Fmt(0.5, 9), samples.Fmt(0.256, "0.0%")])
        self.assertEqual(row, "| 12.50% | 50% | 25.6% |")

    def test_currency(self):
        row = self.cells([samples.Fmt(1234.5, 7), samples.Fmt(0.005, 44), samples.Fmt(1000000, 5)])
        self.assertEqual(row, "| $1,234.50 | $0.01 | $1,000,000.00 |")

    def test_elapsed_hours_over_24(self):
        row = self.cells([samples.Fmt(1.5, "[h]:mm"), samples.Fmt(0.25, "[h]:mm:ss"),
                          samples.Fmt(2.0833333333, "[h]:mm")])
        self.assertEqual(row, "| 36:00:00 | 6:00:00 | 50:00:00 |")

    def test_negative_number(self):
        row = self.cells([samples.Fmt(-1234.5, 7), samples.Fmt(-0.05, 9), samples.Fmt(-0.5, "[h]:mm"),
                          samples.Fmt(-0.001, 9)])
        self.assertEqual(row, "| -$1,234.50 | -5% | -12:00:00 | 0% |")

    def test_general_is_unchanged(self):
        row = self.cells([1234.5, samples.Fmt(0.125, "General"), samples.Fmt(7, "#,##0.00"), 3])
        self.assertEqual(row, "| 1234.5 | 0.125 | 7 | 3 |")

    def test_pipeline_and_cli_option(self):
        samples.make_xlsx(self.p, {"S": [["t"], [samples.Formula(3, "1+2")]]})
        pipeline.run(self.tmp, self.tmp / "off")
        self.assertNotIn("=1+2", (self.tmp / "off" / "a.xlsx.md").read_text(encoding="utf-8"))
        pipeline.run(self.tmp, self.tmp / "on", xlsx_formulas=True)
        self.assertIn("3 (=1+2)", (self.tmp / "on" / "a.xlsx.md").read_text(encoding="utf-8"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["convert", str(self.tmp), str(self.tmp / "cli"),
                                       "--xlsx-formulas"]), 0)
        self.assertIn("3 (=1+2)", (self.tmp / "cli" / "a.xlsx.md").read_text(encoding="utf-8"))


class PowerPointNotesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.p = self.tmp / "a.pptx"

    def test_notes_appear(self):
        samples.make_pptx(self.p, [["Title", "Point"]], notes=[["First note.", "Second note."]])
        md = convert.pptx_to_md(self.p)
        self.assertEqual(md, "## Slide 1: Title\n\n- Point\n\n### Notes\n\nFirst note.\nSecond note.")

    def test_slide_without_notes_is_unchanged(self):
        samples.make_pptx(self.p, [["Title", "Point"], ["Two"]])
        self.assertEqual(convert.pptx_to_md(self.p), "## Slide 1: Title\n\n- Point\n\n## Slide 2: Two")
        self.assertNotIn("Notes", convert.pptx_to_md(self.p))

    def test_scanner_finds_a_secret_in_notes(self):
        samples.make_pptx(self.p, [["Title"]], notes=[[f"Key: {samples.FAKE_AWS}"]])
        s = pipeline.run(self.tmp, self.tmp / "out")
        self.assertEqual([x["kind"] for x in s["findings"]], ["cloud_access_key"])

    def test_slide_order_is_stable(self):
        # The sample stores the notes of slide N in notesSlide(N+1). Slide 2 has none.
        samples.make_pptx(self.p, [["One"], ["Two"], ["Three"]],
                          notes=[["note one"], None, ["note three"]])
        md = convert.pptx_to_md(self.p)
        self.assertLess(md.index("## Slide 1"), md.index("note one"))
        self.assertLess(md.index("note one"), md.index("## Slide 2"))
        self.assertLess(md.index("## Slide 2"), md.index("## Slide 3"))
        self.assertLess(md.index("## Slide 3"), md.index("note three"))
        self.assertEqual(md.count("### Notes"), 2)
        self.assertNotIn("\n2\n", md)  # The slide-number placeholder is skipped.
        self.assertNotIn("\n3\n", md)


class EmailAttachmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tmpdir()
        self.p = self.tmp / "a.eml"

    def make(self, attachments):
        samples.make_eml(self.p, "Hi", "a@example.test", "b@example.test", "Body.",
                         attachments=attachments)

    def test_text_attachment_included(self):
        self.make([("notes.txt", b"Line one.\nLine two."), ("data.csv", b"a,b\n1,2\n")])
        md = convert.eml_to_md(self.p, attachments=True)
        self.assertIn("### Attachment: notes.txt\n\nLine one.\nLine two.", md)
        self.assertIn("### Attachment: data.csv\n\n| a | b |\n| --- | --- |\n| 1 | 2 |", md)
        self.assertIn("- notes.txt (application/octet-stream, 19 bytes)", md)

    def test_binary_is_listed_only(self):
        self.make([("photo.png", b"\x89PNG\x00\x01SECRETBYTES")])
        md = convert.eml_to_md(self.p, attachments=True)
        self.assertIn("- photo.png (application/octet-stream, 17 bytes)", md)
        self.assertNotIn("### Attachment", md)
        self.assertNotIn("SECRETBYTES", md)

    def test_size_cap(self):
        big = b"x" * (convert.EML_ATTACH_MAX + 1)
        ok = b"y" * convert.EML_ATTACH_MAX
        self.make([("big.txt", big), ("edge.txt", ok)])
        md = convert.eml_to_md(self.p, attachments=True)
        self.assertNotIn("### Attachment: big.txt", md)
        self.assertIn("big.txt (application/octet-stream, 204801 bytes, not read: over 200 KB)", md)
        self.assertIn("### Attachment: edge.txt", md)

    def test_default_off(self):
        self.make([("notes.txt", b"Secret line.")])
        md = convert.eml_to_md(self.p)
        self.assertNotIn("Secret line", md)
        self.assertEqual(md.splitlines()[-1], "- notes.txt (application/octet-stream)")

    def test_secret_in_attachment_found_and_no_extra_file(self):
        self.make([("notes.json", json.dumps({"key": samples.FAKE_AWS}).encode())])
        out = self.tmp / "out"
        s = pipeline.run(self.tmp, out, eml_attachments=True)
        self.assertEqual([x["kind"] for x in s["findings"]], ["cloud_access_key"])
        self.assertEqual(pipeline.run(self.tmp, self.tmp / "off")["findings"], [])
        names = sorted(f.name for f in out.rglob("*") if f.is_file() and f.suffix != ".json")
        self.assertNotIn("notes.json", names)
        self.assertEqual(names, ["a.eml.md", "findings.md", "links.md"])


class OptionManifestTests(unittest.TestCase):
    def test_changed_option_converts_again_and_default_keeps_old_manifest(self):
        tmp = tmpdir()
        samples.make_docx(tmp / "a.docx", [(None, "Body")], comments=[("R", "Note.")])
        out = tmp / "out"
        pipeline.run(tmp, out, incremental=True)
        self.assertEqual(pipeline.run(tmp, out, incremental=True)["converted"], [])
        s = pipeline.run(tmp, out, incremental=True, comments=False)
        self.assertEqual(len(s["converted"]), 1)
        self.assertNotIn("Note.", (out / "a.docx.md").read_text(encoding="utf-8"))
        manifest = json.loads((out / pipeline.MANIFEST).read_text(encoding="utf-8"))
        self.assertEqual(manifest["settings"], {"max_chars": 20000, "comments": False})

    def test_rich_samples_for_the_demo(self):
        tmp = tmpdir()
        samples.generate(tmp / "in", rich=True)
        out = tmp / "out"
        pipeline.run(tmp / "in", out, xlsx_formulas=True, eml_attachments=True)
        text = {p.name: p.read_text(encoding="utf-8") for p in out.rglob("*.md")}
        self.assertIn("[Design wiki](https://wiki.example.test/demo-1002)", text["design_review.docx.md"])
        self.assertIn("## Footnotes", text["design_review.docx.md"])
        self.assertIn("- Reviewer A: Check the sizing", text["design_review.docx.md"])
        self.assertIn("| Pallets | 12.50% | $1,234.50 | 1388.81 (=C2*(1+B2)) |", text["forecast.xlsx.md"])
        self.assertIn("| Hours |  | 36:00:00 |  |", text["forecast.xlsx.md"])
        self.assertIn("Say that the pilot is small.", text["review_deck.pptx.md"])
        self.assertIn("### Attachment: pilot.csv", text["handoff.eml.md"])


if __name__ == "__main__":
    unittest.main()
