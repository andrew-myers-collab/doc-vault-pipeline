"""Generate synthetic sample documents. All secrets here are fake and planted on purpose."""
import random
import zipfile
from datetime import date, datetime
from email.message import EmailMessage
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
    """Write a zip with a fixed timestamp, so the same input gives the same bytes."""
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            info = zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)


def make_docx(path, paragraphs, table=None, header=None, footer=None):
    """paragraphs: list of (style or None, text). header and footer: text or None."""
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
    files = {"word/document.xml":
             f'<?xml version="1.0" encoding="UTF-8"?><w:document {ns}><w:body>{body}</w:body></w:document>'}
    for kind, text in (("header", header), ("footer", footer)):
        if text:
            tag = "hdr" if kind == "header" else "ftr"
            files[f"word/{kind}1.xml"] = (
                f'<?xml version="1.0" encoding="UTF-8"?><w:{tag} {ns}>'
                f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p></w:{tag}>")
    _zip(path, files)


class Fmt:
    """A numeric cell with a custom number format code, for example 'dd/mm/yyyy'."""

    def __init__(self, serial, code):
        self.serial, self.code = serial, code


def make_xlsx(path, sheets, date1904=False):
    """sheets: {name: rows}. Text cells use inline strings; numbers stay numeric.

    A date or datetime value is stored as a serial number with a date style.
    A Fmt value is stored with its own number format."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    rns = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    base = datetime(1904, 1, 1) if date1904 else datetime(1899, 12, 30)
    codes = []  # Custom format codes. Style index is 3 + position.
    files, sheet_tags, rel_tags, styled = {}, "", "", False
    for i, (name, rows) in enumerate(sheets.items(), 1):
        xml = ""
        for r, row in enumerate(rows, 1):
            cells = ""
            for c, val in enumerate(row):
                ref = f"{chr(65 + c)}{r}"
                if isinstance(val, Fmt):
                    if val.code not in codes:
                        codes.append(val.code)
                    cells += f'<c r="{ref}" s="{3 + codes.index(val.code)}"><v>{val.serial}</v></c>'
                    styled = True
                elif isinstance(val, datetime):
                    serial = (val - base).total_seconds() / 86400
                    cells += f'<c r="{ref}" s="2"><v>{serial:.10f}</v></c>'
                    styled = True
                elif isinstance(val, date):
                    days = (datetime(val.year, val.month, val.day) - base).days
                    cells += f'<c r="{ref}" s="1"><v>{days}</v></c>'
                    styled = True
                elif isinstance(val, (int, float)):
                    cells += f'<c r="{ref}"><v>{val}</v></c>'
                else:
                    cells += f'<c r="{ref}" t="inlineStr"><is><t>{escape(val)}</t></is></c>'
            xml += f'<row r="{r}">{cells}</row>'
        files[f"xl/worksheets/sheet{i}.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><worksheet {ns}><sheetData>{xml}</sheetData></worksheet>')
        sheet_tags += f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        rel_tags += (f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/'
                     f'officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>')
    if styled:
        fmts = "".join(f'<numFmt numFmtId="{164 + k}" formatCode="{escape(code, {'"': '&quot;'})}"/>'
                       for k, code in enumerate(codes))
        xfs = ['<xf numFmtId="0"/>', '<xf numFmtId="14"/>', '<xf numFmtId="22"/>']
        xfs += [f'<xf numFmtId="{164 + k}"/>' for k in range(len(codes))]
        files["xl/styles.xml"] = (
            f'<?xml version="1.0" encoding="UTF-8"?><styleSheet {ns}>'
            f'<numFmts count="{len(codes)}">{fmts}</numFmts>'
            f'<cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs></styleSheet>')
        rel_tags += ('<Relationship Id="rIdStyles" Type="http://schemas.openxmlformats.org/'
                     'officeDocument/2006/relationships/styles" Target="styles.xml"/>')
    pr = '<workbookPr date1904="1"/>' if date1904 else ""
    files["xl/workbook.xml"] = (f'<?xml version="1.0" encoding="UTF-8"?><workbook {ns} {rns}>'
                                f"{pr}<sheets>{sheet_tags}</sheets></workbook>")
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


def make_eml(path, subject, sender, to, body, html=None, attachments=()):
    """Write a simple email. attachments: list of (file name, bytes). body or html may be None."""
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = subject, sender, to
    msg["Date"] = "Mon, 02 Mar 2026 09:30:00 +0000"
    if body is not None:
        msg.set_content(body)
        if html:
            msg.add_alternative(html, subtype="html")
    else:
        msg.set_content(html, subtype="html")
    for name, data in attachments:
        msg.add_attachment(data, maintype="application", subtype="octet-stream", filename=name)
    Path(path).write_bytes(msg.as_bytes())


def generate(out_dir, extras=False):
    """Write the sample folder. Return the list of files created.

    extras: also write an email and a note that show links, tags and inline suppression."""
    out = Path(out_dir)
    (out / "engineering").mkdir(parents=True, exist_ok=True)
    (out / "finance").mkdir(exist_ok=True)
    make_docx(out / "engineering" / "deploy_runbook.docx", [
        ("Heading1", "Acme Distribution Deploy Runbook"),
        (None, "Run the nightly sync for DEMO-1001 after the batch window."),
        ("Heading2", "Credentials"),
        (None, f"Service account key: {FAKE_AWS}"),
        (None, f"Connection: {FAKE_CONN}"),
    ], table=[["Step", "Owner"], ["Stage build", "Team A"], ["Run smoke test", "Team B"]],
        header="Acme Distribution - Internal Use", footer="Confidential - DEMO-1001 draft")
    make_xlsx(out / "finance" / "budget.xlsx", {
        "Q1": [["Item", "Cost"], ["Pallets", 1200], ["Labels", 340.5]],
        "Notes": [["Key", "Value"], ["api_token", FAKE_BEARER]],
        "Dates": [["Event", "Date"], ["Kickoff", date(2026, 1, 15)],
                  ["Go live", datetime(2026, 3, 2, 9, 30)]],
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
    if extras:
        make_eml(out / "engineering" / "thread.eml", "Q1 vendor review", "ana@example.test",
                 "team@example.test",
                 "Hi team,\n\nPlease check [the budget](../finance/budget.xlsx) before Friday.\n"
                 "The steps are in [[deploy_runbook.docx]].\n\nTags: #vendor-review #q1-planning\n")
        (out / "engineering" / "legacy_notes.txt").write_text(
            "Old notes. See [[thread.eml]] and [[missing_page]]. #vendor-review\n"
            f"Legacy key, already rotated: {FAKE_AWS}  docvault:ignore\n", encoding="utf-8")
    return sorted(p for p in out.rglob("*") if p.is_file())
