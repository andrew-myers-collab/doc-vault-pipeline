"""Detect plaintext secrets in text. Findings carry redacted previews only."""
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path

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


SEVERITIES = ("error", "warning", "note")  # The SARIF levels that a custom detector may use.
BUILTIN_KINDS = {k for k, _, _ in PATTERNS}


def load_detectors(path):
    """Read and check a detector rule file. Return a plain dict, or raise ValueError.

    Keys: "detectors" (list of {name, pattern, severity}) and "disable" (built-in kinds)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) - {"detectors", "disable"}:
        raise ValueError("detector file: allowed keys are 'detectors' and 'disable', "
                         f"found {sorted(data) if isinstance(data, dict) else type(data).__name__}")
    disable = data.get("disable", [])
    if not isinstance(disable, list) or any(k not in BUILTIN_KINDS for k in disable):
        raise ValueError(f"detector file: 'disable' must list built-in kinds {sorted(BUILTIN_KINDS)}")
    custom, names = [], set()
    for d in data.get("detectors", []):
        if not isinstance(d, dict) or set(d) - {"name", "pattern", "severity"} \
                or not {"name", "pattern"} <= set(d):
            raise ValueError("detector file: each detector needs 'name' and 'pattern' "
                             "and may have 'severity'; no other keys")
        name, pattern, sev = d["name"], d["pattern"], d.get("severity", "warning")
        if not (isinstance(name, str) and re.fullmatch(r"[a-z][a-z_]*", name)):
            raise ValueError(f"detector file: bad name {name!r} (use lowercase letters and _)")
        if name in BUILTIN_KINDS or name in names:
            raise ValueError(f"detector file: name {name!r} is already used")
        if sev not in SEVERITIES:
            raise ValueError(f"detector file: severity of {name} must be one of {SEVERITIES}")
        try:
            if re.compile(pattern).search(""):
                raise ValueError(f"detector file: pattern of {name} matches empty text")
        except (re.error, TypeError) as exc:
            raise ValueError(f"detector file: bad pattern for {name}: {exc}") from None
        names.add(name)
        custom.append({"name": name, "pattern": pattern, "severity": sev})
    return {"detectors": custom, "disable": sorted(set(disable))}


def scan_text(text, scope="", detectors=None):
    """Return findings as dicts with kind, line, a redacted preview and a fingerprint.

    The scope (normally the source path) is part of the fingerprint.
    detectors: a dict from load_detectors. Custom patterns run after the built-in ones.
    A custom pattern with a group hides group 1 as the secret; without a group, the match."""
    detectors = detectors or {}
    rules = [(k, rx, g, None) for k, rx, g in PATTERNS if k not in detectors.get("disable", ())]
    for d in detectors.get("detectors", ()):
        rx = re.compile(d["pattern"])
        rules.append((d["name"], rx, 1 if rx.groups else 0, d["severity"]))
    findings, taken = [], []
    for kind, rx, grp, severity in rules:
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
            item = {"kind": kind, "line": text.count("\n", 0, s) + 1, "preview": preview,
                    "fingerprint": fingerprint(scope, kind, value)}
            if severity:
                item["severity"] = severity
            findings.append(item)
    findings.sort(key=lambda f: (f["line"], f["kind"]))
    return findings
