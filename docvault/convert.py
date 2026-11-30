"""Convert office documents to Markdown. Standard library only."""
import csv
import io
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def md_table(rows):
    """Render a list of rows as a Markdown table. The first row is the header."""
    rows = [[str(c).replace("|", "\\|").replace("\n", " ") for c in r] for r in rows if r]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


def _read(z, name):
    return ET.fromstring(z.read(name))


def _w_text(p):
    """Join the text runs of one Word paragraph."""
    parts = []
    for el in p.iter():
        if el.tag == W + "t":
            parts.append(el.text or "")
        elif el.tag == W + "tab":
            parts.append("\t")
        elif el.tag == W + "br":
            parts.append("\n")
    return "".join(parts)


def docx_to_md(path):
    with zipfile.ZipFile(path) as z:
        body = _read(z, "word/document.xml").find(W + "body")
    blocks = []
    for el in body:
        if el.tag == W + "p":
            text = _w_text(el).strip()
            if not text:
                continue
            style = el.find(f"{W}pPr/{W}pStyle")
            val = style.get(W + "val", "") if style is not None else ""
            m = re.match(r"(?i)heading\s*(\d)", val)
            if m:
                text = "#" * min(int(m.group(1)), 6) + " " + text
            elif el.find(f"{W}pPr/{W}numPr") is not None:
                text = "- " + text
            blocks.append(text)
        elif el.tag == W + "tbl":
            rows = [[_w_text(tc).strip() for tc in tr.findall(W + "tc")]
                    for tr in el.findall(W + "tr")]
            blocks.append(md_table(rows))
    return "\n\n".join(b for b in blocks if b)


def _shared_strings(z):
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    root = _read(z, "xl/sharedStrings.xml")
    return ["".join(t.text or "" for t in si.iter(S + "t")) for si in root.findall(S + "si")]


def _col_index(ref):
    letters = re.match(r"[A-Z]+", ref).group(0)
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n - 1


def xlsx_to_md(path):
    with zipfile.ZipFile(path) as z:
        shared = _shared_strings(z)
        rels = {r.get("Id"): r.get("Target")
                for r in _read(z, "xl/_rels/workbook.xml.rels").findall(PR + "Relationship")}
        sheets = _read(z, "xl/workbook.xml").find(S + "sheets")
        blocks = []
        for sh in sheets:
            target = rels[sh.get(R + "id")].lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            rows = []
            for row in _read(z, target).iter(S + "row"):
                cells = {}
                for c in row.findall(S + "c"):
                    t = c.get("t")
                    v = c.find(S + "v")
                    if t == "inlineStr":
                        val = "".join(x.text or "" for x in c.iter(S + "t"))
                    elif v is None:
                        val = ""
                    elif t == "s":
                        val = shared[int(v.text)]
                    else:
                        val = v.text or ""
                    cells[_col_index(c.get("r"))] = val
                if cells:
                    rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            blocks.append(f"## {sh.get('name')}\n\n{md_table(rows)}")
    return "\n\n".join(blocks)


def pptx_to_md(path):
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)]
        names.sort(key=lambda n: int(re.search(r"(\d+)\.xml", n).group(1)))
        blocks = []
        for i, name in enumerate(names, 1):
            paras = []
            for p in _read(z, name).iter(A + "p"):
                text = "".join(t.text or "" for t in p.iter(A + "t")).strip()
                if text:
                    paras.append(text)
            title = paras[0] if paras else "(empty)"
            body = "\n".join("- " + p for p in paras[1:])
            blocks.append(f"## Slide {i}: {title}\n\n{body}".rstrip())
    return "\n\n".join(blocks)


def csv_to_md(path):
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    return md_table(list(csv.reader(io.StringIO(text))))


def txt_to_md(path):
    return Path(path).read_text(encoding="utf-8-sig", errors="replace").strip()


class _Html(HTMLParser):
    SKIP = {"script", "style", "head"}

    def __init__(self):
        super().__init__()
        self.out, self.skip, self.rows, self.row, self.cell = [], 0, None, None, None

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n" + "#" * int(tag[1]) + " ")
        elif tag in ("p", "div"):
            self.out.append("\n\n")
        elif tag == "br":
            self.out.append("\n")
        elif tag == "li":
            self.out.append("\n- ")
        elif tag == "table":
            self.rows = []
        elif tag == "tr" and self.rows is not None:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip -= 1
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(" ".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.rows.append(self.row)
            self.row = None
        elif tag == "table" and self.rows is not None:
            self.out.append("\n\n" + md_table(self.rows) + "\n\n")
            self.rows = None

    def handle_data(self, data):
        if self.skip:
            return
        if self.cell is not None:
            self.cell.append(data)
        elif self.rows is None:
            self.out.append(data)


def html_to_md(path):
    p = _Html()
    p.feed(Path(path).read_text(encoding="utf-8-sig", errors="replace"))
    text = "".join(p.out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


CONVERTERS = {".docx": docx_to_md, ".xlsx": xlsx_to_md, ".pptx": pptx_to_md,
              ".csv": csv_to_md, ".txt": txt_to_md, ".html": html_to_md, ".htm": html_to_md}
