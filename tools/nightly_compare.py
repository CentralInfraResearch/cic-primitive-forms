#!/usr/bin/env python3
"""Compare sequential legacy and proof-primary P1 jobs in one nightly run."""
import argparse
from datetime import datetime
import json
import subprocess
import sys

PROOF_ONLY = {"proof-plan", "proof-finish", "proof-mutplan", "fuzz-plan", "proof-compare"}


def classify(name):
    """Return (pipeline, base job name), tolerating GitHub's reusable-workflow prefix variants."""
    if name.startswith("p1 / "):
        return "legacy", name[len("p1 / "):]
    proof_prefix = "p1-proof / "
    if name.startswith(proof_prefix):
        name = name[len(proof_prefix):]
    if name.startswith("proof / "):
        name = name[len("proof / "):]
        # A called workflow may expose both the caller and reusable workflow display names.
        if name.startswith("proof /"):
            name = name[len("proof /"):].lstrip()
        return "proof", name
    return None, None


def seconds(job):
    """Return a job's elapsed runner seconds, or None when timestamps are unavailable."""
    if not job.get("started_at") or not job.get("completed_at"):
        return None
    start = datetime.fromisoformat(job["started_at"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(job["completed_at"].replace("Z", "+00:00"))
    return max(0.0, (end - start).total_seconds())


def compare_jobs(jobs):
    """Compare shared P1 job conclusions and report summed runner seconds for both workflows."""
    groups = {"legacy": {}, "proof": {}}
    totals = {"legacy": 0.0, "proof": 0.0}
    missing_timing = {"legacy": 0, "proof": 0}
    for job in jobs:
        pipeline, key = classify(job.get("name", ""))
        if pipeline is None:
            continue
        if not key or key in groups[pipeline]:
            raise ValueError("missing or duplicate normalized job name: " + job.get("name", ""))
        groups[pipeline][key] = job.get("conclusion")
        duration = seconds(job)
        # A skipped job has no runner interval by definition; don't report it as
        # missing timing evidence. Other jobs without timestamps remain explicit.
        if duration is None and job.get("conclusion") != "skipped":
            missing_timing[pipeline] += 1
        elif duration is not None:
            totals[pipeline] += duration

    if not groups["legacy"] or not groups["proof"]:
        raise ValueError("nightly run does not contain both legacy and proof-primary job sets")
    rows = []
    for name in sorted(groups["legacy"]):
        old = groups["legacy"][name]
        new = groups["proof"].get(name)
        rows.append({"job": name, "legacy": old, "proof": new,
                     "equal": old is not None and old == new})
    extras = sorted(set(groups["proof"]) - set(groups["legacy"]))
    return {"schema": "cic-nightly-pipeline-comparison/v1", "jobs": rows,
            "legacy_jobs": len(groups["legacy"]), "proof_jobs": len(groups["proof"]),
            "proof_only_jobs": extras, "legacy_runner_seconds": round(totals["legacy"], 3),
            "proof_runner_seconds": round(totals["proof"], 3),
            "timing_missing_jobs": missing_timing,
            "matching": all(row["equal"] for row in rows) and set(extras) <= PROOF_ONLY,
            "unexpected_proof_only_jobs": sorted(set(extras) - PROOF_ONLY)}


def gh_json(args):
    """Fetch JSON from GitHub with gh and raise a bounded error on API failure."""
    result = subprocess.run(["gh", "api", *args], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[-400:])
    return result.stdout


def main(argv=None):
    """Verify the run SHA, compare its P1 jobs, and emit the human and JSON reports."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--expected-sha", required=True)
    ap.add_argument("--json-out")
    args = ap.parse_args(argv)
    try:
        base = "repos/%s/actions/runs/%s" % (args.repo, args.run_id)
        actual = gh_json([base, "--jq", ".head_sha"]).strip().strip('"')
        if actual != args.expected_sha:
            raise ValueError("nightly run SHA differs from the requested exact SHA")
        raw = gh_json(["--paginate", base + "/jobs?per_page=100", "--jq", ".jobs[] | @json"])
        jobs = [json.loads(line) for line in raw.splitlines() if line.strip()]
        result = compare_jobs(jobs)
        result["commit"] = actual
        print("### Sequential nightly comparison for `%s`" % actual)
        print("Matched P1 job conclusions: %d/%d" % (sum(x["equal"] for x in result["jobs"]), result["legacy_jobs"]))
        print("Summed runner time: legacy %.1f s; proof-primary %.1f s" %
              (result["legacy_runner_seconds"], result["proof_runner_seconds"]))
        print("Missing timing records: legacy %d; proof-primary %d" %
              (result["timing_missing_jobs"]["legacy"], result["timing_missing_jobs"]["proof"]))
        for row in result["jobs"]:
            if not row["equal"]:
                print("- DIFFERENT `%s`: legacy=%s proof-primary=%s" % (row["job"], row["legacy"], row["proof"]))
        if result["proof_only_jobs"]:
            print("Proof-only planner jobs (not part of P1 conclusion matching): " + ", ".join(result["proof_only_jobs"]))
        if result["unexpected_proof_only_jobs"]:
            print("Unexpected proof-only jobs: " + ", ".join(result["unexpected_proof_only_jobs"]))
        if args.json_out:
            with open(args.json_out, "w", encoding="utf-8") as fh:
                json.dump(result, fh, sort_keys=True, indent=2)
                fh.write("\n")
        return 0 if result["matching"] else 1
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print("nightly comparison unavailable: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
