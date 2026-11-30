"""Extract links and tags from converted text and build the vault link index."""
import json
import posixpath
import re
from urllib.parse import quote, unquote, urlsplit

MD_LINK = re.compile(r"!?\[[^\]\n]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
WIKI_LINK = re.compile(r"\[\[([^\]|#\n]+)(?:#[^\]|\n]*)?(?:\|[^\]\n]*)?\]\]")
TAG = re.compile(r"(?:^|(?<=\s))#([A-Za-z][\w/-]{0,63})", re.M)
CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]{1,}:")


def _clean_external(url):
    """Keep scheme, host, port and path. Drop user info, query and fragment (they can hold secrets)."""
    parts = urlsplit(url)
    if parts.netloc:
        return f"{parts.scheme.lower()}://{parts.netloc.rpartition('@')[2]}{parts.path}"
    return f"{parts.scheme.lower()}:{parts.path}"


def extract_links(text):
    """Return a de-duplicated list of {'kind', 'target'}. Kinds: md, wiki, external."""
    found, seen = [], set()

    def add(kind, target):
        if target and (kind, target) not in seen:
            seen.add((kind, target))
            found.append({"kind": kind, "target": target})

    for m in MD_LINK.finditer(text):
        raw = m.group(1)
        if SCHEME.match(raw):
            add("external", _clean_external(raw))
        else:
            add("md", unquote(raw.split("#")[0].split("?")[0]))
    for m in WIKI_LINK.finditer(text):
        add("wiki", m.group(1).strip().replace("\\", "/"))
    return found


def extract_tags(text):
    """Return the sorted, lower-case #tags in the text. Code spans are ignored."""
    return sorted({t.rstrip("-/").lower() for t in TAG.findall(CODE.sub("", text))})


def _resolve(src, link, sources, by_name):
    kind, target = link["kind"], link["target"]
    if kind == "external":
        return {"kind": "external", "target": target, "resolved": None}
    if kind == "md":
        if target.startswith("/"):
            path = posixpath.normpath(target.lstrip("/"))
        else:
            path = posixpath.normpath(posixpath.join(posixpath.dirname(src), target))
        for cand in (path, path[:-3] if path.endswith(".md") else None):
            if cand in sources:
                return {"kind": "internal", "target": target, "resolved": cand}
        return {"kind": "broken", "target": target, "resolved": None, "reason": "not found"}
    # Wiki link: match a source path, or a unique file name or stem.
    if target in sources:
        return {"kind": "internal", "target": target, "resolved": target}
    key = posixpath.basename(target).lower()
    cands = by_name.get(key) or by_name.get(key[:-3] if key.endswith(".md") else "", [])
    if "/" in target:
        cands = [c for c in cands if c.lower().endswith(target.lower())]
    if len(cands) == 1:
        return {"kind": "internal", "target": target, "resolved": cands[0]}
    reason = "ambiguous" if cands else "not found"
    return {"kind": "broken", "target": target, "resolved": None, "reason": reason}


def build_index(entries):
    """entries: {source: {'links': [...], 'tags': [...]}}. Return the index dict."""
    sources = sorted(entries)
    known = set(sources)
    by_name = {}
    for s in sources:
        base = posixpath.basename(s).lower()
        for key in {base, posixpath.splitext(base)[0]}:
            by_name.setdefault(key, []).append(s)
    docs = {s: {"output": s + ".md", "tags": entries[s]["tags"], "links": [], "backlinks": []}
            for s in sources}
    tags = {}
    for s in sources:
        for link in entries[s]["links"]:
            out = _resolve(s, link, known, by_name)
            docs[s]["links"].append(out)
            if out["kind"] == "internal" and out["resolved"] != s:
                docs[out["resolved"]]["backlinks"].append(s)
        for t in entries[s]["tags"]:
            tags.setdefault(t, []).append(s)
    for d in docs.values():
        d["backlinks"] = sorted(set(d["backlinks"]))
    return {"documents": docs, "tags": dict(sorted(tags.items()))}


def _link(path):
    return f"[{path}]({quote(path + '.md')})"


def write_index(out_dir, index):
    """Write links.json and links.md into the vault root."""
    (out_dir / "links.json").write_text(json.dumps(index, indent=2), encoding="utf-8")
    docs = index["documents"]
    broken = sum(1 for d in docs.values() for x in d["links"] if x["kind"] == "broken")
    lines = ["# Link index", "",
             f"Documents: {len(docs)}. Tags: {len(index['tags'])}. Broken links: {broken}.", ""]
    if index["tags"]:
        lines += ["## Tags", ""]
        lines += [f"- #{t}: " + ", ".join(_link(s) for s in srcs)
                  for t, srcs in index["tags"].items()]
        lines.append("")
    lines += ["## Documents", ""]
    for src, d in docs.items():
        out = [x for x in d["links"] if x["kind"] == "internal"]
        ext = [x["target"] for x in d["links"] if x["kind"] == "external"]
        bad = [x["target"] + f" ({x['reason']})" for x in d["links"] if x["kind"] == "broken"]
        lines += [f"### {src}", ""]
        lines.append("- Tags: " + (", ".join("#" + t for t in d["tags"]) or "none"))
        lines.append("- Links to: " + (", ".join(_link(x["resolved"]) for x in out) or "none"))
        lines.append("- Linked from: " + (", ".join(_link(b) for b in d["backlinks"]) or "none"))
        if ext:
            lines.append("- External: " + ", ".join(ext))
        if bad:
            lines.append("- Broken: " + ", ".join(bad))
        lines.append("")
    (out_dir / "links.md").write_text("\n".join(lines), encoding="utf-8")
