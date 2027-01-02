"""Fail-closed tests for object-level Go mutation test selection."""
import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mutation_scope as ms  # noqa: E402
import mutation_dag as md  # noqa: E402
import object_inventory as oi  # noqa: E402
import rust_mutation_groups as rmg  # noqa: E402


def graph():
    return {"schema": "cic-lab/typeddeps/v2", "nodes": [
        {"id": "example/pkg.changed", "file": "pkg/a.go", "line": 3, "end_line": 5, "test": False,
         "constructs": ["go.func"], "analysis": {"status": "COMPLETE"}, "deps": []},
        {"id": "example/pkg.other", "file": "pkg/a.go", "line": 8, "end_line": 10, "test": False,
         "constructs": ["go.func"], "analysis": {"status": "COMPLETE"}, "deps": []},
        {"id": "example/pkg.TestChanged", "file": "pkg/a_test.go", "line": 3, "end_line": 5, "test": True,
         "entry": True, "constructs": ["go.func"], "analysis": {"status": "COMPLETE"}, "deps": ["example/pkg.changed"]},
        {"id": "example/pkg.TestOther", "file": "pkg/a_test.go", "line": 8, "end_line": 10, "test": True,
         "entry": True, "constructs": ["go.func"], "analysis": {"status": "COMPLETE"}, "deps": ["example/pkg.other"]},
        {"id": "example/pkg.ExampleChanged", "file": "pkg/a_test.go", "line": 12, "end_line": 14, "test": True,
         "constructs": ["go.func"], "analysis": {"status": "COMPLETE"}, "deps": ["example/pkg.changed"]},
        {"id": "example/pkg.TestUnrelated", "file": "pkg/a_test.go", "line": 16, "end_line": 18, "test": True,
         "entry": True, "constructs": ["go.func"], "analysis": {"status": "COMPLETE"}, "deps": []},
    ]}


PLAN = {"tooling_trust": "main", "extractor_errors": {}, "qualified": {"go": ["go.func"]}}


class Build(unittest.TestCase):
    def test_build_maps_only_reaching_test(self):
        scope = ms.build(graph(), PLAN, "abc")
        mode, regex, why = ms.select(scope, "pkg", "pkg/a.go", "a\nb\nold\nd\ne\nf\ng\nh\ni\n",
                                     "a\nb\nnew\nd\ne\nf\ng\nh\ni\n", "abc")
        self.assertEqual((mode, regex, why), ("selected", "^(ExampleChanged|TestChanged)$", "object reachability"))

    def test_unknown_planner_or_unqualified_graph_cannot_make_map(self):
        with self.assertRaisesRegex(ValueError, "not trusted"):
            ms.build(graph(), dict(PLAN, tooling_trust="branch"), "abc")
        with self.assertRaisesRegex(ValueError, "qualification"):
            ms.build(graph(), {**PLAN, "qualified": {"go": []}}, "abc")

    def test_incomplete_graph_cannot_make_map(self):
        g = graph()
        g["nodes"][0]["analysis"] = {"status": "INCOMPLETE"}
        with self.assertRaisesRegex(ValueError, "incomplete"):
            ms.build(g, PLAN, "abc")

    def test_dynamic_call_requires_its_measured_qualification(self):
        g = graph()
        g["nodes"][0]["constructs"].append("go.dynamic_call")
        g["nodes"][0]["opaque"] = ["calls a function-valued variable"]
        with self.assertRaisesRegex(ValueError, "unqualified"):
            ms.build(g, PLAN, "abc")

    def test_examples_are_not_dropped_from_test_scope(self):
        scope = ms.build(graph(), PLAN, "abc")
        mode, regex, _ = ms.select(scope, "pkg", "pkg/a.go", "a\nb\nold\nd\ne\nf\ng\nh\ni\n",
                                   "a\nb\nnew\nd\ne\nf\ng\nh\ni\n", "abc")
        self.assertEqual((mode, regex), ("selected", "^(ExampleChanged|TestChanged)$"))

    def test_opaque_product_function_includes_every_package_test(self):
        g = graph()
        g["nodes"][0]["opaque"] = ["dynamic call"]
        scope = ms.build(g, PLAN, "abc")
        mode, regex, _ = ms.select(scope, "pkg", "pkg/a.go", "a\nb\nold\nd\ne\nf\ng\nh\ni\n",
                                   "a\nb\nnew\nd\ne\nf\ng\nh\ni\n", "abc")
        self.assertEqual((mode, regex), ("full", ""))

    def test_test_with_opaque_dependency_is_always_included(self):
        g = graph()
        g["nodes"][3]["opaque"] = ["unknown dispatch"]
        scope = ms.build(g, PLAN, "abc")
        mode, regex, _ = ms.select(scope, "pkg", "pkg/a.go", "a\nb\nold\nd\ne\nf\ng\nh\ni\n",
                                   "a\nb\nnew\nd\ne\nf\ng\nh\ni\n", "abc")
        self.assertEqual((mode, regex), ("selected", "^(ExampleChanged|TestChanged|TestOther)$"))


