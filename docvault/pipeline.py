"""Walk a folder, write the Markdown vault, scan every output, write the reports."""
import hashlib
import json
import os
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timezone
from pathlib import Path

from . import legacy, links, sarif  # legacy adds .pdf, .doc, .xls and .ppt to CONVERTERS.
from .convert import CONVERTERS, ZIP_TYPES
from .scan import ignore_marks, is_ignored, load_detectors, scan_text
from .split import split_text

MANIFEST = ".docvault-manifest.json"
MANIFEST_VERSION = 1
DEFAULT_OPTS = {"comments": True, "formulas": False, "attachments": False, "detectors": None}
CHECKPOINT = 250  # Files between progress lines and manifest saves.


def _front(source, sha, parts):
    date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    lines = ["---", f"source: {source}", f"sha256: {sha}", f"converted: {date}"]
    if parts:
        lines.append(f"parts: {parts}")
    return "\n".join(lines + ["---", ""])


def _call(ext, src, limits, opts):
    """Run the converter of one type with the options that it knows."""
    opts = {**DEFAULT_OPTS, **(opts or {})}
    kw = {".docx": {"comments": opts["comments"]}, ".doc": {"comments": opts["comments"]},
          ".xlsx": {"formulas": opts["formulas"]}, ".xls": {"formulas": opts["formulas"]},
          ".eml": {"attachments": opts["attachments"]}}.get(ext, {})
    return CONVERTERS[ext](src, limits, **kw) if ext in ZIP_TYPES else CONVERTERS[ext](src, **kw)


def _convert(src, rel, out_dir, max_chars, sha=None, limits=None, opts=None):
    """Convert one file. Return (Markdown files written, body text, sha256)."""
    body = _call(src.suffix.lower(), src, limits, opts)
    sha = sha or hashlib.sha256(src.read_bytes()).hexdigest()
    source = rel.as_posix()
    target = out_dir / (source + ".md")
    target.parent.mkdir(parents=True, exist_ok=True)
    parts_dir = out_dir / (source + ".parts")
    if parts_dir.exists():
        shutil.rmtree(parts_dir)  # Remove stale parts from an earlier run.
    chunks = split_text(body, max_chars)
    if len(chunks) == 1:
        target.write_text(_front(source, sha, 0) + "\n" + body + "\n", encoding="utf-8")
        return [target], body, sha
    parts_dir.mkdir(parents=True)
    written, links_md = [], []
    for i, chunk in enumerate(chunks, 1):
        p = parts_dir / f"{Path(source).name}.part{i:02d}.md"
        head = _front(source, sha, len(chunks)) + f"part: {i} of {len(chunks)}\n"
        p.write_text(head + "\n" + chunk + "\n", encoding="utf-8")
        written.append(p)
        links_md.append(f"{i}. [{p.name}]({parts_dir.name}/{p.name})")
    stub = _front(source, sha, len(chunks)) + (
        f"\n# {Path(source).name} (index)\n\nThe output was split into {len(chunks)} parts.\n\n"
        + "\n".join(links_md) + "\n")
    target.write_text(stub, encoding="utf-8")
    return [target] + written, body, sha


def convert_file(src, rel, out_dir, max_chars):
    """Convert one file. Return the list of Markdown files written."""
    return _convert(src, rel, out_dir, max_chars)[0]


