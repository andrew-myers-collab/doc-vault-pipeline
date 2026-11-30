"""Detect plaintext secrets in text. Findings carry redacted previews only."""
import hashlib
import math
import re
from collections import Counter

# (kind, compiled regex, group that holds the secret value)
PATTERNS = [
    ("private_key", re.compile(
        r"-----BEGIN ((?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY)-----.*?-----END \1-----",
        re.S), 0),
    ("cloud_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    ("cloud_access_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), 0),
    ("cloud_access_key", re.compile(r"(?i)AccountKey=([A-Za-z0-9+/=]{40,})"), 1),
    ("connection_password", re.compile(r"(?i)\b(?:password|pwd)\s*=\s*([^;\s'\"]{3,})"), 1),
    ("connection_password", re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:([^\s@/]{3,})@"), 1),
    ("bearer_token", re.compile(r"(?i)\bbearer\s+([A-Za-z0-9._~+/=\-]{20,})"), 1),
    ("high_entropy", re.compile(r"[A-Za-z0-9+/=_\-]{24,}"), 0),
]
ENTROPY_MIN = 4.0
# Inline suppression: "docvault:ignore", "docvault:ignore-next-line", or either one
# followed by a kind list such as "docvault:ignore[high_entropy,bearer_token]".
IGNORE = re.compile(r"docvault:ignore(-next-line)?(?:\[([a-z_,\s]+)\])?")


def entropy(s):
    n = len(s)
    return -sum(c / n * math.log2(c / n) for c in Counter(s).values())


def _is_random(tok):
    """A token looks random when it mixes cases and digits and has high entropy."""
    return bool(re.search(r"[a-z]", tok) and re.search(r"[A-Z]", tok)
                and re.search(r"\d", tok) and entropy(tok) >= ENTROPY_MIN)


def redact(value, kind):
    """Show at most the first 4 characters, then a length marker."""
    if kind == "private_key":
        return "[REDACTED PRIVATE KEY BLOCK]"
    return f"{value[:4]}[REDACTED:{len(value)}]"


def fingerprint(scope, kind, value):
    """A short stable id for one secret in one source. It survives line moves."""
    key = "\x1f".join((scope, kind, value))
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def ignore_marks(text):
    """Map line number to the set of kinds that inline markers ignore ('*' means all)."""
    marks = {}
    for n, line in enumerate(text.split("\n"), 1):
        for m in IGNORE.finditer(line):
            kinds = {k.strip() for k in m.group(2).split(",")} if m.group(2) else {"*"}
            marks.setdefault(n + (1 if m.group(1) else 0), set()).update(kinds)
    return marks


def is_ignored(finding, marks):
    kinds = marks.get(finding["line"], ())
    return "*" in kinds or finding["kind"] in kinds


def scan_text(text, scope=""):
    """Return findings as dicts with kind, line, a redacted preview and a fingerprint.

    The scope (normally the source path) is part of the fingerprint."""
    findings, taken = [], []
    for kind, rx, grp in PATTERNS:
        for m in rx.finditer(text):
            s, e = m.span(grp)
            if any(s < b and a < e for a, b in taken):
                continue
            value = text[s:e]
            if kind == "high_entropy" and not _is_random(value):
                continue
            line_start = text.rfind("\n", 0, s) + 1
            line_end = text.find("\n", s)
            line_end = len(text) if line_end < 0 else line_end
            # A multi-line match ends the preview at the end of its first line.
            cut = min(e, line_end)
            preview = (text[line_start:s] + redact(value, kind) + text[cut:line_end]).strip()
            if kind == "private_key":
                preview = redact(value, kind)
            if len(preview) > 120:
                preview = preview[:117] + "..."
            taken.append((s, e))
            findings.append({"kind": kind, "line": text.count("\n", 0, s) + 1,
                             "preview": preview,
                             "fingerprint": fingerprint(scope, kind, value)})
    findings.sort(key=lambda f: (f["line"], f["kind"]))
    return findings