class FailClosed(unittest.TestCase):
    def setUp(self):
        self.scope = ms.build(graph(), PLAN, "abc")
        self.original = "a\nb\nold\nd\ne\nf\ng\nh\ni\n"
        self.changed = "a\nb\nnew\nd\ne\nf\ng\nh\ni\n"

    def test_wrong_commit_uses_full(self):
        self.assertEqual(ms.select(self.scope, "pkg", "pkg/a.go", self.original, self.changed, "def")[0], "full")

    def test_unknown_package_file_or_no_change_uses_full(self):
        self.assertEqual(ms.select(self.scope, "missing", "pkg/a.go", self.original, self.changed, "abc")[0], "full")
        self.assertEqual(ms.select(self.scope, "pkg", "pkg/missing.go", self.original, self.changed, "abc")[0], "full")
        self.assertEqual(ms.select(self.scope, "pkg", "pkg/a.go", self.original, self.original, "abc")[0], "full")

    def test_empty_or_broken_scope_uses_full(self):
        self.assertEqual(ms.select({}, "pkg", "pkg/a.go", self.original, self.changed, "abc")[0], "full")
        broken = copy.deepcopy(self.scope)
        broken["packages"]["pkg"]["objects"] = []
        self.assertEqual(ms.select(broken, "pkg", "pkg/a.go", self.original, self.changed, "abc")[0], "full")


def rust_graph():
    return {"schema": "cic-lab/typeddeps/v2", "nodes": [
        {"id": "src/lib.rs::changed().", "file": "src/lib.rs", "line": 3, "end_line": 8, "test": False,
         "constructs": ["rs.fn"], "analysis": {"status": "COMPLETE"}, "deps": []},
        {"id": "src/lib.rs::changed::inner().", "file": "src/lib.rs", "line": 4, "end_line": 5, "test": False,
         "constructs": ["rs.fn"], "analysis": {"status": "COMPLETE"}, "deps": []},
        {"id": "mod_a::test_a().", "file": "src/lib.rs", "line": 12, "end_line": 14, "test": True,
         "entry": True, "constructs": ["rs.fn"], "analysis": {"status": "COMPLETE"}, "deps": ["src/lib.rs::changed()."]},
        {"id": "mod_b::test_b().", "file": "src/lib.rs", "line": 16, "end_line": 18, "test": True,
         "entry": True, "constructs": ["rs.fn"], "analysis": {"status": "COMPLETE"}, "deps": []},
        {"id": "tests/integration::test_c().", "file": "tests/integration.rs", "line": 2, "end_line": 4, "test": True,
         "entry": True, "constructs": ["rs.fn"], "analysis": {"status": "COMPLETE"}, "deps": ["src/lib.rs::changed()."]},
    ]}


