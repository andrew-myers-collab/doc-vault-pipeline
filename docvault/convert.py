"""Convert office documents to Markdown. Standard library only."""
import csv
import io
import posixpath
import re
import zipfile
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"

# Zip-bomb limits. Sizes use the uncompressed sizes that the zip directory declares.
DEFAULT_LIMITS = {
    "max_unzipped": 256 * 1024 * 1024,  # Total uncompressed bytes per archive.
    "max_ratio": 200,                   # Uncompressed size / compressed size per entry.
    "ratio_min_size": 1024 * 1024,      # The ratio check skips entries smaller than this.
    "max_entries": 10000,               # Entries per archive.
}
# Parts with these extensions are opened as nested archives, one level deep.
NESTED_EXT = (".zip", ".docx", ".xlsx", ".pptx", ".docm", ".xlsm", ".pptm", ".jar")


class ZipBombError(Exception):
    """An archive breaks a size, ratio or entry-count limit."""


class SafeZip(zipfile.ZipFile):
    """A ZipFile that refuses archives that look like zip bombs before any entry is read.

    Python stops reading an entry at its declared size, so the declared sizes are a hard cap.
    """

    def __init__(self, path, limits=None):
        super().__init__(path)
        lim = {**DEFAULT_LIMITS, **(limits or {})}
        try:
            self._check(self.infolist(), lim)
            self._check_nested(lim)
        except ZipBombError:
            self.close()
            raise

    def _check_nested(self, lim):
        """Check each archive part one level deep. Its size and entries add to the totals.

        A nested archive that holds another archive part is refused (depth limit)."""
        infos = self.infolist()
        entries, total = len(infos), sum(i.file_size for i in infos)
        for info in infos:
            if not info.filename.lower().endswith(NESTED_EXT):
                continue
            try:
                inner = zipfile.ZipFile(io.BytesIO(self.read(info)))
            except zipfile.BadZipFile:
                continue  # Not a real archive. The converter never reads this part.
            with inner:
                sub = inner.infolist()
                if any(i.filename.lower().endswith(NESTED_EXT) for i in sub):
                    raise ZipBombError(f"{info.filename} holds a nested archive: "
                                       "nesting is limited to one level")
                entries += len(sub)
                total += sum(i.file_size for i in sub)
                if entries > lim["max_entries"]:
                    raise ZipBombError(f"archive has {entries} entries with nested archives, "
                                       f"limit {lim['max_entries']}")
                if total > lim["max_unzipped"]:
                    raise ZipBombError(f"unzipped size {total} bytes with nested archives is "
                                       f"over the limit of {lim['max_unzipped']} bytes")
                self._check_ratio(sub, lim, info.filename + "/")

    @staticmethod
    def _check_ratio(infos, lim, prefix=""):
        for i in infos:
            if i.file_size >= lim["ratio_min_size"]:
                ratio = i.file_size / max(i.compress_size, 1)
                if ratio > lim["max_ratio"]:
                    raise ZipBombError(f"entry {prefix}{i.filename} has compression ratio "
                                       f"{ratio:.0f}:1, limit {lim['max_ratio']}:1")

    @classmethod
    def _check(cls, infos, lim):
        if len(infos) > lim["max_entries"]:
            raise ZipBombError(f"archive has {len(infos)} entries, limit {lim['max_entries']}")
        total = sum(i.file_size for i in infos)
        if total > lim["max_unzipped"]:
            raise ZipBombError(f"unzipped size {total} bytes is over the limit "
                               f"of {lim['max_unzipped']} bytes")
        cls._check_ratio(infos, lim)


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


def _w_text(p, rels=None):
    """Join the text runs of one Word paragraph. rels maps hyperlink ids to URLs."""
    parts = []
    for el in p:
        if el.tag == W + "hyperlink" and rels and rels.get(el.get(R + "id")):
            text = _w_text(el)
            if text.strip():
                lead, trail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
                parts.append(f"{lead}[{text.strip()}]({rels[el.get(R + 'id')]}){trail}")
                continue
        elif el.tag == W + "t":
            parts.append(el.text or "")
        elif el.tag == W + "tab":
            parts.append("\t")
        elif el.tag == W + "br":
            parts.append("\n")
        parts.append(_w_text(el, rels))
    return "".join(parts)