def _work(task):
    """Convert and scan one source. Runs in a worker process. Never raises."""
    src, source, out_dir, max_chars, sha, limits, opts = task
    try:
        out_dir = Path(out_dir)
        files, body, sha = _convert(Path(src), Path(source), out_dir, max_chars, sha, limits, opts)
        found = []
        # The index stub of a split output holds only file names, so it is not scanned.
        for f in files[1:] if len(files) > 1 else files:
            text = f.read_text(encoding="utf-8")
            # Blank the front matter. Its source path is not document text. Line numbers stay.
            end = text.index("\n---\n", 3) + 5
            text = "\n" * text.count("\n", 0, end) + text[end:]
            marks = ignore_marks(text)
            for item in scan_text(text, scope=source, detectors=(opts or {}).get("detectors")):
                item["file"] = f.relative_to(out_dir).as_posix()
                item["source"] = source
                if is_ignored(item, marks):
                    item["inline"] = True
                found.append(item)
        return {"source": source, "sha256": sha,
                "outputs": [f.relative_to(out_dir).as_posix() for f in files],
                "out_sha256": {f.relative_to(out_dir).as_posix():
                               hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
                "findings": found, "links": links.extract_links(body),
                "tags": links.extract_tags(body)}
    except Exception as exc:  # One bad file must not stop the run.
        return {"source": source, "error": f"{type(exc).__name__}: {exc}"}


def _map(tasks, jobs):
    """Run the tasks and give each result when it is ready, in task order."""
    if jobs > 1 and len(tasks) > 1:
        with ProcessPoolExecutor(max_workers=min(jobs, 32)) as ex:
            yield from ex.map(_work, tasks, chunksize=1)
    else:
        yield from map(_work, tasks)


def _valid_entry(e):
    return (isinstance(e, dict) and isinstance(e.get("sha256"), str)
            and isinstance(e.get("outputs"), list) and all(isinstance(o, str) for o in e["outputs"])
            and isinstance(e.get("findings"), list) and isinstance(e.get("links"), list)
            and isinstance(e.get("tags"), list)
            and isinstance(e.get("out_sha256", {}), dict))  # Old manifests have no out_sha256.


def _settings(max_chars, opts):
    """Manifest settings. An option at its default is left out, so old manifests still match."""
    s = {"max_chars": max_chars}
    s.update({k: v for k, v in opts.items() if v != DEFAULT_OPTS[k]})
    return s


def _read_manifest(out_dir):
    """Return the manifest dict. Raise ValueError when it is missing or damaged."""
    try:
        data = json.loads((out_dir / MANIFEST).read_text(encoding="utf-8"))
        data["settings"]
        if data["version"] != MANIFEST_VERSION or not all(_valid_entry(e)
                                                          for e in data["entries"].values()):
            raise ValueError("unsupported or damaged manifest")
        return data
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"no usable manifest in {out_dir}: {exc}") from None


def _load_manifest(out_dir, settings):
    """Return (entries, reusable). A bad or missing manifest gives no entries."""
    try:
        data = _read_manifest(out_dir)
    except ValueError:
        return {}, False
    return data["entries"], data["settings"] == settings


