#!/usr/bin/env python3
"""Reference oracle for the Night Shift acceptance plan (rule v1).

For each batch in a fixture file (a JSON array of batches, as supplied in
phase-1/synthetic-data/), this script:

  * writes the exact request body that the operator submits
    (bodies/<team_id>__<batch_id>.json), and
  * writes the expected outcome (<team_id>__<batch_id>.expected.json):
    either the deterministic fields of the report or the rejection diagnostic.

input_sha256 is the SHA-256 of the body file, so an operator can check it with
`sha256sum`. Fields that depend on the run (artifact_version, published_at)
are not predicted and are ignored when comparing.

Usage:
  python3 expected_reports.py FIXTURE.json OUT_DIR            # one file per batch
  python3 expected_reports.py FIXTURE.json OUT_DIR --summary  # one summary file
Standard library only.
"""
import hashlib
import json
import math
import sys
from pathlib import Path

RULE_VERSION = "v1"
THRESHOLD = 8.0
MAX_READINGS = 10_000


def body_bytes(batch):
    return (json.dumps(batch, indent=2) + "\n").encode("utf-8")


def validate(batch):
    """Return a list of diagnostics; empty means the batch is valid (section 1.3)."""
    errors = []
    for field in ("team_id", "batch_id"):
        if not isinstance(batch.get(field), str) or not batch.get(field):
            errors.append({"field": field, "rule": "NON_EMPTY_STRING"})
    readings = batch.get("readings")
    if not isinstance(readings, list) or not readings:
        errors.append({"field": "readings", "rule": "NON_EMPTY_ARRAY"})
        return errors
    if len(readings) > MAX_READINGS:
        errors.append({"field": "readings", "rule": "TOO_MANY_READINGS"})
    seen = set()
    for index, reading in enumerate(readings):
        where = {"index": index}
        rid = reading.get("reading_id") if isinstance(reading, dict) else None
        if isinstance(rid, str) and rid:
            where["reading_id"] = rid
            if rid in seen:
                errors.append({**where, "rule": "DUPLICATE_READING_ID"})
            seen.add(rid)
        else:
            errors.append({**where, "rule": "MISSING_READING_ID"})
        value = reading.get("vibration_mm_s") if isinstance(reading, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append({**where, "rule": "NOT_A_NUMBER"})
        elif not math.isfinite(value):
            errors.append({**where, "rule": "NOT_FINITE"})
        elif value < 0:
            errors.append({**where, "rule": "NEGATIVE_VALUE"})
    return errors


def expected_outcome(batch, sha):
    errors = validate(batch)
    key = {"team_id": batch.get("team_id"), "batch_id": batch.get("batch_id")}
    if errors:
        return {**key, "status": "REJECTED", "input_sha256": sha, "diagnostic": errors}
    alerts = [r["reading_id"] for r in batch["readings"] if r["vibration_mm_s"] >= THRESHOLD]
    return {
        **key,
        "status": "PUBLISHED",
        "rule_version": RULE_VERSION,
        "normal_count": len(batch["readings"]) - len(alerts),
        "alert_count": len(alerts),
        "alert_reading_ids": alerts,
        "input_sha256": sha,
    }


def main(argv):
    if len(argv) not in (3, 4) or (len(argv) == 4 and argv[3] != "--summary"):
        sys.exit(__doc__)
    batches = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    out = Path(argv[2])
    summary = len(argv) == 4
    (out if summary else out / "bodies").mkdir(parents=True, exist_ok=True)
    results = []
    for batch in batches:
        body = body_bytes(batch)
        sha = hashlib.sha256(body).hexdigest()
        result = expected_outcome(batch, sha)
        results.append(result)
        if not summary:
            name = f"{batch.get('team_id')}__{batch.get('batch_id')}"
            (out / "bodies" / f"{name}.json").write_bytes(body)
            (out / f"{name}.expected.json").write_text(json.dumps(result, indent=2) + "\n")
    if summary:
        published = [r for r in results if r["status"] == "PUBLISHED"]
        report = {
            "fixture": Path(argv[1]).name,
            "batches": len(results),
            "published": len(published),
            "rejected": len(results) - len(published),
            "readings": sum(r["normal_count"] + r["alert_count"] for r in published),
            "normal": sum(r["normal_count"] for r in published),
            "alert": sum(r["alert_count"] for r in published),
            "per_batch": [
                {k: r[k] for k in ("team_id", "batch_id", "status", "normal_count", "alert_count", "input_sha256") if k in r}
                for r in results
            ],
        }
        (out / f"{Path(argv[1]).stem}.summary.json").write_text(json.dumps(report, indent=2) + "\n")
    for r in results:
        detail = (f"normal={r['normal_count']} alert={r['alert_count']} ids={r['alert_reading_ids']}"
                  if r["status"] == "PUBLISHED" else f"diagnostic={[e['rule'] for e in r['diagnostic']]}")
        if not summary:
            print(f"{r['team_id']}/{r['batch_id']}: {r['status']} {detail}")
    if summary:
        print(json.dumps({k: report[k] for k in ("fixture", "batches", "published", "rejected", "readings", "normal", "alert")}))


if __name__ == "__main__":
    main(sys.argv)
