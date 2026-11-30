"""Generate synthetic sample documents. All secrets here are fake and planted on purpose."""
import random
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

# Fake values. They match the detector shapes but open nothing.
FAKE_AWS = "AKIAIOSFODNN7EXAMPLE"
FAKE_CONN = "Server=db.example.test;Database=demo;User Id=demo_user;Password=Dem0P@ssw0rd!"
FAKE_BEARER = "Bearer eyJhbGciOiJub25lIn0.ZmFrZS1wYXlsb2FkLW5vdC1yZWFs.ZmFrZXNpZw"
FAKE_ENTROPY = "q8Zk2Lw9Xv3Rt7Yb1Nm5Hc4Jd6Fg0Sp"


def fake_key():
    rng = random.Random(1001)
    b64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    body = ["".join(rng.choice(b64) for _ in range(64)) for _ in range(4)]
    return "\n".join(["-----BEGIN RSA PRIVATE KEY-----"] + body + ["-----END RSA PRIVATE KEY-----"])


def _zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data)


def make_docx(path, paragraphs, table=None):
    """paragraphs: list of (style or None, text)."""
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = ""
    for style, text in paragraphs:
        ppr = f'<w:pPr><w:pStyle w:val="{style}"/></w:pPr>' if style else ""
        body += f"<w:p>{ppr}<w:r><w:t>{escape(text)}</w:t></w:r></w:p>"
    if table:
        body += "<w:tbl>" + "".join(
            "<w:tr>" + "".join(
                f"<w:tc><w:p><w:r><w:t>{escape(c)}</w:t></w:r></w:p></w:tc>" for c in row)
            + "</w:tr>" for row in table) + "</w:tbl>"
    _zip(path, {"word/document.xml":
                f'<?xml version="1.0" encoding="UTF-8"?><w:document {ns}><w:body>{body}</w:body></w:document>'})


def make_xlsx(path, sheets):
    """sheets: {name: rows}. Text cells use inline strings; numbers stay numeric."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rns = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    files, sheet_tags, rel_tags = {}, "", ""
    for i, (name, rows) in enumerate(sheets.items(), 1):
        xml = ""
        for r, row in enumerate(rows, 1):
            cells = ""
            for c, val in enumerate(row):
                ref = f"{chr(65 + c)}{r}"
                if isinstance(val, (int, float)):
                    cells += f'<c r="{ref}"><v>{val}</v></c>'
                else:
                    cells += f'<c r="{ref}" t="inlineStr"><is><t>{escape(val)}</t></is></c>'
            xml += f'<row r="{r}">{cells}</row>'
        files[f"xl/worksheets/sheet{i}.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><worksheet {ns}><sheetData>{xml}</sheetData></worksheet>')
        sheet_tags += f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        rel_tags += (f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/'
                     f'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
    files["xl/workbook.xml"] = (f'<?xml version="1.0" encoding="UTF-8"?><workbook {ns} {rns}>'
                                f"<sheets>{sheet_tags}</sheets></workbook>")
    files["xl/_rels/workbook.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8"?><Relationships '
        f'xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rel_tags}</Relationships>')
    _zip(path, files)


def make_pptx(path, slides):
    """slides: list of lists of strings. The first string is the title."""
    ns = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
          'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"')
    files = {}
    for i, lines in enumerate(slides, 1):
        paras = "".join(f"<a:p><a:r><a:t>{escape(t)}</a:t></a:r></a:p>" for t in lines)
        files[f"ppt/slides/slide{i}.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><p:sld {ns}><p:cSld><p:spTree><p:sp>'
            f"<p:txBody>{paras}</p:txBody></p:sp></p:spTree></p:cSld></p:sld>")
    _zip(path, files)


def generate(out_dir):
    """Write the sample folder. Return the list of files created."""
    out = Path(out_dir)
    (out / "engineering").mkdir(parents=True, exist_ok=True)
    (out / "finance").mkdir(exist_ok=True)
    make_docx(out / "engineering" / "deploy_runbook.docx", [
        ("Heading1", "Acme Distribution Deploy Runbook"),
        (None, "Run the nightly sync for DEMO-1001 after the batch window."),
        ("Heading2", "Credentials"),
        (None, f"Service account key: {FAKE_AWS}"),
        (None, f"Connection: {FAKE_CONN}"),
    ], table=[["Step", "Owner"], ["Stage build", "Team A"], ["Run smoke test", "Team B"]])
    make_xlsx(out / "finance" / "budget.xlsx", {
        "Q1": [["Item", "Cost"], ["Pallets", 1200], ["Labels", 340.5]],
        "Notes": [["Key", "Value"], ["api_token", FAKE_BEARER]],
    })
    make_pptx(out / "engineering" / "kickoff.pptx", [
        ["Project Kickoff", "Goal: sync DEMO-1001 orders", "Owner: Acme Distribution"],
        ["Access", f"Shared secret: {FAKE_ENTROPY}"],
    ])
    (out / "finance" / "vendors.csv").write_text(
        "vendor,terms\nAcme Supply,Net 30\nDemo Freight Co,Net 45\n", encoding="utf-8")
    (out / "engineering" / "notes.txt").write_text(
        "Meeting notes for the demo project.\n\nTemporary key, delete later:\n"
        + fake_key() + "\n", encoding="utf-8")
    (out / "engineering" / "status.html").write_text(
        "<html><head><title>x</title><style>p{}</style></head><body><h1>Status</h1>"
        "<p>All systems <b>nominal</b>.</p><ul><li>Queue empty</li></ul>"
        "<table><tr><th>Svc</th><th>State</th></tr><tr><td>sync</td><td>up</td></tr></table>"
        "</body></html>", encoding="utf-8")
    long_lines = [f"Log line {i}: demo event processed for DEMO-{1000 + i}." for i in range(1, 900)]
    (out / "engineering" / "big_log.txt").write_text("\n".join(long_lines), encoding="utf-8")
    (out / "engineering" / "image.bin").write_bytes(b"\x00\x01")  # Unsupported type: skipped.
    return sorted(p for p in out.rglob("*") if p.is_file())