def _docx_rels(z):
    """Hyperlink targets of the main document: {relationship id: URL}."""
    name = "word/_rels/document.xml.rels"
    if name not in z.namelist():
        return {}
    out = {}
    for r in _read(z, name).findall(PR + "Relationship"):
        if r.get("Type", "").endswith("/hyperlink") and r.get("Target"):
            url = r.get("Target").strip()
            out[r.get("Id")] = url.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
    return out


def _tbl_rows(tbl, rels=None):
    """Rows of one Word table. Merged cells keep their column. Nested tables become text."""
    rows = []
    for tr in tbl.findall(W + "tr"):
        row = []
        for tc in tr.findall(W + "tc"):
            span, continued = 1, False
            pr = tc.find(W + "tcPr")
            if pr is not None:
                gs = pr.find(W + "gridSpan")
                if gs is not None:
                    span = max(int(gs.get(W + "val", "1")), 1)
                vm = pr.find(W + "vMerge")
                continued = vm is not None and vm.get(W + "val") != "restart"
            text = "" if continued else " ".join(
                t for t in (_w_text(p, rels).strip() for p in tc.iter(W + "p")) if t)
            row += [text] + [""] * (span - 1)
        rows.append(row)
    return rows


def _docx_blocks(parent, rels=None):
    blocks = []
    for el in parent:
        if el.tag == W + "sdt":  # A content control wraps paragraphs, tables or more controls.
            content = el.find(W + "sdtContent")
            if content is not None:
                blocks += _docx_blocks(content, rels)
        elif el.tag == W + "p":
            text = _w_text(el, rels).strip()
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
            blocks.append(md_table(_tbl_rows(el, rels)))
    return blocks


def _docx_notes(z, kind):
    """Header or footer text as quoted lines. Identical text in several files appears once."""
    names = [n for n in z.namelist() if re.fullmatch(rf"word/{kind}\d*\.xml", n)]
    names.sort(key=lambda n: int(re.search(r"(\d*)\.xml", n).group(1) or 0))
    seen, out = set(), []
    for name in names:
        text = " / ".join(t for t in (_w_text(p).strip() for p in _read(z, name).iter(W + "p"))
                          if t)
        if text and text not in seen:
            seen.add(text)
            out.append(f"> {kind.capitalize()}: {text}")
    return out


def _docx_paras(root):
    return " ".join(t for t in (_w_text(p).strip() for p in root.iter(W + "p")) if t)


def _docx_footnotes(z):
    """Footnote texts in file order. Separator notes are not text."""
    if "word/footnotes.xml" not in z.namelist():
        return []
    skip = ("separator", "continuationSeparator", "continuationNotice")
    texts = [_docx_paras(fn) for fn in _read(z, "word/footnotes.xml").findall(W + "footnote")
             if fn.get(W + "type") not in skip]
    return [f"{n}. {t}" for n, t in enumerate((t for t in texts if t), 1)]


def _docx_comments(z):
    """Comments as '- author: text' lines."""
    if "word/comments.xml" not in z.namelist():
        return []
    out = []
    for c in _read(z, "word/comments.xml").findall(W + "comment"):
        text = _docx_paras(c)
        if text:
            out.append(f"- {c.get(W + 'author') or '(unknown)'}: {text}")
    return out


def docx_to_md(path, limits=None, comments=True):
    with SafeZip(path, limits) as z:
        body = _read(z, "word/document.xml").find(W + "body")
        rels = _docx_rels(z)
        headers, footers = _docx_notes(z, "header"), _docx_notes(z, "footer")
        foot = _docx_footnotes(z)
        notes = _docx_comments(z) if comments else []
        blocks = headers + _docx_blocks(body, rels) + footers
    if foot:
        blocks.append("## Footnotes\n\n" + "\n".join(foot))
    if notes:
        blocks.append("## Comments\n\n" + "\n".join(notes))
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


# Built-in number formats that Excel treats as dates or times.
BUILTIN_DATE = {14: "date", 15: "date", 16: "date", 17: "date", 18: "time", 19: "time",
                20: "time", 21: "time", 22: "datetime", 45: "time", 46: "time", 47: "time"}
BUILTIN_DATE.update({i: "date" for i in list(range(27, 37)) + list(range(50, 59))})


def _fmt_kind(code):
    """Classify a custom number format as 'date', 'time', 'datetime' or None."""
    code = re.sub(r"\[(h+|m+|s+)\]", "h", code.split(";")[0], flags=re.I)  # Elapsed time.
    code = re.sub(r'"[^"]*"|\\.|\[[^\]]*\]|_.|\*.', "", code).lower()
    has_time = bool(re.search(r"h|s|am/pm|a/p", code))
    has_date = bool(re.search(r"[yd]", code)) or ("m" in code and not has_time)
    if has_date and has_time:
        return "datetime"
    return "date" if has_date else "time" if has_time else None


