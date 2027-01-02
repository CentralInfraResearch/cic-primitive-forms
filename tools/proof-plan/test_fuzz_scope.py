"""Fail-closed target-level fuzz selection from exact object reachability."""
import copy
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fuzz_scope as fs  # noqa: E402


PLAN = {"tooling_trust": "main", "extractor_errors": {},
        "qualified": {"go": ["go.func"], "rust": ["rs.fn", "rs.type", "rs.const"]}}


def go_graph():
    nodes = [
        {"id": "pkg.changed", "file": "a.go", "line": 2, "end_line": 5, "test": False,
         "constructs": ["go.func"], "analysis": {"status": "COMPLETE"}, "deps": []},
    ]
    for i, target in enumerate(fs.GO_TARGETS):
        nodes.append({"id": "pkg.Fuzz" + target, "file": "fuzz_test.go", "line": i + 1, "end_line": i + 1,
                      "test": True, "entry": True, "constructs": ["go.func"],
                      "analysis": {"status": "COMPLETE"}, "deps": ["pkg.changed"] if target == "Parse" else []})
    return {"schema": "cic-lab/typeddeps/v2", "nodes": nodes}


def rust_graph():
    return {"schema": "cic-lab/typeddeps/v2", "nodes": [
        {"id": "parse().", "file": "src/parse.rs", "line": 2, "end_line": 5, "test": False,
         "constructs": ["rs.fn"], "analysis": {"status": "COMPLETE"}, "deps": []},
        {"id": "validate().", "file": "src/validate.rs", "line": 3, "end_line": 6, "test": False,
         "constructs": ["rs.fn"], "analysis": {"status": "COMPLETE"}, "deps": []},
        {"id": "Node#", "file": "src/node.rs", "line": 1, "end_line": 8, "test": False,
         "constructs": ["rs.type"], "analysis": {"status": "COMPLETE"}, "deps": []},
    ]}


