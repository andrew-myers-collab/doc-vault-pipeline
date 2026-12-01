"""Command line: convert a folder, or run the demo.

Exit codes: 0 success, 1 a file failed to convert, 2 bad usage or settings,
3 findings found while --fail-on-findings is set."""
import argparse
import sys
from pathlib import Path

from . import pipeline, samples

MB = 1024 * 1024


def _print(summary, out_dir):
    n = len(summary["findings"])
    print(f"Converted {len(summary['converted'])} files, skipped {len(summary['skipped'])}, "
          f"errors {len(summary['errors'])}, findings {n}")
    if summary["unchanged"] or summary["removed"]:
        print(f"Incremental: unchanged {len(summary['unchanged'])}, "
              f"removed {len(summary['removed'])}")
    if summary["suppressed"]:
        inline = sum(1 for x in summary["suppressed"] if x["reason"] == "inline")
        print(f"Suppressed: {len(summary['suppressed'])} (inline {inline}, "
              f"baseline {len(summary['suppressed']) - inline})")
    for e in summary["errors"]:
        print(f"  ERROR {e['file']}: {e['error']}")
    for x in summary["findings"]:
        print(f"  {x['file']}:{x['line']} [{x['kind']}] {x['preview']}")
    print(f"Report: {Path(out_dir) / 'findings.md'}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="docvault", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert", help="convert IN_DIR to a Markdown vault in OUT_DIR")
    c.add_argument("in_dir")
    c.add_argument("out_dir")
    c.add_argument("--max-chars", type=int, default=20000, help="split output above this size")
    c.add_argument("--incremental", action="store_true",
                   help="skip unchanged files and delete the outputs of removed sources")
    c.add_argument("--jobs", type=int, default=1, help="worker processes (default 1)")
    c.add_argument("--skip-ext", default="", metavar="LIST",
                   help="extensions to leave for a later run, for example .doc,.xls,.ppt")
    c.add_argument("--baseline", metavar="FILE", help="JSON file of known findings to hide")
    c.add_argument("--update-baseline", action="store_true",
                   help="write the current findings to the --baseline file")
    c.add_argument("--sarif", metavar="FILE", help="also write the findings as SARIF 2.1.0")
    c.add_argument("--fail-on-findings", action="store_true",
                   help="exit 3 when there are findings that no baseline or marker hides")
    c.add_argument("--max-unzipped-mb", type=int, default=256,
                   help="zip-bomb limit: total unzipped size per document")
    c.add_argument("--max-zip-ratio", type=int, default=200,
                   help="zip-bomb limit: compression ratio per large entry")
    c.add_argument("--no-comments", action="store_true", help="leave Word comments out")
    c.add_argument("--xlsx-formulas", action="store_true",
                   help="show Excel formulas as 'value (=formula)'")
    c.add_argument("--eml-attachments", action="store_true",
                   help="convert text-like email attachments (txt, csv, md, json)")
    g = sub.add_parser("samples", help="generate synthetic sample documents")
    g.add_argument("out_dir")
    d = sub.add_parser("demo", help="generate samples, convert them, print findings")
    d.add_argument("--dir", default="demo_out")
    d.add_argument("--jobs", type=int, default=1, help="worker processes (default 1)")
    args = ap.parse_args(argv)

    if args.cmd == "samples":
        files = samples.generate(args.out_dir)
        print(f"Wrote {len(files)} sample files to {args.out_dir}")
        return 0
    opts = {}
    if args.cmd == "demo":
        root = Path(args.dir)
        samples.generate(root / "input", extras=True, rich=True)
        args.in_dir, args.out_dir, args.max_chars = root / "input", root / "vault", 8000
        opts = {"incremental": True, "jobs": args.jobs, "sarif_path": root / "findings.sarif",
                "xlsx_formulas": True, "eml_attachments": True}
    else:
        if args.update_baseline and not args.baseline:
            ap.error("--update-baseline needs --baseline FILE")
        opts = {"incremental": args.incremental, "jobs": args.jobs, "baseline": args.baseline,
                "update_baseline": args.update_baseline, "sarif_path": args.sarif,
                "skip_ext": {"." + e.strip().lower().lstrip(".")
                             for e in args.skip_ext.split(",") if e.strip()},
                "comments": not args.no_comments, "xlsx_formulas": args.xlsx_formulas,
                "eml_attachments": args.eml_attachments,
                "limits": {"max_unzipped": args.max_unzipped_mb * MB,
                           "max_ratio": args.max_zip_ratio}}
    try:
        summary = pipeline.run(args.in_dir, args.out_dir, args.max_chars, **opts)
    except (OSError, ValueError, KeyError) as exc:
        print(f"docvault: {exc}", file=sys.stderr)
        return 2
    _print(summary, args.out_dir)
    if args.cmd == "demo":
        again = pipeline.run(args.in_dir, args.out_dir, args.max_chars, **opts)
        print(f"Second run (incremental): converted {len(again['converted'])}, "
              f"unchanged {len(again['unchanged'])}")
        print(f"SARIF: {opts['sarif_path']}")
        print(f"Link index: {Path(args.out_dir) / 'links.md'}")
    if summary["errors"]:
        return 1
    if args.cmd == "convert" and args.fail_on_findings and not args.update_baseline \
            and summary["findings"]:
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