RUST_PLAN = {"tooling_trust": "main", "extractor_errors": {}, "qualified": {"rust": ["rs.fn"]}}
RUST_CURRENT = {"schema": "cic-proof-plan/evidence/v1", "commit": "abc", "tests": {
    "rust:cic_primitive_forms::mod_a::test_a": {}, "rust:cic_primitive_forms::mod_b::test_b": {},
    "rust:integration::test_c": {}}}


class RustBuildAndSelect(unittest.TestCase):
    def setUp(self):
        self.scope = ms.build_rust(rust_graph(), RUST_CURRENT, RUST_PLAN, "abc")

    def test_exact_commit_object_reachability_selects_unit_and_integration_tests(self):
        a = ms.rust_select(self.scope, "src/lib.rs:3:2: fn changed", "abc")
        self.assertEqual(a["mode"], "selected")
        self.assertEqual(a["tests"], ["cic_primitive_forms::mod_a::test_a", "integration::test_c"])
        self.assertEqual(a["skip"], ["mod_b::test_b"])

    def test_inner_object_selects_its_own_closure(self):
        self.scope["objects"].append({"file": "src/lib.rs", "line": 4, "end_line": 5,
                                     "tests": ["cic_primitive_forms::mod_b::test_b"], "opaque": False, "analysis": "COMPLETE"})
        a = ms.rust_select(self.scope, "src/lib.rs:4:2: fn changed", "abc")
        self.assertEqual(a["tests"], ["cic_primitive_forms::mod_b::test_b"])
        self.assertEqual(a["skip"], ["mod_a::test_a", "test_c"])

    def test_unqualified_incomplete_wrong_sha_or_unmapped_mutant_falls_back(self):
        self.assertEqual(ms.rust_select(self.scope, "src/lib.rs:3:2: fn changed", "def")["mode"], "full")
        self.assertEqual(ms.rust_select(self.scope, "src/missing.rs:4:2: fn changed", "abc")["mode"], "full")
        g = rust_graph()
        g["nodes"][0]["constructs"] = ["rs.unknown"]
        with self.assertRaisesRegex(ValueError, "unqualified"):
            ms.build_rust(g, RUST_CURRENT, RUST_PLAN, "abc")

    def test_graph_inventory_mismatch_refuses_scope(self):
        current = copy.deepcopy(RUST_CURRENT)
        del current["tests"]["rust:integration::test_c"]
        with self.assertRaisesRegex(ValueError, "do not exactly match"):
            ms.build_rust(rust_graph(), current, RUST_PLAN, "abc")

    def test_libtest_substring_collision_falls_back(self):
        scope = copy.deepcopy(self.scope)
        scope["tests"] = ["target_a::same_test", "target_b::same_test"]
        scope["opaque_tests"] = []
        scope["objects"][0]["tests"] = ["target_a::same_test"]
        self.assertEqual(ms.rust_select(scope, "src/lib.rs:3:2: fn changed", "abc")["mode"], "full")