def _save_manifest(out_dir, settings, entries):
    data = {"version": MANIFEST_VERSION, "settings": settings, "entries": entries}
    tmp = out_dir / (MANIFEST + ".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, out_dir / MANIFEST)


def _remove_outputs(out_dir, outputs):
    """Delete output files and the folders they leave empty. Never leave the vault."""
    root = out_dir.resolve()
    for rel in outputs:
        p = (root / rel).resolve()
        if root not in p.parents:
            continue  # A tampered manifest must not delete files outside the vault.
        p.unlink(missing_ok=True)
        d = p.parent
        while d != root:
            try:
                d.rmdir()
            except FileNotFoundError:
                pass
            except OSError:
                break  # The folder still holds files.
            d = d.parent


def _load_baseline(path, allow_missing):
    """Return {fingerprint: entry}. An entry may hold "until": "YYYY-MM-DD"."""
    if path is None:
        return {}
    p = Path(path)
    if not p.exists():
        if allow_missing:
            return {}
        raise FileNotFoundError(f"baseline file not found: {p}")
    entries = {e["fingerprint"]: e for e in json.loads(p.read_text(encoding="utf-8"))["findings"]}
    for e in entries.values():
        if "until" in e:
            try:
                date.fromisoformat(e["until"])
            except (TypeError, ValueError):
                raise ValueError(f"baseline entry {e['fingerprint']}: 'until' must be "
                                 "YYYY-MM-DD") from None
    return entries


def _until(entry):
    """The last day that a baseline entry hides its finding."""
    return date.fromisoformat(entry["until"]) if "until" in entry else date.max


def _save_baseline(path, items, old):
    """Write the baseline. An entry keeps the "until" date that it had before."""
    rows = {}
    for x in items:
        row = {"fingerprint": x["fingerprint"], "source": x["source"], "kind": x["kind"]}
        if "until" in old.get(x["fingerprint"], {}):
            row["until"] = old[x["fingerprint"]]["until"]
        rows[x["fingerprint"]] = row
    data = {"version": 1, "findings": sorted(rows.values(),
                                             key=lambda r: (r["source"], r["kind"], r["fingerprint"]))}
    Path(path).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _outputs_match(out_dir, entry):
    """True when each output that has a recorded hash still has that hash."""
    try:
        return all(_file_sha(out_dir / o) == h for o, h in entry.get("out_sha256", {}).items())
    except OSError:
        return False


def verify(out_dir):
    """Check the outputs against the manifest. Return a dict of problems.

    An entry from an old manifest has no hashes, so it gets an existence check only."""
    out_dir = Path(out_dir)
    entries = _read_manifest(out_dir)["entries"]  # Raises ValueError for a bad manifest.
    res = {"sources": len(entries), "checked": 0, "missing": [], "modified": [], "unhashed": 0}
    root = out_dir.resolve()
    for source in sorted(entries):
        e = entries[source]
        hashes = e.get("out_sha256", {})
        res["unhashed"] += 0 if hashes else 1
        for o in e["outputs"]:
            p = (root / o).resolve()
            res["checked"] += 1
            if root not in p.parents or not p.is_file():
                res["missing"].append(o)
            elif o in hashes and _file_sha(p) != hashes[o]:
                res["modified"].append(o)
    return res


def run(in_dir, out_dir, max_chars=20000, incremental=False, jobs=1, baseline=None,
        update_baseline=False, sarif_path=None, limits=None, skip_ext=(), comments=True,
        xlsx_formulas=False, eml_attachments=False, detectors=None, today=None,
        verify_outputs=False):
    """Convert in_dir into out_dir. Return a summary dict and write the reports.

    incremental: skip unchanged sources and delete the outputs of removed ones.
    jobs: worker processes. The output does not depend on this number.
    baseline: JSON file of known finding fingerprints to hide.
    skip_ext: extensions to leave for a later run, for example ('.doc', '.xls').
    comments: read Word comments. xlsx_formulas: show Excel formulas.
    eml_attachments: convert text-like email attachments.
    detectors: JSON rule file with custom detectors and built-in kinds to disable.
    today: a YYYY-MM-DD date for baseline expiry (default: the current date).
    verify_outputs: with incremental, convert again a source whose output file was edited.
    """
    in_dir, out_dir = Path(in_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    today = date.fromisoformat(today) if today else date.today()
    base = _load_baseline(baseline, allow_missing=update_baseline)
    expired = sorted((e for e in base.values() if _until(e) < today),
                     key=lambda e: (e.get("source", ""), e["fingerprint"]))
    known = {f for f, e in base.items() if _until(e) >= today}
    spec = load_detectors(detectors) if detectors else None
    opts = {"comments": comments, "formulas": xlsx_formulas, "attachments": eml_attachments,
            "detectors": spec}
    settings = _settings(max_chars, opts)
    entries, reuse = _load_manifest(out_dir, settings) if incremental else ({}, False)

    present, skipped, tasks, final = set(), [], [], {}
    files = sorted((p for p in in_dir.rglob("*") if p.is_file()),
                   key=lambda p: p.relative_to(in_dir).as_posix())
    for src in files:
        source = src.relative_to(in_dir).as_posix()
        # A name that starts with "~$" is the lock file of an open Office document.
        ext = src.suffix.lower()
        if ext not in CONVERTERS or ext in skip_ext or src.name.startswith("~$"):
            skipped.append(source)
            continue
        present.add(source)
        sha = None
        e = entries.get(source)
        if reuse and e:  # A new source needs no hash here. Its worker makes the hash.
            try:
                sha = hashlib.sha256(src.read_bytes()).hexdigest()
            except OSError:
                sha = None  # The worker reads the file again and records the error.
            if e["sha256"] == sha and all((out_dir / o).is_file() for o in e["outputs"])                     and (not verify_outputs or _outputs_match(out_dir, e)):
                final[source] = e
                continue
        tasks.append((str(src), source, str(out_dir), max_chars, sha, limits, opts))
    unchanged = sorted(final)

    converted, errors = [], []
    for n, r in enumerate(_map(tasks, max(jobs, 1)), 1):
        if n % CHECKPOINT == 0:
            print(f"docvault: {n} of {len(tasks)} files done", file=sys.stderr, flush=True)
            # An interrupted run continues from the last save. The manifest grows with the
            # run, so a large run saves less frequently (50 saves at most, 250 files at least).
            if incremental and n % (CHECKPOINT * max(len(tasks) // (50 * CHECKPOINT), 1)) == 0:
                _save_manifest(out_dir, settings, final)
        if "error" in r:
            errors.append({"file": r["source"], "error": r["error"]})
            if r["source"] in entries:  # The old output is stale now.
                _remove_outputs(out_dir, entries[r["source"]]["outputs"])
            continue
        converted.append({"source": r["source"], "outputs": len(r["outputs"])})
        final[r["source"]] = {k: r[k] for k in ("sha256", "outputs", "out_sha256", "findings", "links", "tags")}
    removed = sorted(s for s in entries if s not in present)
    for s in removed:
        _remove_outputs(out_dir, entries[s]["outputs"])

    findings, suppressed, seen = [], [], set()
    for source in sorted(final):
        for item in final[source]["findings"]:
            item = dict(item)
            if item.pop("inline", False):
                suppressed.append({**item, "reason": "inline"})
                continue
            seen.add(item["fingerprint"])
            if item["fingerprint"] in known:
                suppressed.append({**item, "reason": "baseline"})
            else:
                findings.append(item)
    if update_baseline and baseline:
        _save_baseline(baseline, findings + [x for x in suppressed if x["reason"] == "baseline"],
                       base)
    summary = {"converted": converted, "skipped": skipped, "errors": errors,
               "findings": findings,
               "unchanged": [{"source": s, "outputs": len(final[s]["outputs"])} for s in unchanged],
               "removed": removed, "suppressed": suppressed,
               "baseline_stale": len(known - seen),
               "baseline_expired": [{k: e.get(k, "") for k in ("fingerprint", "source", "kind", "until")}
                                    for e in expired]}
    if spec:
        summary["detectors"] = {"names": [d["name"] for d in spec["detectors"]],
                                "disable": spec["disable"]}
    write_report(out_dir, summary)
    links.write_index(out_dir, links.build_index(final))
    if sarif_path:
        sarif.write_sarif(sarif_path, summary)
    if incremental:
        _save_manifest(out_dir, settings, final)
    return summary


def write_report(out_dir, summary):
    f = summary["findings"]
    total = len(summary["converted"]) + len(summary.get("unchanged", []))
    lines = ["# Secret findings", "",
             f"Files converted: {total}. Findings: {len(f)}.",
             "Previews are redacted. Rotate any real secret you find.", ""]
    hidden = summary.get("suppressed", [])
    if hidden:
        inline = sum(1 for x in hidden if x["reason"] == "inline")
        lines += [f"Suppressed findings: {len(hidden)} (inline {inline}, "
                  f"baseline {len(hidden) - inline}). They are listed in findings.json.", ""]
    if f:
        lines += ["| File | Line | Kind | Preview |", "| --- | --- | --- | --- |"]
        for x in f:
            prev = x["preview"].replace("|", "\\|")
            lines.append(f"| {x['file']} | {x['line']} | {x['kind']} | `{prev}` |")
    else:
        lines.append("No findings.")
    (out_dir / "findings.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out_dir / "findings.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
