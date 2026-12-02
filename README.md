# doc-vault-pipeline

[![ci](https://github.com/andrew-myers-collab/doc-vault-pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/andrew-myers-collab/doc-vault-pipeline/actions/workflows/ci.yml)

Teams keep knowledge in Word, Excel and PowerPoint files that search tools and language models cannot read well, and those files often hold pasted passwords and keys. `docvault` converts a folder of office documents into a Markdown vault with source, hash and date front matter, and scans every output file for plaintext secrets. It writes a findings report with redacted previews.

## Quick start

Needs Python 3.10 or later. The core has no dependencies. Two format groups are optional: `.pdf` needs `pip install pypdf`, and `.doc`, `.xls` and `.ppt` need Microsoft Office on Windows.

```
py -3 -m docvault demo
```

This generates synthetic documents in `demo_out/input`, converts them to `demo_out/vault` (incrementally, then a second time to show the skip, with `--xlsx-formulas` and `--eml-attachments` on), and prints the findings. It also writes `demo_out/findings.sarif` and the link index `demo_out/vault/links.md`, and ends with a `verify` check of the vault. To convert your own folder:

```
py -3 -m docvault convert IN_DIR OUT_DIR [--max-chars 20000] [--incremental] [--jobs 4]
        [--baseline FILE [--update-baseline]] [--sarif FILE] [--fail-on-findings]
        [--max-unzipped-mb 256] [--max-zip-ratio 200] [--skip-ext .doc,.xls,.ppt]
        [--no-comments] [--xlsx-formulas] [--eml-attachments]
        [--detectors FILE] [--today YYYY-MM-DD] [--verify-outputs]
```

Other commands: `py -3 -m docvault verify OUT_DIR` checks a vault against its manifest. `py -3 -m docvault samples OUT_DIR` writes only the sample documents. Run the tests with `py -3 -m unittest discover -s tests`.

## Sample output (real run of the demo)

```
Converted 13 files, skipped 1, errors 0, findings 5
Suppressed: 1 (inline 1, baseline 0)
  engineering/deploy_runbook.docx.md:15 [cloud_access_key] Service account key: AKIA[REDACTED:20]
  engineering/deploy_runbook.docx.md:17 [connection_password] Connection: Server=db.example.test;Database=demo;User Id=demo_user;Password=Dem0[REDACTED:13]
  engineering/kickoff.pptx.md:14 [high_entropy] - Shared secret: q8Zk[REDACTED:31]
  engineering/notes.txt.md:10 [private_key] [REDACTED PRIVATE KEY BLOCK]
  finance/budget.xlsx.md:18 [bearer_token] | api_token | Bearer eyJh[REDACTED:59] |
Report: demo_out\vault\findings.md
Second run (incremental): converted 0, unchanged 13
SARIF: demo_out\findings.sarif
Link index: demo_out\vault\links.md
Verify: 19 outputs, 0 problems
```

Each output file looks like this:

```
---
source: finance/vendors.csv
sha256: 345953c6...
converted: 2026-11-30T21:07:57Z
---

| vendor | terms |
| --- | --- |
| Acme Supply | Net 30 |
```

## Features

### Incremental mode

`--incremental` keeps a manifest, `OUT_DIR/.docvault-manifest.json`, with the SHA-256 of each source, the files written, and the findings, links and tags found. On the next run:

- A source with the same hash and all its outputs present is skipped. Its findings still appear in the reports.
- A source that changed or lost an output is converted again.
- A source that was deleted has its outputs removed. This includes `.parts` folders and folders left empty.
- A source that now fails to convert has its stale outputs removed and is listed under `errors`.
- A different `--max-chars`, or a different `--detectors` file, converts everything again. A missing, damaged or edited manifest never deletes files outside `OUT_DIR`.
- With `--verify-outputs` an output file that no longer matches its recorded hash also counts as damaged, and its source is converted again (see Verify below).

Without `--incremental` the run is a full rebuild. It does not read or write the manifest and removes nothing.

### Large runs

A run prints a progress line to stderr after each 250 files. With `--incremental` it also saves the manifest at intervals, so an interrupted run continues from the last save. A file that it cannot read is listed under `errors` and the run goes on. Office lock files (`~$name.docx`) are skipped. `--skip-ext .doc,.xls,.ppt` leaves those types for a later run; an incremental run without the option then converts only them. Note: with `--incremental`, a later run with `--skip-ext` removes the outputs of the types it skips.

### More formats

- `.eml`: subject, From, To, Cc and Date, the best text body (plain first, then HTML), and a list of attachment names. Attachments are not read unless you set `--eml-attachments` (see below).
- Word: header and footer text (quoted lines at the top and bottom, repeated text once), merged cells (`gridSpan`, `vMerge`), several paragraphs per cell, nested tables flattened to text. Hyperlinks, footnotes, comments and content controls are described below.
- Excel: cells with a date or time number format become ISO text (`2026-01-15`, `2026-03-02 09:30:00`, `18:00:00`). Built-in and custom formats and the 1904 date system work. A plain number stays a number. Formulas, percent, currency and `[h]` formats are described below.
- HTML: `<a href>` becomes a Markdown link, so the link index sees it.
- PowerPoint: slide text, and speaker notes (see below).
- PDF: the text layer of each page under a `## Page N` heading, read with `pypdf`. A PDF with no text layer (a scan) or with a password is listed under `errors`. There is no OCR.
- Binary Office (`.doc`, `.xls`, `.ppt`): `docvault/office_convert.ps1` has the installed Office save a temporary copy as `.docx`, `.xlsx` or `.pptx`, then the standard converter reads the copy. Office opens the copy read-only with macros disabled and never opens the source file. A file with a password or a damaged file is listed under `errors`. A file that does not finish in 180 seconds is stopped and listed under `errors`.

### Word hyperlinks, footnotes and comments

- A hyperlink becomes `[text](url)`. The tool reads the target from `word/_rels/document.xml.rels`, so the link index sees it. The index drops user info, query and fragment as for any other link. The Markdown text keeps the URL as written, so the secret scanner still checks it.
- Footnotes go in a `## Footnotes` section (numbered list). Comments go in a `## Comments` section, one `- author: text` line each. Both sections come after the footer lines. The scanner reads them like any other text.
- `--no-comments` leaves the comments out. Footnotes stay. Hyperlinks inside footnotes and comments stay plain text.
- A table or paragraph inside a content control (`w:sdt`) is converted, also when controls are nested.

### Excel formulas and number formats

- `--xlsx-formulas` shows a formula cell as `value (=formula)`. Without it, the stored value only. A shared formula that has no text of its own shows the value only.
- Built-in formats 9 and 10, and any custom format with `%`, show as percent (`12.50%`). The decimals follow the format (`0%` gives none, `0.0%` gives one).
- Built-in formats 5-8 and 41-44 show as currency text with two decimals and a `$` sign (`$1,234.50`, `-$1,234.50`). A custom currency format is not changed.
- The format `[h]:mm` (also `[h]:mm:ss`) shows the total hours as `H:MM:SS`, so 1.5 days is `36:00:00`. The older rule stays for `[hh]`, `[m]` and `[s]`: they show a time of day.
- Numbers with the General format, or with any format not named here, stay raw.

### PowerPoint notes

The speaker notes of a slide go in a `### Notes` section under the slide, one line per paragraph. The tool finds the notes through the slide relationships, so a notes file with a different number still matches its slide. The slide-number placeholder is skipped. A slide without notes looks as before.

### Email attachments

`--eml-attachments` converts text-like attachments (`.txt`, `.csv`, `.md`, `.json`, by file name) of 200 KB or less. Each goes under `### Attachment: name` inside the attachment list, and a `.csv` becomes a table. The attachment list then also shows the size of each file. An attachment over 200 KB, and any other type, is listed with its size only. The tool never writes an attachment as its own file, and the secret scanner checks the converted text. Without the option the output is as before.

```
py -3 -m docvault convert mail vault --eml-attachments --xlsx-formulas
```

### Link index, backlinks and tags

Every run writes `OUT_DIR/links.md` and `links.json`. They hold, for each source: its tags, the links it makes (resolved, external or broken), and the sources that link to it. A tag index lists every tag with its sources.

- Links come from the converted text: `[text](path)` and `[[wiki links]]`. Paths resolve against the source folder, or the vault root when they start with `/`. A target may end in `.md` (the output name). A wiki link matches a source path, file name or stem when exactly one source fits. Two matches are reported as `ambiguous`.
- Tags are `#word` tokens (`#q1-planning`, `#team/ops`). They need a letter first and whitespace or a line start before them. Code spans, headings (`# Title`) and `#123` do not count.
- External links keep scheme, host, port and path. User info, query and fragment are dropped, so a URL that holds a credential does not reach the index.

### Known findings: baseline and inline markers

A finding has a fingerprint: a 16-character hash of the source path, the kind and the secret value. It does not change when the line moves.

- `--baseline FILE` hides findings whose fingerprint is in the file (see Baseline expiry below for dates). They stay in `findings.json` under `suppressed`.
- `--baseline FILE --update-baseline` writes the current findings to the file (source, kind, fingerprint; no previews). Stale entries drop out. The summary field `baseline_stale` counts entries that no longer match anything.
- A marker in the source text hides findings on its line: `docvault:ignore`. `docvault:ignore-next-line` hides the next line. Add `[kind,kind]` to limit it, for example `docvault:ignore[high_entropy]`. Put the marker in any visible text: a txt line, a Word paragraph, a spreadsheet cell next to the secret, an email line. An HTML comment is dropped by the converter and does not work.

```
Legacy key, already rotated: AKIAIOSFODNN7EXAMPLE  docvault:ignore
```

### Detector rule file

`--detectors FILE` adds your own regex detectors and switches off built-in ones. The file is JSON:

```
{"detectors": [{"name": "ticket_key", "pattern": "DEMO-KEY-[A-Z0-9]{8}", "severity": "error"}],
 "disable": ["high_entropy"]}
```

- `name`: lowercase letters and `_`. It must not repeat a built-in kind. It becomes the finding kind, the SARIF rule id and the name for `docvault:ignore[ticket_key]`.
- `pattern`: a Python regular expression. If it has a group, group 1 is the secret that the preview hides and the fingerprint covers. Without a group, the whole match is the secret. A pattern that matches empty text is refused.
- `severity`: `error`, `warning` (default) or `note`. It is the SARIF `level` of the finding.
- `disable`: built-in kinds to turn off (`private_key`, `cloud_access_key`, `connection_password`, `bearer_token`, `high_entropy`).
- Custom patterns run after the built-in ones. A text range that a built-in rule already took is not reported twice. Fingerprints, baseline and inline markers work as for built-in kinds. Custom findings add a `severity` key in `findings.json`.
- A bad regex, an unknown key, an unknown kind in `disable` or a bad severity ends the run with exit code 2.

### Baseline expiry

A baseline entry may hold `"until": "YYYY-MM-DD"`. The entry hides its finding through that day. After it, the finding shows again and the entry goes in `baseline_expired` in `findings.json` and in the console summary. An entry without `until` never expires. `--today DATE` sets the date for the check (default: the current date), for tests and CI. A bad date in the file or in `--today` ends the run with exit code 2. `--update-baseline` keeps the `until` value of every entry that stays, so an expired entry stays expired until you edit it. Add `until` by hand.

### Verify

`py -3 -m docvault verify OUT_DIR` compares each output file with the manifest of an `--incremental` run. The manifest now holds `out_sha256` for every entry: the SHA-256 of each output file. It lists each `MISSING` or `MODIFIED` file and exits `1` when there is any, or when the manifest is missing or damaged. Otherwise it exits `0`. A manifest from an older version has no hashes. It still verifies, but only checks that the files exist, and the command says so.

`convert --incremental --verify-outputs` hashes the outputs of unchanged sources during the run. A source whose output was edited or lost is converted again, so the file is rewritten. Without `--verify-outputs`, incremental mode only checks that the files exist. The check shows edits, not who made them: the manifest sits in the same folder, so someone who can edit both can hide a change.

### CI: SARIF and exit codes

`--sarif FILE` writes SARIF 2.1.0: one rule per finding kind, one result per finding (`error` for keys, tokens and passwords, `warning` for high entropy, and the `severity` of a custom detector), the output file and line, the fingerprint as `partialFingerprints`, and previews that are already redacted. Suppressed findings are included with a `suppressions` entry. Conversion errors go in the invocation notifications.

Exit codes: `0` success, `1` a file failed to convert, `2` bad usage or a missing baseline file, `3` unhidden findings when `--fail-on-findings` is set. Code 1 wins over 3. `--update-baseline` never returns 3.

```
py -3 -m docvault convert docs vault --incremental --baseline known.json --sarif out.sarif --fail-on-findings
```

### Zip-bomb guard

`.docx`, `.xlsx` and `.pptx` are checked before any part is read. The tool rejects an archive when:

- the declared unzipped size is over `--max-unzipped-mb` (default 256 MB, all parts together), or
- one part of 1 MiB or more compresses better than `--max-zip-ratio` (default 200:1), or
- it holds more than 10,000 parts.

The tool also opens each archive part inside the file (names ending in `.zip`, `.docx`, `.xlsx`, `.pptx`, `.docm`, `.xlsm`, `.pptm` or `.jar`, for example an embedded workbook) and applies the same ratio check to its parts. The size and part count of each nested archive add to the totals of the outer file, so the limits cover the whole package. Nesting is limited to one level: a nested archive that holds another archive part is refused. A part with an archive name that is not a valid zip file is ignored.

The file is recorded under `errors` as `ZipBombError` and the run goes on. Python limits each read to the size in the zip directory, so a false size in the header cannot make the tool read more.

### Parallel conversion

`--jobs N` converts with N worker processes. Workers convert, write and scan one source each. The main process merges the results in sorted source order, so the vault, reports, link index and SARIF are the same for every N (except the `converted:` time stamp). `--jobs 1`, the default, uses no extra process.

## Design notes

- `.docx`, `.xlsx` and `.pptx` are zip files of XML. `convert.py` reads them with `zipfile` and `xml.etree`. No third-party library.
- `legacy.py` holds the converters that need something outside the standard library (`pypdf`, Microsoft Office). Without them, those files are listed under `errors` and the other formats still convert.
- Output goes to `<source path>.md`, so `a.docx` and `a.xlsx` do not collide.
- Output longer than `--max-chars` splits on line boundaries into `<name>.parts/<name>.partNN.md`. The main `.md` file becomes an index stub that links the parts. Every part repeats the front matter.
- The scanner runs on the written output files, parts included, so line numbers match the files you open.
- Detectors: private key blocks, cloud access keys (AWS `AKIA`/`ASIA`, Google `AIza`, Azure `AccountKey=`), passwords in connection strings and URLs, bearer tokens, and high-entropy tokens (24+ characters, mixed case and digits, Shannon entropy of 4.0 or more).
- Previews show at most the first 4 characters of a secret plus its length. Private keys show no characters. `findings.md` and `findings.json` hold the findings.
- One file that fails to convert is recorded under `errors` and does not stop the run.
- The sample generator writes zip files with a fixed timestamp, so the same sample gives the same hash on every run.

## Limits

- Regex detection. It misses secrets in unusual formats and flags some random-looking identifiers.
- The 4-character prefix in a preview can still reveal a short or guessable secret. Treat the report as sensitive.
- A fingerprint is a truncated hash of the secret. Someone who holds the baseline file could test guesses for a weak password. Keep the baseline in a private repository.
- Anyone who edits a source can add `docvault:ignore` and hide a secret. Review the baseline file and the markers like code. A marker works inside one output file; it does not reach across a split point.
- Word: headings, lists, tables, headers and footers, hyperlinks, footnotes and comments. No images or text boxes. Page-number fields are not text. A comment is not tied to the text it marks. Endnotes are not read.
- Excel: stored values, dates, and the formats named above. Currency is `$` with two decimals for the built-in ids only. Other number formats show the raw number. `[hh]:mm` shows a time of day, not the total hours. Formulas show only with `--xlsx-formulas`, and the tool does not calculate them.
- PowerPoint: slide text and notes. The first text on a slide is used as the title. Handout masters and comments are not read.
- Email: attachment content only for txt, csv, md and json up to 200 KB, with `--eml-attachments`. No PDF or Office attachments, no inline images, and the header list is fixed to From, To, Cc and Date.
- Links come from Markdown-style text only (txt, csv, html, eml bodies, and text typed that way in Office files), plus Word hyperlinks. Excel and PowerPoint hyperlink relationships are not read.
- Incremental mode trusts the hash taken before conversion. A file that changes during a run is picked up on the next run. By default it checks only that an output file exists. `--verify-outputs` and `verify` also check the content, using hashes that an old manifest does not hold.
- A custom detector is a regex that you write. A pattern with heavy backtracking can make the scan slow. The rule file is trusted input.
- The zip guard uses the sizes in the zip directory. It looks one level into nested archives, finds them by file name only, and reads each nested archive into memory (at most the unzipped limit).
- PDF: text layer only. No OCR, no tables, and the line order follows the file, which can differ from the page.
- Binary Office: one Office start per file, so it is slow (some seconds per file). PowerPoint has one instance per user. Do not use PowerPoint during a run, and keep `--jobs 1` when the input holds `.ppt` files that can time out, because the stop of one file can stop the others.
- Other types (for example `.msg`, `.rtf`, `.docm`, `.xlsm`, images) are skipped and listed in the summary.

## Data

All sample data is synthetic. Every secret in the samples is fake and planted on purpose by `docvault/samples.py`.

## License

MIT. See `LICENSE`.