def _num_kind(fid, code):
    """Classify a number format as 'currency', 'elapsed', 'percent:N' (N decimals) or None."""
    if code is None:
        if fid in (9, 10):
            return f"percent:{0 if fid == 9 else 2}"
        return "currency" if fid in (5, 6, 7, 8, 41, 42, 43, 44) else None
    first = re.sub(r'"[^"]*"|\\.', "", code.split(";")[0])
    if re.search(r"\[h\]", first, re.I):  # Only [h]. The older [hh] rule stays a time of day.
        return "elapsed"
    if "%" in first:
        m = re.search(r"\.(0+)", first)
        return f"percent:{len(m.group(1)) if m else 0}"
    return None


def _date_styles(z):
    """For each cell style index, the kind of its number format (date, time, percent...) or None."""
    if "xl/styles.xml" not in z.namelist():
        return []
    root = _read(z, "xl/styles.xml")
    custom = {int(n.get("numFmtId")): n.get("formatCode", "") for n in root.iter(S + "numFmt")}
    xfs = root.find(S + "cellXfs")
    kinds = []
    for xf in (xfs if xfs is not None else []):
        fid = int(xf.get("numFmtId", "0"))
        code = custom.get(fid)
        kinds.append(_num_kind(fid, code) or (_fmt_kind(code) if code is not None
                                              else BUILTIN_DATE.get(fid)))
    return kinds


def _num_text(raw, kind):
    """Format a stored number as percent, currency or elapsed time. Return raw if not a number."""
    try:
        d = Decimal(raw)
    except InvalidOperation:
        return raw
    if not d.is_finite():
        return raw
    if kind == "elapsed":
        secs = int((d * 86400).to_integral_value(ROUND_HALF_UP))
        h, rest = divmod(abs(secs), 3600)
        return f"{'-' if secs < 0 else ''}{h}:{rest // 60:02d}:{rest % 60:02d}"
    if kind == "currency":
        q = d.quantize(Decimal("0.01"), ROUND_HALF_UP)
        return f"{'-' if q < 0 else ''}${abs(q):,.2f}"
    n = int(kind.split(":")[1])
    q = (d * 100).quantize(Decimal(1).scaleb(-n), ROUND_HALF_UP)
    return f"{'-' if q < 0 else ''}{abs(q):f}%"


def _serial_text(raw, kind, date1904):
    """Turn an Excel serial number into ISO text. Return the raw text if it is not valid."""
    try:
        serial = float(raw)
        if serial < 0:
            return raw
        if date1904:
            base = datetime(1904, 1, 1)
        else:  # Excel counts a fake 29 Feb 1900, so serials below 60 shift by one day.
            base = datetime(1899, 12, 31) if serial < 60 else datetime(1899, 12, 30)
        dt = base + timedelta(seconds=round(serial * 86400))
    except (ValueError, OverflowError):
        return raw
    fmt = {"date": "%Y-%m-%d", "time": "%H:%M:%S", "datetime": "%Y-%m-%d %H:%M:%S"}[kind]
    return dt.strftime(fmt)


def xlsx_to_md(path, limits=None, formulas=False):
    with SafeZip(path, limits) as z:
        shared = _shared_strings(z)
        date_kinds = _date_styles(z)
        rels = {r.get("Id"): r.get("Target")
                for r in _read(z, "xl/_rels/workbook.xml.rels").findall(PR + "Relationship")}
        book = _read(z, "xl/workbook.xml")
        pr = book.find(S + "workbookPr")
        date1904 = pr is not None and pr.get("date1904") in ("1", "true")
        blocks = []
        for sh in book.find(S + "sheets"):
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
                        s = c.get("s")
                        kind = date_kinds[int(s)] if s is not None and int(s) < len(date_kinds) \
                            else None
                        if t in (None, "n") and kind:
                            if kind in ("date", "time", "datetime"):
                                val = _serial_text(val, kind, date1904)
                            else:
                                val = _num_text(val, kind)
                    f = c.find(S + "f")
                    if formulas and f is not None and f.text:
                        val = f"{val} (={f.text})" if val else f"(={f.text})"
                    cells[_col_index(c.get("r"))] = val
                if cells:
                    rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
            blocks.append(f"## {sh.get('name')}\n\n{md_table(rows)}")
    return "\n\n".join(blocks)