class RustMutationGroups(unittest.TestCase):
    def test_same_test_scope_groups_mutants_and_falls_back_per_unknown_mutant(self):
        scope = ms.build_rust(rust_graph(), RUST_CURRENT, RUST_PLAN, "abc")
        groups = rmg.make_groups(scope, ["src/lib.rs:3:2: fn changed", "src/lib.rs:17:2: fn other",
                                         "src/not-indexed.rs:4:2: fn unknown"], "abc")
        self.assertEqual(sum(len(g["mutants"]) for g in groups), 3)
        self.assertEqual({g["mode"] for g in groups}, {"selected", "full"})

    def test_aggregate_requires_each_expected_mutant_exactly_once(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            report = os.path.join(d, "outcomes.json")
            out = os.path.join(d, "combined.json")
            row = {"scenario": {"Mutant": {"name": "src/a.rs:1:1: fn a"}}, "summary": "CaughtMutant"}
            with open(report, "w") as fh:
                import json
                json.dump({"outcomes": [row]}, fh)
            rmg.aggregate([report], ["src/a.rs:1:1: fn a"], out)
            self.assertEqual(json.load(open(out))["caught"], 1)
            with self.assertRaisesRegex(ValueError, "exactly once"):
                rmg.aggregate([report], ["src/a.rs:1:1: fn a", "src/a.rs:2:1: fn b"], out)

    def test_cargo_args_keep_full_tests_and_add_only_proven_skips(self):
        self.assertEqual(rmg.cargo_args([]), ["--", "--tests"])
        self.assertEqual(rmg.cargo_args(["mod_b::test_b"]), ["--", "--tests", "--", "--skip", "mod_b::test_b"])


class UnifiedMutationDAG(unittest.TestCase):
    def make_dag(self, directory):
        inventory = oi.normalize(graph(), rust_graph(), "abc")
        inventory_path = os.path.join(directory, "inventory.json")
        plan_path = os.path.join(directory, "plan.json")
        with open(inventory_path, "w") as stream:
            json.dump(inventory, stream)
        with open(plan_path, "w") as stream:
            json.dump({"schema": "cic-proof-plan/plan/v1", "tooling_trust": "main", "tree_commit": "abc",
                       "extractor_errors": {}, "qualified": {"go": ["go.func"], "rust": ["rs.fn"]}}, stream)
        return md.build(inventory_path, plan_path, "abc")

    def test_one_exact_commit_dag_contains_all_language_tests_and_dispatches_adapters(self):
        with tempfile.TemporaryDirectory() as d:
            dag = self.make_dag(d)
        self.assertEqual(dag["schema"], md.SCHEMA)
        self.assertEqual(dag["commit"], "abc")
        self.assertEqual({n["language"] for n in dag["nodes"] if n["kind"] == "test"}, {"go", "rust"})
        self.assertEqual(dag["python"]["fallback"], "full-suite")
        mode, regex, _ = ms.select(dag, "pkg", "pkg/a.go", "a\nb\nold\nd\ne\nf\ng\nh\ni\n",
                                   "a\nb\nnew\nd\ne\nf\ng\nh\ni\n", "abc")
        self.assertEqual((mode, regex), ("selected", "^(ExampleChanged|TestChanged)$"))
        rust_choice = ms.rust_select(dag, "src/lib.rs:3:2: fn changed", "abc")
        self.assertEqual(rust_choice["mode"], "selected")
        self.assertEqual(rust_choice["tests"], ["cic_primitive_forms::mod_a::test_a", "integration::test_c"])
        altered = copy.deepcopy(dag)
        altered["languages"]["rust"]["objects"] = []
        altered.pop("dag_sha256")
        altered["dag_sha256"] = __import__("hashlib").sha256(json.dumps(altered, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(ms.rust_select(altered, "src/lib.rs:3:2: fn changed", "abc")["mode"], "full")

    def test_stale_or_missing_language_adapter_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            dag = self.make_dag(d)
            bad = copy.deepcopy(dag)
            bad["languages"].pop("rust")
            bad.pop("dag_sha256")
            bad["dag_sha256"] = __import__("hashlib").sha256(json.dumps(bad, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            self.assertEqual(ms.rust_select(bad, "src/lib.rs:3:2: fn changed", "abc")["mode"], "full")
            unsigned = copy.deepcopy(dag)
            unsigned["languages"]["rust"]["tests"] = []
            self.assertEqual(ms.rust_select(unsigned, "src/lib.rs:3:2: fn changed", "abc")["mode"], "full")
            tampered = copy.deepcopy(dag)
            tampered["commit"] = "wrong"
            self.assertEqual(ms.rust_select(tampered, "src/lib.rs:3:2: fn changed", "abc")["mode"], "full")


if __name__ == "__main__":
    unittest.main()
