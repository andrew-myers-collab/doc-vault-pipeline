"""Command line: convert a folder, or run the demo."""
import argparse
import sys
from pathlib import Path

from . import pipeline, samples


def main(argv=None):
    ap = argparse.ArgumentParser(prog="docvault", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("convert", help="convert IN_DIR to a Markdown vault in OUT_DIR")
    c.add_argument("in_dir")
    c.add_argument("out_dir")
    c.add_argument("--max-chars", type=int, default=20000, help="split output above this size")
    g = sub.add_parser("samples", help="generate synthetic sample documents")
    g.add_argument("out_dir")
    d = sub.add_parser("demo", help="generate samples, convert them, print findings")
    d.add_argument("--dir", default="demo_out")
    args = ap.parse_args(argv)

    if args.cmd == "samples":
        files = samples.generate(args.out_dir)
        print(f"Wrote {len(files)} sample files to {args.out_dir}")
        return 0
    if args.cmd == "demo":
        root = Path(args.dir)
        samples.generate(root / "input")
        args.in_dir, args.out_dir, args.max_chars = root / "input", root / "vault", 8000
    summary = pipeline.run(args.in_dir, args.out_dir, args.max_chars)
    n = len(summary["findings"])
    print(f"Converted {len(summary['converted'])} files, skipped {len(summary['skipped'])}, "
          f"errors {len(summary['errors'])}, findings {n}")
    for x in summary["findings"]:
        print(f"  {x['file']}:{x['line']} [{x['kind']}] {x['preview']}")
    print(f"Report: {Path(args.out_dir) / 'findings.md'}")
    return 1 if summary["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
