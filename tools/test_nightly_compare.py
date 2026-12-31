import unittest
import os
import re
import subprocess

import yaml

from tools.nightly_compare import compare_jobs


def job(name, conclusion="success", duration=10):
    return {"name": name, "conclusion": conclusion,
            "started_at": "2026-12-31T01:00:00Z",
            "completed_at": "2026-12-31T01:00:%02dZ" % duration}


class NightlyCompare(unittest.TestCase):
    def test_equal_legacy_and_proof_results_report_runner_time(self):
        result = compare_jobs([
            job("p1 / rust", duration=20), job("p1 / go", duration=30),
            job("p1-proof / proof / rust", duration=12),
            job("p1-proof / proof / go", duration=17),
            job("p1-proof / proof / proof-plan", duration=4),
        ])
        self.assertTrue(result["matching"])
        self.assertEqual(result["legacy_runner_seconds"], 50)
        self.assertEqual(result["proof_runner_seconds"], 33)
        self.assertEqual(result["proof_only_jobs"], ["proof-plan"])

    def test_different_conclusion_is_not_a_pass(self):
        result = compare_jobs([job("p1 / rust"), job("p1-proof / proof / rust", "failure")])
        self.assertFalse(result["matching"])
        self.assertFalse(result["jobs"][0]["equal"])

    def test_missing_corresponding_job_is_not_a_pass(self):
        result = compare_jobs([job("p1 / rust"), job("p1 / go"), job("p1-proof / proof / rust")])
        self.assertFalse(result["matching"])
        self.assertEqual(result["jobs"][0]["proof"], None)

    def test_unexpected_proof_only_job_is_not_a_pass(self):
        result = compare_jobs([job("p1 / rust"), job("p1-proof / proof / rust"),
                               job("p1-proof / proof / new-job")])
        self.assertFalse(result["matching"])
        self.assertEqual(result["unexpected_proof_only_jobs"], ["new-job"])

    def test_skipped_jobs_without_timestamps_are_not_missing_timing(self):
        skipped = {"name": "p1 / rust", "conclusion": "skipped"}
        proof = {"name": "p1-proof / proof / rust", "conclusion": "skipped"}
        result = compare_jobs([skipped, proof])
        self.assertTrue(result["matching"])
        self.assertEqual(result["timing_missing_jobs"], {"legacy": 0, "proof": 0})

    def test_duplicate_normalized_name_is_rejected(self):
        with self.assertRaises(ValueError):
            compare_jobs([job("p1 / rust"), job("p1-proof / proof / rust"),
                          job("p1-proof / proof / proof / rust")])

    def test_nightly_runs_legacy_before_proof_and_comparison_after_both(self):
        path = os.path.join(os.path.dirname(os.path.dirname(__file__)), ".github", "workflows", "nightly.yml")
        with open(path, encoding="utf-8") as fh:
            workflow = yaml.safe_load(fh)
        jobs = workflow["jobs"]
        self.assertEqual(set(jobs["proof"]["needs"]), {"changed", "p1", "corpus"})
        self.assertEqual(jobs["proof"]["uses"], "./.github/workflows/p1-proof.yml")
        self.assertIn("nightly-previous", jobs["proof"]["with"]["graph_baseline_kind"])
        self.assertEqual(set(jobs["compare"]["needs"]), {"changed", "p1", "corpus", "proof"})
        self.assertIn("compare", jobs["report"]["needs"])
        steps = jobs["changed"]["steps"]
        checkout = next(s for s in steps if s.get("uses", "").startswith("actions/checkout@"))
        self.assertEqual(checkout["with"]["ref"], "${{ github.sha }}")
        for job_spec in jobs.values():
            for step in job_spec.get("steps", []):
                if step.get("run"):
                    script = re.sub(r"\$\{\{.*?\}\}", "X", step["run"], flags=re.S)
                    checked = subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True)
                    self.assertEqual(checked.returncode, 0, (job_spec.get("name"), checked.stderr))


if __name__ == "__main__":
    unittest.main()
