"""Converters for .pdf and for the binary Office formats .doc, .xls and .ppt.

PDF needs the pypdf package. The binary Office formats need Microsoft Office on Windows:
Office saves a temporary copy in the modern format, then the standard converters read it.
"""
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .convert import CONVERTERS, ZIP_TYPES, docx_to_md, pptx_to_md, xlsx_to_md

SCRIPT = Path(__file__).with_name("office_convert.ps1")
OFFICE_TIMEOUT = 180  # Seconds for one file. A file that shows a dialog box never finishes.


def pdf_to_md(path):
    """Text of each page under a page heading. A PDF with no text layer is an error."""
    try:
        from pypdf import PdfReader  # pip install pypdf
    except ImportError:
        raise RuntimeError("PDF conversion needs pypdf: pip install pypdf") from None
    logging.getLogger("pypdf").setLevel(logging.ERROR)  # Damaged files give many warnings.
    reader = PdfReader(str(path))
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("the PDF needs a password")
    blocks = []
    for i, page in enumerate(reader.pages, 1):
        text = "\n".join(line.rstrip() for line in (page.extract_text() or "").splitlines())
        if text.strip():
            blocks.append(f"## Page {i}\n\n{text.strip()}")
    if not blocks:
        raise ValueError(f"no text layer in {len(reader.pages)} pages (scan or images only)")
    return "\n\n".join(blocks)


def office_save(kind, src, dst, fmt, timeout=OFFICE_TIMEOUT):
    """Have Office open src and save it as dst. kind is 'word', 'excel' or 'ppt'."""
    if os.name != "nt":
        raise RuntimeError("binary Office files need Microsoft Office on Windows")
    pid_file = Path(str(dst) + ".pid")
    cmd = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
           "-File", str(SCRIPT), kind, str(src), str(dst), str(fmt), str(pid_file)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        # The Office process is not a child of PowerShell, so stop it by its process ID.
        pids = pid_file.read_text().split(",") if pid_file.exists() else []
        for pid in filter(None, pids):
            subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
        raise TimeoutError(f"Office did not finish in {timeout} s") from None
    if r.returncode or not Path(dst).exists():
        lines = (r.stderr or r.stdout or "").strip().splitlines()
        raise RuntimeError("Office could not convert the file: "
                           + (lines[0] if lines else f"exit code {r.returncode}"))


def _legacy(kind, fmt, ext, modern):
    def convert(path, limits=None, **kw):
        tmp = Path(tempfile.mkdtemp(prefix="docvault_"))
        try:
            # A local copy keeps Office away from the source and from long network paths.
            src = tmp / ("in" + Path(path).suffix.lower())
            shutil.copyfile(path, src)
            office_save(kind, src, tmp / ("out" + ext), fmt)
            return modern(tmp / ("out" + ext), limits, **kw)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return convert


# The numbers are the Office SaveAs format codes for docx, xlsx and pptx.
CONVERTERS.update({".pdf": pdf_to_md,
                   ".doc": _legacy("word", 16, ".docx", docx_to_md),
                   ".xls": _legacy("excel", 51, ".xlsx", xlsx_to_md),
                   ".ppt": _legacy("ppt", 24, ".pptx", pptx_to_md)})
ZIP_TYPES.update({".doc", ".xls", ".ppt"})