def _slide_notes(z, slide):
    """The speaker notes of one slide, found through its relationships. Empty if none."""
    rels = posixpath.join("ppt/slides/_rels", posixpath.basename(slide) + ".rels")
    if rels not in z.namelist():
        return []
    for r in _read(z, rels).findall(PR + "Relationship"):
        if r.get("Type", "").endswith("/notesSlide"):
            target = r.get("Target", "")
            name = target.lstrip("/") if target.startswith("/") else \
                posixpath.normpath(posixpath.join("ppt/slides", target))
            if name not in z.namelist():
                return []
            paras = []
            for sp in _read(z, name).iter(P + "sp"):
                ph = sp.find(f"{P}nvSpPr/{P}nvPr/{P}ph")
                if ph is not None and ph.get("type") == "sldNum":
                    continue  # The slide number is not a note.
                for p in sp.iter(A + "p"):
                    text = "".join(t.text or "" for t in p.iter(A + "t")).strip()
                    if text:
                        paras.append(text)
            return paras
    return []


def pptx_to_md(path, limits=None):
    with SafeZip(path, limits) as z:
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
            block = f"## Slide {i}: {title}\n\n{body}".rstrip()
            notes = _slide_notes(z, name)
            if notes:
                block += "\n\n### Notes\n\n" + "\n".join(notes)
            blocks.append(block)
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
        self.href = None

    def _put(self, text):
        if self.cell is not None:
            self.cell.append(text)
        elif self.rows is None:
            self.out.append(text)

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "a" and not self.skip:
            href = dict(attrs).get("href")
            if href:
                self.href = href.strip().replace(" ", "%20")
                self._put("[")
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
        elif tag == "a" and self.href:
            self._put(f"]({self.href})")
            self.href = None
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
        if not self.skip:
            self._put(data)


def _html_text(text):
    p = _Html()
    p.feed(text)
    text = "".join(p.out)
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def html_to_md(path):
    return _html_text(Path(path).read_text(encoding="utf-8-sig", errors="replace"))


def _decode(part):
    raw = part.get_payload(decode=True) or b""
    try:
        return raw.decode(part.get_content_charset() or "utf-8", errors="replace")
    except LookupError:  # Unknown charset name.
        return raw.decode("utf-8", errors="replace")


EML_TEXT_TYPES = {".txt", ".csv", ".md", ".json"}
EML_ATTACH_MAX = 200 * 1024  # Largest attachment, in bytes, that the converter reads.


def eml_to_md(path, attachments=False):
    """Subject, main headers, the best text body, and a list of attachments.

    attachments: also convert text-like attachments (txt, csv, md, json) up to 200 KB."""
    with open(path, "rb") as f:
        msg = BytesParser(policy=policy.default).parse(f)

    def header(name):
        return " ".join(str(msg[name] or "").split())

    lines = ["# " + (header("subject") or "(no subject)"), ""]
    lines += [f"- **{label}:** {header(label)}" for label in ("From", "To", "Cc", "Date")
              if header(label)]
    part = msg.get_body(preferencelist=("plain", "html"))
    if part is not None:
        text = _decode(part)
        if part.get_content_type() == "text/html":
            text = _html_text(text)
        lines += ["", text.strip()]
    names, sections = [], []
    for a in msg.iter_attachments():
        name = " ".join((a.get_filename() or "(unnamed)").split())
        if not attachments:
            names.append(f"- {name} ({a.get_content_type()})")
            continue
        size = len(a.get_payload(decode=True) or b"")
        readable = posixpath.splitext(name.lower())[1] in EML_TEXT_TYPES
        over = readable and size > EML_ATTACH_MAX
        names.append(f"- {name} ({a.get_content_type()}, {size} bytes"
                     + (", not read: over 200 KB)" if over else ")"))
        if readable and not over:
            text = _decode(a).strip()
            if name.lower().endswith(".csv"):
                text = md_table(list(csv.reader(io.StringIO(text))))
            sections += ["", f"### Attachment: {name}", "", text]
    if names:
        lines += ["", "## Attachments", ""] + names + sections
    return "\n".join(lines).strip()


CONVERTERS = {".docx": docx_to_md, ".xlsx": xlsx_to_md, ".pptx": pptx_to_md,
              ".csv": csv_to_md, ".txt": txt_to_md, ".html": html_to_md, ".htm": html_to_md,
              ".eml": eml_to_md}
ZIP_TYPES = {".docx", ".xlsx", ".pptx"}  # Converters that take zip limits.
