"""Tests for the .pdf, .doc, .xls and .ppt converters."""
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from docvault import pipeline


def make_pdf(path, lines):
    """Write a one-page PDF with a text layer. An empty list gives a page with no text."""
    text = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({t}) Tj T*" for t in lines) + " ET"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text.encode()),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    Path(path).write_bytes(out)


@unittest.skipUnless(importlib.util.find_spec("pypdf"), "pypdf is not installed")
class PdfTest(unittest.TestCase):
    def test_text_and_secret_scan(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d, "in"), Path(d, "out")
            src.mkdir()
            make_pdf(src / "runbook.pdf", ["Deploy runbook", "Key: AKIAIOSFODNN7EXAMPLE"])
            s = pipeline.run(src, out)
            self.assertEqual(s["errors"], [])
            md = (out / "runbook.pdf.md").read_text(encoding="utf-8")
            self.assertIn("## Page 1", md)
            self.assertIn("Deploy runbook", md)
            self.assertEqual([f["kind"] for f in s["findings"]], ["cloud_access_key"])

    def test_no_text_layer_is_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d, "in"), Path(d, "out")
            src.mkdir()
            make_pdf(src / "scan.pdf", [])
            s = pipeline.run(src, out)
            self.assertEqual(s["converted"], [])
            self.assertIn("no text layer", s["errors"][0]["error"])
            self.assertFalse((out / "scan.pdf.md").exists())


def _has_office():
    if os.name != "nt":
        return False
    import winreg
    try:
        for prog in ("Word", "Excel", "PowerPoint"):
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, prog + ".Application"))
        return True
    except OSError:
        return False


# PowerShell that has Office write one real file in each old format (codes: doc 0, xls 56, ppt 1).
MAKE = r"""
$ErrorActionPreference = 'Stop'
$w = New-Object -ComObject Word.Application
$d = $w.Documents.Add(); $d.Content.Text = 'Deploy runbook. Key: AKIAIOSFODNN7EXAMPLE'
$d.SaveAs2("$dir\a.doc", 0); $d.Close(0); $w.Quit()
$x = New-Object -ComObject Excel.Application; $x.DisplayAlerts = $false
$b = $x.Workbooks.Add(); $c = $b.Worksheets.Item(1).Cells
$c.Item(1, 1).Value2 = 'vendor'; $c.Item(2, 1).Value2 = 'Acme Supply'
$b.SaveAs("$dir\b.xls", 56); $b.Close($false); $x.Quit()
$had = @(Get-Process POWERPNT -ErrorAction SilentlyContinue).Count
$p = New-Object -ComObject PowerPoint.Application
$pr = $p.Presentations.Add(0); $s = $pr.Slides.Add(1, 2)
$s.Shapes.Item(1).TextFrame.TextRange.Text = 'Kickoff'
$s.Shapes.Item(2).TextFrame.TextRange.Text = 'Point one'
$pr.SaveAs("$dir\c.ppt", 1); $pr.Close(); if ($had -eq 0) { $p.Quit() }
"""


@unittest.skipUnless(_has_office(), "Microsoft Office is not installed")
class LegacyOfficeTest(unittest.TestCase):
    def test_doc_xls_ppt(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            src, out = Path(d, "in"), Path(d, "out")
            src.mkdir()
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            f"$dir = '{src}'\n" + MAKE], check=True, capture_output=True)
            s = pipeline.run(src, out)
            self.assertEqual(s["errors"], [])
            self.assertEqual([c["source"] for c in s["converted"]], ["a.doc", "b.xls", "c.ppt"])
            self.assertIn("Deploy runbook", (out / "a.doc.md").read_text(encoding="utf-8"))
            self.assertIn("| Acme Supply |", (out / "b.xls.md").read_text(encoding="utf-8"))
            ppt = (out / "c.ppt.md").read_text(encoding="utf-8")
            self.assertIn("## Slide 1: Kickoff", ppt)
            self.assertIn("- Point one", ppt)
            self.assertEqual([(f["source"], f["kind"]) for f in s["findings"]],
                             [("a.doc", "cloud_access_key")])

    def test_damaged_file_is_an_error(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
            src, out = Path(d, "in"), Path(d, "out")
            src.mkdir()
            # The correct file signature, then no valid content.
            (src / "bad.doc").write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 2000)
            s = pipeline.run(src, out)
            self.assertEqual(s["converted"], [])
            self.assertEqual(s["errors"][0]["file"], "bad.doc")
            self.assertFalse((out / "bad.doc.md").exists())


class WalkTest(unittest.TestCase):
    def test_office_lock_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d, "in"), Path(d, "out")
            src.mkdir()
            (src / "~$plan.docx").write_bytes(b"lock")
            (src / "note.txt").write_text("hello", encoding="utf-8")
            s = pipeline.run(src, out, incremental=True)
            self.assertEqual(s["skipped"], ["~$plan.docx"])
            self.assertEqual(s["errors"], [])
            self.assertEqual(pipeline.run(src, out, incremental=True)["unchanged"],
                             [{"source": "note.txt", "outputs": 1}])


if __name__ == "__main__":
    unittest.main()
