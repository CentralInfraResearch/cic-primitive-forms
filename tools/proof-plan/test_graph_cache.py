import json
import os
import tempfile
import unittest

import graph_cache as gc

SHA_A = "a" * 40
SHA_B = "b" * 40
BUILDER = {name: "digest-" + name for name in gc.BUILDER_FILES}


def graph(src="x"):
    return {"schema": "cic-lab/typeddeps/v2", "nodes": [
        {"id": "pkg.fn", "src_sha256": src, "deps": []},
    ]}


class BaselineSelection(unittest.TestCase):
    def test_pr_uses_exact_target_head(self):
        self.assertEqual(gc.resolve("auto", "pull_request", "main", SHA_A)["commit"], SHA_A)

    def test_pr_without_exact_target_is_rejected(self):
        with self.assertRaises(ValueError):
            gc.resolve("pr-target", "pull_request", "main", "")

    def test_nightly_uses_previous_full_commit(self):
        out = gc.resolve("nightly-previous", "workflow_call", nightly_sha=SHA_B)
        self.assertEqual((out["commit"], out["status"]), (SHA_B, "requested"))

    def test_nightly_without_previous_run_records_no_baseline(self):
        self.assertEqual(gc.resolve("nightly-previous", "workflow_call")["status"], "no-previous-run")

    def test_full_has_no_baseline(self):
        self.assertIsNone(gc.resolve("full", "workflow_dispatch")["commit"])

    def test_branch_previous_is_explicitly_disabled(self):
        out = gc.resolve("branch-previous", "workflow_dispatch", branch_sha=SHA_A)
        self.assertEqual((out["status"], out["commit"]), ("disabled", None))


class GraphArtifact(unittest.TestCase):
    def test_graph_canonicalization_stabilizes_set_order_without_dropping_data(self):
        left = {"schema": "cic-lab/typeddeps/v2", "scope": ["z", "a"], "external": ["b", "a"],
                "nodes": [{"id": "z", "src_sha256": "z", "deps": ["b", "a"], "constructs": ["Y", "X"]},
                          {"id": "a", "src_sha256": "a", "deps": [], "constructs": ["A"]}]}
        right = {"schema": "cic-lab/typeddeps/v2", "scope": ["a", "z"], "external": ["a", "b"],
                 "nodes": [{"id": "a", "src_sha256": "a", "deps": [], "constructs": ["A"]},
                           {"id": "z", "src_sha256": "z", "deps": ["a", "b"], "constructs": ["X", "Y"]}]}
        a = json.dumps(gc.canonical_graph(left), sort_keys=True, separators=(",", ":"))
        b = json.dumps(gc.canonical_graph(right), sort_keys=True, separators=(",", ":"))
        self.assertEqual(a, b)
        self.assertEqual(len(gc.canonical_graph(left)["nodes"]), 2)

    def test_graph_canonicalization_rejects_duplicate_or_missing_node_ids(self):
        for nodes in ([{"id": "x"}, {"id": "x"}], [{"src_sha256": "x"}]):
            with self.subTest(nodes=nodes), self.assertRaises(ValueError):
                gc.canonical_graph({"schema": "cic-lab/typeddeps/v2", "nodes": nodes})

    def test_stamp_and_verify_bind_graph_bytes_to_commit_and_tools(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("go-graph.json", "rust-graph.json"):
                with open(os.path.join(d, name), "w") as f:
                    json.dump(graph(), f)
            plan = {"commit": SHA_A, "extractors": {"go": "g1", "rust": "r1"},
                    "toolchain": {"rustc": "rustc-test"}, "graph_builder": BUILDER}
            pp = os.path.join(d, "plan.json")
            with open(pp, "w") as f:
                json.dump(plan, f)
            with open(os.path.join(d, "graph-cache.json"), "w") as f:
                meta = gc.stamp(d, pp, SHA_A)
                json.dump(meta, f)
            self.assertEqual(gc.verify(d, SHA_A)["commit"], SHA_A)
            self.assertGreater(meta["graphs"]["go"]["size_bytes"], 0)
            self.assertGreater(meta["graphs"]["go"]["gzip_bytes_estimate"], 0)
            with self.assertRaises(ValueError):
                gc.verify(d, SHA_B)

    def test_graph_cache_is_rejected_if_builder_or_toolchain_changes(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("go-graph.json", "rust-graph.json"):
                with open(os.path.join(d, name), "w") as f:
                    json.dump(graph(), f)
            plan = {"commit": SHA_A, "extractors": {"go": "g1", "rust": "r1"},
                    "toolchain": {"rustc": "rustc-test"}, "graph_builder": BUILDER}
            pp = os.path.join(d, "plan.json")
            with open(pp, "w") as f:
                json.dump(plan, f)
            with open(os.path.join(d, "graph-cache.json"), "w") as f:
                json.dump(gc.stamp(d, pp, SHA_A), f)
            changed = dict(plan, graph_builder=dict(BUILDER, **{"plan.py": "different"}))
            with open(pp, "w") as f:
                json.dump(changed, f)
            with self.assertRaises(ValueError):
                gc.verify(d, SHA_A, pp)

    def test_tampered_graph_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("go-graph.json", "rust-graph.json"):
                with open(os.path.join(d, name), "w") as f:
                    json.dump(graph(), f)
            pp = os.path.join(d, "plan.json")
            with open(pp, "w") as f:
                json.dump({"commit": SHA_A, "extractors": {"go": "g1", "rust": "r1"},
                           "toolchain": {"rustc": "test"}, "graph_builder": BUILDER}, f)
            with open(os.path.join(d, "graph-cache.json"), "w") as f:
                json.dump(gc.stamp(d, pp, SHA_A), f)
            with open(os.path.join(d, "go-graph.json"), "a") as f:
                f.write(" ")
            with self.assertRaises(ValueError):
                gc.verify(d, SHA_A)

    def test_graph_delta_reports_node_add_remove_and_dependency_change(self):
        with tempfile.TemporaryDirectory() as d:
            before, after = os.path.join(d, "before.json"), os.path.join(d, "after.json")
            with open(before, "w") as f:
                json.dump(graph(), f)
            with open(after, "w") as f:
                json.dump({"schema": "cic-lab/typeddeps/v2", "nodes": [
                    {"id": "pkg.fn", "src_sha256": "y", "deps": ["pkg.other"]},
                    {"id": "pkg.new", "src_sha256": "z", "deps": []},
                ]}, f)
            result = gc.compare_graphs(before, after)
            self.assertEqual(result["changed"], ["pkg.fn"])
            self.assertEqual(result["added"], ["pkg.new"])
            self.assertEqual(result["removed"], [])
            self.assertIn("does not authorize skipping", result["note"])

    def test_graph_delta_reports_non_dependency_semantic_node_change(self):
        with tempfile.TemporaryDirectory() as d:
            before, after = os.path.join(d, "before.json"), os.path.join(d, "after.json")
            with open(before, "w") as f:
                json.dump({"schema": "cic-lab/typeddeps/v2", "nodes": [
                    {"id": "pkg.fn", "src_sha256": "x", "deps": [], "constructs": ["test_a"]},
                ]}, f)
            with open(after, "w") as f:
                json.dump({"schema": "cic-lab/typeddeps/v2", "nodes": [
                    {"id": "pkg.fn", "src_sha256": "x", "deps": [], "constructs": ["test_b"]},
                ]}, f)
            result = gc.compare_graphs(before, after)
            self.assertEqual(result["changed"], ["pkg.fn"])


if __name__ == "__main__":
    unittest.main()
