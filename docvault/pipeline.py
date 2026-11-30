"""Walk a folder, write the Markdown vault, scan every output, write the report."""
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from .convert import CONVERTERS
from .scan import scan_text
from .split import split_text


def _front(source, sha, parts):
    date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = ["---", f"source: {source}", f"sha256: {sha}", f"converted: {date}"]
    if parts:
        lines.append(f"parts: {parts}")
    return "\n".join(lines + ["---", ""])


def convert_file(src, rel, out_dir, max_chars):
    """Convert one file. Return the list of Markdown files written."""
    body = CONVERTERS[src.suffix.lower()](src)
    sha = hashlib.sha256(src.read_bytes()).hexdigest()
    source = rel.as_posix()
    target = out_dir / (source + ".md")
    target.parent.mkdir(parents=True, exist_ok=True)
    parts_dir = out_dir / (source + ".parts")
    if parts_dir.exists():
        shutil.rmtree(parts_dir)  # Remove stale parts from an earlier run.
    chunks = split_text(body, max_chars)
    if len(chunks) == 1:
        target.write_text(_front(source, sha, 0) + "\n" + body + "\n", encoding="utf-8")
        return [target]
    parts_dir.mkdir(parents=True)
    written, links = [], []
    for i, chunk in enumerate(chunks, 1):
        p = parts_dir / f"{Path(source).name}.part{i:02d}.md"
        head = _front(source, sha, len(chunks)) + f"part: {i} of {len(chunks)}\n"
        p.write_text(head + "\n" + chunk + "\n", encoding="utf-8")
        written.append(p)
        links.append(f"{i}. [{p.name}]({parts_dir.name}/{p.name})")
    stub = _front(source, sha, len(chunks)) + (
        f"\n# {Path(source).name} (index)\n\nThe output was split into {len(chunks)} parts.\n\n"
        + "\n".join(links) + "\n")
    target.write_text(stub, encoding="utf-8")
    return [target] + written


def run(in_dir, out_dir, max_chars=20000):
    """Convert in_dir into out_dir. Return a summary dict and write the findings reports."""
    in_dir, out_dir = Path(in_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    converted, skipped, errors, findings = [], [], [], []
    for src in sorted(p for p in in_dir.rglob("*") if p.is_file()):
        rel = src.relative_to(in_dir)
        if src.suffix.lower() not in CONVERTERS:
            skipped.append(rel.as_posix())
            continue
        try:
            files = convert_file(src, rel, out_dir, max_chars)
        except Exception as exc:  # One bad file must not stop the run.
            errors.append({"file": rel.as_posix(), "error": f"{type(exc).__name__}: {exc}"})
            continue
        converted.append({"source": rel.as_posix(), "outputs": len(files)})
        for f in files:
            for item in scan_text(f.read_text(encoding="utf-8")):
                item["file"] = f.relative_to(out_dir).as_posix()
                findings.append(item)
    summary = {"converted": converted, "skipped": skipped, "errors": errors,
               "findings": findings}
    write_report(out_dir, summary)
    return summary


def write_report(out_dir, summary):
    f = summary["findings"]
    lines = ["# Secret findings", "",
             f"Files converted: {len(summary['converted'])}. Findings: {len(f)}.",
             "Previews are redacted. Rotate any real secret you find.", ""]
    if f:
        lines += ["| File | Line | Kind | Preview |", "| --- | --- | --- | --- |"]
        for x in f:
            prev = x["preview"].replace("|", "\\|")
            lines.append(f"| {x['file']} | {x['line']} | {x['kind']} | `{prev}` |")
    else:
        lines.append("No findings.")
    (out_dir / "findings.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "findings.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
