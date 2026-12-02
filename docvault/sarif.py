"""Write findings as SARIF 2.1.0 for code-scanning tools and CI."""
import json

from .scan import PATTERNS

SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
ERROR_KINDS = {"private_key", "cloud_access_key", "bearer_token", "connection_password"}


def _result(x):
    return {
        "ruleId": x["kind"],
        "level": x.get("severity") or ("error" if x["kind"] in ERROR_KINDS else "warning"),
        "message": {"text": f"Possible {x['kind'].replace('_', ' ')}: {x['preview']}"},
        "locations": [{"physicalLocation": {
            "artifactLocation": {"uri": x["file"]},
            "region": {"startLine": x["line"]}}}],
        "partialFingerprints": {"docvaultFingerprint/v1": x["fingerprint"]},
    }


def to_sarif(summary):
    """Build the SARIF log. Suppressed findings stay in it with a suppressions entry."""
    # Custom kinds come from the detector file, so a kind with no finding still has a rule.
    kinds = sorted({k for k, _, _ in PATTERNS}
                   | set(summary.get("detectors", {}).get("names", [])))
    results = [_result(x) for x in summary["findings"]]
    for x in summary.get("suppressed", []):
        r = _result(x)
        r["suppressions"] = [{"kind": "inSource" if x["reason"] == "inline" else "external",
                              "justification": f"Suppressed by {x['reason']}."}]
        results.append(r)
    notes = [{"level": "error", "message": {"text": f"{e['file']}: {e['error']}"}}
             for e in summary["errors"]]
    return {
        "$schema": SCHEMA,
        "version": "2.1.0",
        "runs": [{
            "tool": {"driver": {
                "name": "docvault",
                "rules": [{"id": k, "shortDescription": {"text": f"Plaintext secret: {k}"}}
                          for k in kinds]}},
            "invocations": [{"executionSuccessful": not summary["errors"],
                             "toolExecutionNotifications": notes}],
            "results": results,
        }],
    }


def write_sarif(path, summary):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(to_sarif(summary), f, indent=2)
