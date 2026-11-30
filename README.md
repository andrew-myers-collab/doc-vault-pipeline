# doc-vault-pipeline

Teams keep knowledge in Word, Excel and PowerPoint files that search tools and language models cannot read well, and those files often hold pasted passwords and keys. `docvault` converts a folder of office documents into a Markdown vault with source, hash and date front matter, and scans every output file for plaintext secrets. It writes a findings report with redacted previews.

## Quick start

Needs Python 3.9 or later. No dependencies.

```
py -3 -m docvault demo
```

This generates synthetic documents in `demo_out/input`, converts them to `demo_out/vault`, and prints the findings. To convert your own folder:

```
py -3 -m docvault convert IN_DIR OUT_DIR [--max-chars 20000]
```

Other command: `py -3 -m docvault samples OUT_DIR` writes only the sample documents. Run the tests with `py -3 -m unittest discover -s tests`.

## Sample output (real run of the demo)

```
Converted 7 files, skipped 1, errors 0, findings 5
  engineering/deploy_runbook.docx.md:13 [cloud_access_key] Service account key: AKIA[REDACTED:20]
  engineering/deploy_runbook.docx.md:15 [connection_password] Connection: Server=db.example.test;Database=demo;User Id=demo_user;Password=Dem0[REDACTED:13]
  engineering/kickoff.pptx.md:14 [high_entropy] - Shared secret: q8Zk[REDACTED:31]
  engineering/notes.txt.md:10 [private_key] [REDACTED PRIVATE KEY BLOCK]
  finance/budget.xlsx.md:18 [bearer_token] | api_token | Bearer eyJh[REDACTED:59] |
Report: demo_out\vault\findings.md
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

## Design notes

- `.docx`, `.xlsx` and `.pptx` are zip files of XML. `convert.py` reads them with `zipfile` and `xml.etree`. No third-party library.
- Output goes to `<source path>.md`, so `a.docx` and `a.xlsx` do not collide.
- Output longer than `--max-chars` splits on line boundaries into `<name>.parts/<name>.partNN.md`. The main `.md` file becomes an index stub that links the parts. Every part repeats the front matter.
- The scanner runs on the written output files, parts included, so line numbers match the files you open.
- Detectors: private key blocks, cloud access keys (AWS `AKIA`/`ASIA`, Google `AIza`, Azure `AccountKey=`), passwords in connection strings and URLs, bearer tokens, and high-entropy tokens (24+ characters, mixed case and digits, Shannon entropy of 4.0 or more).
- Previews show at most the first 4 characters of a secret plus its length. Private keys show no characters. `findings.md` and `findings.json` hold the findings.
- One file that fails to convert is recorded under `errors` and does not stop the run.

## Limits

- Regex detection. It misses secrets in unusual formats and flags some random-looking identifiers.
- The 4-character prefix in a preview can still reveal a short or guessable secret. Treat the report as sensitive.
- Word: headings, lists, tables and plain text only. No images, comments, headers or footers.
- Excel: stored values only. No formulas, number formats, or dates (dates appear as serial numbers).
- PowerPoint: slide text only. The first text on a slide is used as the title. No notes.
- Legacy `.doc`, `.xls`, `.ppt` and `.pdf` are skipped and listed in the summary.
- Zip-based formats are not checked for zip bombs.

## Data

All sample data is synthetic. Every secret in the samples is fake and planted on purpose by `docvault/samples.py`.

## License

MIT. See `LICENSE`.