class Build(unittest.TestCase):
    def test_build_rejects_untrusted_or_unqualified_graph(self):
        with self.assertRaisesRegex(ValueError, "main"):
            fs.build(go_graph(), rust_graph(), {**PLAN, "tooling_trust": "branch"}, ".", "abc")
        broken = copy.deepcopy(PLAN)
        broken["qualified"]["go"] = []
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaisesRegex(ValueError, "qualification"):
                fs.build(go_graph(), rust_graph(), broken, d, "abc")

    def test_go_graph_produces_fuzz_entries(self):
        got = fs.build_go(go_graph(), PLAN)
        self.assertIn("Parse", got["objects"][0]["targets"])
        self.assertNotIn("Validate", got["objects"][0]["targets"])

    def test_go_opaque_dependency_keeps_reaching_target_opaque(self):
        graph = go_graph()
        graph["nodes"][0]["opaque"] = True
        self.assertIn("Parse", fs.build_go(graph, PLAN)["opaque_targets"])

    def test_rust_import_roots_resolve_to_product_closure(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(os.path.join(d, "rust", "fuzz", "fuzz_targets"))
            for name in fs.RUST_TARGETS:
                path = os.path.join(d, "rust", "fuzz", "fuzz_targets", name + ".rs")
                with open(path, "w") as f:
                    f.write("use cic_primitive_forms::parse;\n")
            with open(os.path.join(d, "rust", "fuzz", "receipt_check.rs"), "w") as f:
                f.write("use cic_primitive_forms::parse;\n")
            got = fs.build_rust(rust_graph(), PLAN, d)
            self.assertEqual(got["opaque_targets"], [])
            self.assertEqual({o["target"] for o in got["objects"]}, set(fs.RUST_TARGETS))

    def test_unresolved_rust_api_root_marks_only_that_target_opaque(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.path.join(d, "rust", "fuzz", "fuzz_targets")
            os.makedirs(root)
            for name in fs.RUST_TARGETS:
                api = "missing_api" if name == "parse" else "parse"
                with open(os.path.join(root, name + ".rs"), "w") as f:
                    f.write("use cic_primitive_forms::%s;\n" % api)
            with open(os.path.join(d, "rust", "fuzz", "receipt_check.rs"), "w") as f:
                f.write("use cic_primitive_forms::parse;\n")
            got = fs.build_rust(rust_graph(), PLAN, d)
            self.assertEqual(got["opaque_targets"], ["parse"])

    def test_rust_local_modules_and_unknown_macros_are_opaque(self):
        self.assertTrue(fs.rust_source_is_opaque("parse", "mod helper;\nfuzz_target!(|x| helper::run(x));"))
        self.assertTrue(fs.rust_source_is_opaque("parse", "mod helper { fn run() {} }"))
        self.assertTrue(fs.rust_source_is_opaque("parse", "use cic_primitive_forms::parse;\ncustom_expand!(parse);"))
        self.assertFalse(fs.rust_source_is_opaque("parse", "use cic_primitive_forms::parse;\nfuzz_target!(|x| assert!(parse(x).is_ok()));"))


class Select(unittest.TestCase):
    def setUp(self):
        self.scope = {"schema": fs.SCHEMA, "commit": "abc", "go": fs.build_go(go_graph(), PLAN),
                      "rust": {"targets": list(fs.RUST_TARGETS), "opaque_targets": [], "objects": [
                          {"target": "parse", "file": "src/parse.rs", "line": 2, "end_line": 5}]}}

    def test_changed_object_selects_only_reaching_target(self):
        got, _ = fs.target_scope(self.scope, ["go/a.go", "rust/src/parse.rs"], {"go/a.go": [[3, 3]]},
                                 fs.rust_patch_ranges("diff --git a/src/parse.rs b/src/parse.rs\n+++ b/src/parse.rs\n@@ -1,0 +2,1 @@\n+x\n"))
        self.assertEqual(got["go"], ["Parse"])
        self.assertEqual(got["rust"], ["parse"])

    def test_rust_patch_crate_relative_path_matches_repository_graph_path(self):
        self.scope["rust"]["objects"][0]["file"] = "rust/src/parse.rs"
        got, _ = fs.target_scope(self.scope, [], {}, fs.rust_patch_ranges("diff --git a/src/parse.rs b/src/parse.rs\n+++ b/src/parse.rs\n@@ -1,0 +2,1 @@\n+x\n"))
        self.assertEqual(got["rust"], ["parse"])

    def test_target_and_seed_changes_select_direct_target(self):
        got, _ = fs.target_scope(self.scope, ["go/testdata/fuzz/FuzzParse/seed1", "rust/fuzz/fuzz_targets/parse.rs"], {}, {})
        self.assertEqual(got["go"], ["Parse"])
        self.assertEqual(got["rust"], ["parse"])

    def test_shared_corpus_runs_both_languages(self):
        got, _ = fs.target_scope(self.scope, ["corpus/x.yaml"], {}, "")
        self.assertEqual(got, {"go": list(fs.GO_TARGETS), "rust": list(fs.RUST_TARGETS)})

    def test_unknown_mapping_or_unmapped_change_falls_back_language_wide(self):
        got, _ = fs.target_scope(self.scope, ["go/a.go"], {"go/a.go": [[30, 31]]}, {})
        self.assertEqual(got["go"], list(fs.GO_TARGETS))
        got, _ = fs.target_scope(self.scope, ["rust/fuzz/receipt_check.rs"], {}, {})
        self.assertEqual(got["rust"], ["receipt"])

    def test_unaccounted_product_file_edit_forces_language_fallback(self):
        got, _ = fs.target_scope(self.scope, ["go/new.go"], {"go/a.go": [[3, 3]]}, {})
        self.assertEqual(got["go"], list(fs.GO_TARGETS))
        got, _ = fs.target_scope(self.scope, ["rust/src/new.rs"], {}, {})
        self.assertEqual(got["rust"], list(fs.RUST_TARGETS))

    def test_build_configuration_change_widens_even_with_a_direct_target_change(self):
        got, _ = fs.target_scope(self.scope, ["go/go.mod", "rust/Cargo.lock",
                                               "go/testdata/fuzz/FuzzParse/seed1"], {}, {})
        self.assertEqual(got["go"], list(fs.GO_TARGETS))
        self.assertEqual(got["rust"], list(fs.RUST_TARGETS))

    def test_opaque_target_remains_selected_for_any_language_change(self):
        self.scope["rust"]["opaque_targets"] = ["receipt"]
        got, _ = fs.target_scope(self.scope, [], {"go/a.go": [[3, 3]]}, {})
        self.assertIn("receipt", got["rust"])

    def test_wrong_commit_select_uses_existing_coarse_matrix(self):
        with tempfile.TemporaryDirectory() as d:
            def put(name, value):
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    json.dump(value, f)
                return path
            m = put("map.json", self.scope)
            changed = put("changed.json", ["go/a.go"])
            go = put("go.json", {"go/a.go": [[3, 3]]})
            rust = put("rust.patch", "")
            coarse = [{"lang": "go", "name": "Parse"}]
            coarse_path = put("coarse.json", coarse)
            out = os.path.join(d, "out.json")
            self.assertEqual(fs.main(["select", "--map", m, "--changed", changed, "--go-ranges", go,
                                      "--rust-patch", rust, "--coarse", coarse_path,
                                      "--commit", "different", "--out", out]), 0)
            with open(out) as f:
                self.assertEqual(json.load(f), coarse)

    def test_exact_commit_scope_refines_only_the_coarse_language(self):
        with tempfile.TemporaryDirectory() as d:
            def put(name, value):
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    json.dump(value, f)
                return path
            m = put("map.json", self.scope)
            changed = put("changed.json", ["go/a.go"])
            go = put("go.json", {"go/a.go": [[3, 3]]})
            rust = os.path.join(d, "rust.patch")
            with open(rust, "w") as f:
                f.write("")
            coarse = [{"lang": "go", "name": name} for name in fs.GO_TARGETS]
            coarse_path = put("coarse.json", coarse)
            out = os.path.join(d, "out.json")
            self.assertEqual(fs.main(["select", "--map", m, "--changed", changed, "--go-ranges", go,
                                      "--rust-patch", rust, "--coarse", coarse_path,
                                      "--commit", "abc", "--out", out]), 0)
            with open(out) as f:
                self.assertEqual(json.load(f), [{"lang": "go", "name": "Parse"}])

    def test_refined_selection_cannot_expand_the_coarse_target_set(self):
        with tempfile.TemporaryDirectory() as d:
            def put(name, value):
                path = os.path.join(d, name)
                with open(path, "w") as f:
                    json.dump(value, f)
                return path
            m = put("map.json", self.scope)
            changed = put("changed.json", ["go/a.go"])
            go = put("go.json", {"go/a.go": [[3, 3]]})
            rust = os.path.join(d, "rust.patch")
            open(rust, "w").close()
            coarse = [{"lang": "go", "name": "Validate"}]
            coarse_path = put("coarse.json", coarse)
            out = os.path.join(d, "out.json")
            self.assertEqual(fs.main(["select", "--map", m, "--changed", changed, "--go-ranges", go,
                                      "--rust-patch", rust, "--coarse", coarse_path,
                                      "--commit", "abc", "--out", out]), 0)
            with open(out) as f:
                self.assertEqual(json.load(f), [])


if __name__ == "__main__":
    unittest.main()
