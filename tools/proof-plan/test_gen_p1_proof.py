"""p1-proof.yml is what the generator makes from p1.yml, and the job graph is p1's.

    python3 -m unittest test_gen_p1_proof
"""
import os
import subprocess
import sys
import unittest

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gen_p1_proof as g  # noqa: E402

P1 = yaml.safe_load(open(g.SRC))
PROOF = yaml.safe_load(open(g.DST))
PLANNER = yaml.safe_load(open(os.path.join(os.path.dirname(g.DST), "proof-plan.yml")))


class Generated(unittest.TestCase):
    def test_the_file_in_the_repository_is_what_the_generator_makes(self):
        self.assertEqual(g.main(["--check"]), 0)

    def test_same_job_graph(self):
        self.assertEqual(list(P1["jobs"]) + ["proof-plan", "proof-finish", "proof-mutplan", "fuzz-plan", "proof-compare"], list(PROOF["jobs"]))
        for k, j in P1["jobs"].items():
            p = PROOF["jobs"][k]
            for field in ("needs", "if", "strategy", "runs-on", "steps", "outputs", "timeout-minutes"):
                if k in ("rust", "go") and field in ("needs", "steps"):
                    continue   # wired to the planner: see the tests below
                if k == "fuzz-target" and field in ("needs", "if", "strategy", "steps"):
                    continue   # uses the proof-primary object-to-fuzz target matrix
                if k == "fuzz" and field in ("needs", "steps"):
                    continue   # aggregates the refined target matrix
                if k == "diff-mutation-go" and field in ("needs", "if", "steps"):
                    continue   # consumes the planner's optional object-to-test map
                if k == "diff-mutation-rust" and field in ("needs", "steps"):
                    continue   # consumes the planner's optional Rust object-to-test map
                if k == "quality-mutation-rust" and field in ("needs", "if", "steps"):
                    continue   # wired to the carry-over: see the tests below
                if k == "quality-mutation-go" and field in ("needs", "steps"):
                    continue   # full mutant execution consumes the shared exact-commit DAG
                self.assertEqual(j.get(field), p.get(field), (k, field))

    def test_the_planner_job_is_called(self):
        j = PROOF["jobs"]["proof-plan"]
        self.assertEqual(j["uses"], "./.github/workflows/proof-plan.yml")
        self.assertEqual(j["needs"], "inherit")

    def test_base_planner_is_selected_only_when_its_graph_cache_helper_exists(self):
        j = PROOF["jobs"]["proof-plan"]
        planner = PLANNER["jobs"]["plan"]
        choose = next(s["run"] for s in planner["steps"] if s.get("name") == "Choose the planner (from the base of a pull request if it has one, else the code under test)")
        self.assertIn('git cat-file -e "$BASE_SHA:tools/proof-plan/plan.py"', choose)
        self.assertIn('git cat-file -e "$BASE_SHA:tools/proof-plan/graph_cache.py"', choose)
        self.assertEqual(j["with"]["graph_baseline_kind"],
                         "${{ github.event_name == 'pull_request' && 'pr-target' || inputs.graph_baseline_kind || 'full' }}")
        self.assertIn("graph_baseline_sha", j["with"])

    def test_graph_cache_is_exact_and_retained_separately_for_seven_days(self):
        steps = PLANNER["jobs"]["plan"]["steps"]
        uploads = [s["with"] for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")]
        graph = next(a for a in uploads if a.get("name") == "proof-graph-cache")
        evidence = next(a for a in uploads if a.get("name") == "proof-evidence")
        self.assertEqual(graph["retention-days"], 7)
        self.assertEqual(evidence["retention-days"], 90)
        self.assertNotEqual(graph["path"], evidence["path"])
        self.assertIn("--sha \"$SHA\"", next(s["run"] for s in steps if "Resolve and fetch exact raw-graph baseline" in s.get("name", "")))
        cache_step = next(s["run"] for s in steps if s.get("name") == "Assemble seven-day raw graph cache artifact")
        self.assertIn("go-graph.json rust-graph.json graph-cache.json", cache_step)

    def test_rust_and_go_wait_for_the_planner_and_change_only_their_test_step(self):
        for k, cmd in (("rust", 'select_tests.py" run rust'), ("go", 'select_tests.py" run go')):
            self.assertEqual(PROOF["jobs"][k]["needs"], ["inherit", "proof-plan"])
            old, new = P1["jobs"][k]["steps"], PROOF["jobs"][k]["steps"]
            extra = [s for s in new if "download-artifact" in str(s.get("uses")) or "upload-artifact" in str(s.get("uses"))
                     or str(s.get("name", "")).startswith("The code that runs the tests")]
            self.assertEqual(len(new), len(old) + 3)   # the download of the plan, the choice of the code, the upload of what the job observed
            self.assertEqual(len(extra), 3)
            changed = [(a, b) for a, b in zip([s for s in new if s not in extra], old) if a != b]
            self.assertEqual(len(changed), 1, k)
            self.assertIn(cmd, changed[0][0]["run"])
            self.assertTrue(any("download-artifact" in str(s.get("uses")) and s.get("continue-on-error") for s in new))

    def test_nothing_else_waits_for_the_planner(self):
        for k, j in PROOF["jobs"].items():
            needs = j.get("needs", [])
            needs = [needs] if isinstance(needs, str) else needs
            self.assertEqual("proof-plan" in needs, k in ("rust", "go", "quality-mutation-rust", "quality-mutation-go", "diff-mutation-go", "diff-mutation-rust", "proof-finish", "proof-compare", "fuzz-plan"), k)
            self.assertEqual("proof-mutplan" in needs, k in ("quality-mutation-rust", "proof-compare"), k)

    def test_go_diff_mutation_uses_exact_commit_scope_when_available(self):
        job = PROOF["jobs"]["diff-mutation-go"]
        self.assertIn("proof-plan", job["needs"])
        self.assertIn("needs.scope.outputs.mode == 'diff'", job["if"])
        self.assertTrue(any("proof-plan-data" == s.get("with", {}).get("name") and s.get("continue-on-error") for s in job["steps"]))
        run = next(s["run"] for s in job["steps"] if "CIC_MUTATION_SCOPE_FILE" in str(s.get("run", "")))
        self.assertIn("CIC_MUTATION_SCOPE_SHA", run)

    def test_rust_diff_mutation_uses_exact_scope_and_preserves_full_suite_fallback(self):
        job = PROOF["jobs"]["diff-mutation-rust"]
        self.assertIn("proof-plan", job["needs"])
        self.assertTrue(any("proof-plan-data" == s.get("with", {}).get("name") and s.get("continue-on-error") for s in job["steps"]))
        run = next(s["run"] for s in job["steps"] if "rust_mutation_groups.py run" in str(s.get("run", "")))
        for expected in ("mutation-dag.json", "--names", "--patch", "--commit"):
            self.assertIn(expected, run)

    def test_full_mutations_are_proof_dag_gated_not_fast_engine_gated(self):
        scope = "\n".join(str(s.get("run", "")) for s in PROOF["jobs"]["scope"]["steps"])
        self.assertIn("engine=classic", scope)
        self.assertNotIn("engine=fast", scope)
        self.assertNotIn("fast-list", PROOF["jobs"])
        self.assertNotIn("fast-mutation-rust", PROOF["jobs"])
        self.assertNotIn("fast-mutation-go", PROOF["jobs"])
        for language in ("rust", "go"):
            job = PROOF["jobs"]["quality-mutation-" + language]
            self.assertIn("proof-plan", job["needs"])
            self.assertTrue(any(x.get("with", {}).get("name") == "proof-plan-data" for x in job["steps"]))
        self.assertIn("mutation-dag.json", "\n".join(str(s.get("run", "")) for s in PROOF["jobs"]["quality-mutation-go"]["steps"]))

    def test_fuzz_pr_matrix_is_refined_by_exact_proof_map_with_coarse_fallback(self):
        plan = PROOF["jobs"]["fuzz-plan"]
        self.assertEqual(plan["needs"], ["scope", "proof-plan"])
        self.assertIn("always()", plan["if"])
        self.assertIn("matrix", plan["outputs"])
        downloads = [s for s in plan["steps"] if "download-artifact" in str(s.get("uses"))]
        self.assertEqual([x["with"]["name"] for x in downloads], ["diff-scope", "proof-plan-data"])
        select = next(s["run"] for s in plan["steps"] if s.get("id") == "select")
        self.assertIn("fuzz-target-scope.json", select)
        self.assertIn('SELECTED_KEYS=$(python3 -c', select)
        self.assertIn('echo "selected=$SELECTED_KEYS"', select)
        self.assertIn('git archive "$BASE_SHA" tools/proof-plan/fuzz_scope.py', select)
        self.assertIn('SELECT_TOOL="$RUNNER_TEMP/trusted-fuzz/tools/proof-plan/fuzz_scope.py"', select)
        self.assertIn("COARSE", next(s["env"] for s in plan["steps"] if s.get("id") == "select"))
        self.assertIn("retaining the full existing language matrix", select)
        target = PROOF["jobs"]["fuzz-target"]
        self.assertIn("fuzz-plan", target["needs"])
        self.assertEqual(set(target["strategy"]["matrix"]), {"target"})
        self.assertEqual(len(target["strategy"]["matrix"]["target"]), 30)
        self.assertIn("go_Parse", target["strategy"]["matrix"]["target"])
        self.assertIn("rust_parse", target["strategy"]["matrix"]["target"])
        self.assertEqual(target["if"], "${{ always() }}")
        selector = target["steps"][0]
        self.assertEqual(selector["id"], "selected")
        self.assertIn("needs.fuzz-plan.outputs.selected", selector["env"]["SELECTED"])
        self.assertIn("TARGET_NAME", selector["run"])
        self.assertIn('|$TARGET_NAME|', selector["run"])
        self.assertTrue(all("steps.selected.outputs.run" in step.get("if", "")
                            for step in target["steps"][1:]))
        self.assertIn("matrix.target", target["name"])
        self.assertIn("startsWith(matrix.target, 'go_')", str(target))
        self.assertIn("startsWith(matrix.target, 'rust_')", str(target))
        aggregator = PROOF["jobs"]["fuzz"]
        self.assertIn("fuzz-plan", aggregator["needs"])
        self.assertEqual(aggregator["steps"][0]["env"]["MATRIX"], "${{ needs.fuzz-plan.outputs.matrix }}")
        self.assertEqual(aggregator["steps"][0]["env"]["MATRIX_COUNT"], "${{ needs.fuzz-plan.outputs.matrix_count }}")
        self.assertEqual(plan["outputs"]["selected"], "${{ steps.select.outputs.selected }}")
        self.assertIn('"include": json.load', select)
        self.assertIn('echo "matrix_count=$MATRIX_COUNT"', select)
        aggregate_run = aggregator["steps"][0]["run"]
        self.assertIn('test "$MATRIX_COUNT" = 0', aggregate_run)
        self.assertIn('if [ "$MATRIX_COUNT" -eq 0 ]', aggregate_run)

    def test_quality_aggregate_allows_only_zero_count_diff_jobs_to_skip(self):
        quality = PROOF["jobs"]["quality"]
        step = next(s["run"] for s in quality["steps"] if s.get("name") == "The measurements ran")
        env = next(s["env"] for s in quality["steps"] if s.get("name") == "The measurements ran")
        self.assertEqual(env["DIFF_RUST_N"], "${{ needs.diff-plan.outputs.rust_mutants }}")
        self.assertEqual(env["DIFF_GO_N"], "${{ needs.diff-plan.outputs.go_mutants }}")
        self.assertIn("diff_result", step)
        self.assertIn("test \"$result\" = skipped", step)
        self.assertIn("test \"$result\" = success", step)
        helper = step.split("# a job that was skipped", 1)[0].strip()
        for count, result, want in (("0", "skipped", 0), ("0", "success", 1), ("3", "success", 0), ("3", "skipped", 1), ("", "skipped", 1)):
            with self.subTest(count=count, result=result):
                checked = subprocess.run(
                    ["bash", "-c", helper + '\ndiff_result "$1" "$2" Rust', "quality-check", count, result],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    check=False,
                )
                self.assertEqual(checked.returncode, want, checked.stdout + checked.stderr)

    def test_the_compare_job_waits_for_every_other_job_and_nothing_waits_for_it(self):
        c = PROOF["jobs"]["proof-compare"]
        self.assertEqual(set(c["needs"]), (set(PROOF["jobs"]) - {"proof-compare"}))
        self.assertIn("always()", c["if"])
        for k, j in PROOF["jobs"].items():
            n = j.get("needs", [])
            self.assertNotIn("proof-compare", [n] if isinstance(n, str) else n, k)

    def test_the_mutation_shard_is_wired_to_the_carry_over_and_runs_without_it(self):
        j, o = PROOF["jobs"]["quality-mutation-rust"], P1["jobs"]["quality-mutation-rust"]
        self.assertEqual(j["needs"], o["needs"] + ["proof-mutplan", "proof-plan"])
        # a failed or skipped prediction must not skip the shard; the plan and the classic FULL are still required
        for must in ("!cancelled()", "needs.plan.result == 'success'", "mode == 'full'", "engine == 'classic'"):
            self.assertIn(must, j["if"])
        text = "\n".join(str(s.get("run", "")) for s in j["steps"])
        self.assertIn("mutcarry.py merge", text)
        self.assertIn("mutation-dag.json", text)
        self.assertIn("rust_mutation_groups.py run", text)
        self.assertIn('--patch ""', text)
        dl = [s for s in j["steps"] if "download-artifact" in str(s.get("uses"))]
        self.assertTrue(dl and all(s.get("continue-on-error") for s in dl))
        # the merge comes before the upload of the report the gate reads
        names = [s.get("name", s.get("uses", "")) for s in j["steps"]]
        merge_at = next(i for i, s in enumerate(j["steps"]) if "mutcarry.py merge" in str(s.get("run")))
        upload_at = next(i for i, s in enumerate(j["steps"]) if "upload-artifact" in str(s.get("uses")) and s["with"]["name"].startswith("rust-mutants-$"))
        self.assertLess(merge_at, upload_at, names)

    def test_the_planner_has_two_phases_around_the_tests_and_does_not_run_them(self):
        a, f = PROOF["jobs"]["proof-plan"], PROOF["jobs"]["proof-finish"]
        self.assertEqual((a["with"]["phase"], f["with"]["phase"]), ("plan", "finish"))
        self.assertEqual(set(f["needs"]), {"inherit", "rust", "go", "proof-plan"})
        self.assertIn("always()", f["if"])
        for k in ("rust", "go"):
            text = "\n".join(str(s.get("run", "")) for s in PROOF["jobs"][k]["steps"])
            self.assertIn("--observed-out", text)
            up = [s for s in PROOF["jobs"][k]["steps"] if "upload-artifact" in str(s.get("uses"))]
            self.assertEqual([s["with"]["name"] for s in up], ["proof-observed-" + k])
            dl = [s for s in PROOF["jobs"][k]["steps"] if "download-artifact" in str(s.get("uses"))]
            self.assertEqual([s["with"]["name"] for s in dl], ["proof-plan-data"])

    def test_the_test_runner_is_not_the_pull_requests_code(self):
        for k in ("rust", "go"):
            steps = PROOF["jobs"][k]["steps"]
            choose = next(i for i, s in enumerate(steps) if str(s.get("name", "")).startswith("The code that runs the tests"))
            run = next(i for i, s in enumerate(steps) if '"$PTOOL/select_tests.py"' in str(s.get("run")) and " run " in str(s.get("run")))
            self.assertLess(choose, run)
            self.assertIn('"$PTOOL/select_tests.py"', steps[run]["run"])
            self.assertNotIn("tools/proof-plan/select_tests.py", steps[run]["run"])   # not the workspace's copy
            script = steps[choose]["run"]
            self.assertIn('[ "$BASE_REF" = main ]', script)        # only a base that is main is trusted
            self.assertIn('git archive "$BASE_SHA"', script)       # the base commit's code, not the merge's
            self.assertIn('PTOOL="$GITHUB_WORKSPACE/tools/proof-plan"', script)   # the fallback is the tree's own: main's on a run of main

    def test_the_planner_jobs_do_not_run_on_an_inherited_tree(self):
        """A push whose tree a pull request already checked runs nothing in p1 (inherit): the planner's jobs would only cost time (3 minutes against 15 seconds)
        and have nothing to decide or to compare. Each of them says so in its condition; the condition keeps a status function, so a skipped inherit (a pull
        request has none) does not skip them."""
        for k in ("proof-plan", "proof-finish", "proof-mutplan"):
            cond = PROOF["jobs"][k]["if"]
            self.assertIn("needs.inherit.outputs.inherited != 'true'", cond, k)
            self.assertTrue("!cancelled()" in cond or "always()" in cond, k)
            n = PROOF["jobs"][k]["needs"]
            self.assertIn("inherit", [n] if isinstance(n, str) else n, k)
        # the compare still runs (it compares the jobs of the two runs, which are both skipped) but does not ask for the planner's comparison
        cmp_ = PROOF["jobs"]["proof-compare"]
        run = next(s["run"] for s in cmp_["steps"] if "compare_runs.py" in str(s.get("run")))
        self.assertIn("--no-planner", run)
        env = next(s["env"] for s in cmp_["steps"] if "compare_runs.py" in str(s.get("run")))
        self.assertEqual(env["INHERITED"], "${{ needs.inherit.outputs.inherited }}")

    def test_the_prediction_job_never_fails_the_pipeline(self):
        j = PROOF["jobs"]["proof-mutplan"]
        self.assertTrue(j["continue-on-error"])
        self.assertEqual(j["needs"], ["scope", "inherit"])

    def test_missing_nightly_workflow_means_no_prediction_but_other_api_errors_fail(self):
        import subprocess
        import tempfile

        job = PROOF["jobs"]["proof-mutplan"]
        script = next(s["run"] for s in job["steps"] if s.get("name") == "The last nightly FULL on main")
        for mode, expected_rc in (("missing-workflow", 0), ("other-error", 2)):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as d:
                bindir = os.path.join(d, "bin")
                os.mkdir(bindir)
                gh = os.path.join(bindir, "gh")
                with open(gh, "w", encoding="utf-8") as f:
                    f.write("#!/bin/sh\n")
                    f.write('if [ "$GH_FAKE_MODE" = missing-workflow ]; then echo "HTTP 404: workflow nightly.yml not found on the default branch" >&2; exit 1; fi\n')
                    f.write("echo 'synthetic API error' >&2\nexit 2\n")
                os.chmod(gh, 0o755)
                env = os.environ.copy()
                env.update({"PATH": bindir + os.pathsep + env["PATH"], "GH_FAKE_MODE": mode,
                            "RUNNER_TEMP": d, "GITHUB_OUTPUT": os.path.join(d, "output")})
                p = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", script],
                                   env=env, text=True, capture_output=True)
                self.assertEqual(p.returncode, expected_rc, p.stderr)
                if mode == "missing-workflow":
                    self.assertIn("no prediction; the full mutation set remains selected", p.stdout)
                else:
                    self.assertIn("synthetic API error", p.stderr)

    def test_every_shell_script_of_the_two_workflows_parses(self):
        """A quoting slip in a `run:` block fails only when the step runs, and a job with continue-on-error hides it behind a green mark."""
        import re
        import subprocess
        planner = yaml.safe_load(open(os.path.join(os.path.dirname(g.DST), "proof-plan.yml")))
        bad = []
        for wf in (PROOF, planner):
            for jn, j in wf["jobs"].items():
                for s in j.get("steps", []):
                    r = s.get("run")
                    if r:
                        r = re.sub(r"\$\{\{.*?\}\}", "X", r, flags=re.S)
                        p = subprocess.run(["bash", "-n"], input=r, text=True, capture_output=True)
                        if p.returncode:
                            bad.append((jn, s.get("name", r[:40]), p.stderr[:80]))
        self.assertEqual(bad, [])

    def test_the_trusted_copy_of_the_planner_has_every_sibling_it_imports(self):
        """The planner of the base commit is extracted with `git archive`; a module of tools/ that tools/proof-plan imports (mutcarry takes shard_plan
        and quality_gate from the parent directory) must be in that archive, or the self-test of every pull request on main fails to import."""
        import re
        here = os.path.dirname(os.path.abspath(__file__))
        tools = os.path.dirname(here)
        siblings = {m[:-3] for m in os.listdir(tools) if m.endswith(".py")}
        used = set()
        for f in os.listdir(here):
            if f.endswith(".py"):
                used |= {m for m in re.findall(r"^import (\w+)", open(os.path.join(here, f)).read(), re.M) if m in siblings}
        archive = next(l for l in open(os.path.join(os.path.dirname(g.DST), "proof-plan.yml")) if "git archive" in l)
        self.assertTrue(used)
        for m in used:
            self.assertIn("tools/%s.py" % m, archive, m)

    def test_dual_starts_both_methodologies_and_asks_for_nothing_else(self):
        import re
        import subprocess
        d = yaml.safe_load(open(os.path.join(os.path.dirname(g.DST), "dual.yml")))
        on = d[True] if True in d else d["on"]
        self.assertEqual(set(on), {"workflow_dispatch"})
        self.assertEqual(d["permissions"], {"contents": "read", "actions": "write"})
        run = d["jobs"]["both"]["steps"][0]["run"]
        self.assertIn("gh workflow run p1.yml", run)
        self.assertIn("gh workflow run p1-proof.yml", run)
        p = subprocess.run(["bash", "-n"], input=re.sub(r"\$\{\{.*?\}\}", "X", run, flags=re.S), text=True, capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_every_job_is_named_apart_from_the_required_checks(self):
        for k, j in PROOF["jobs"].items():
            self.assertTrue(j["name"].startswith("proof / "), k)
            self.assertNotEqual(j["name"], k)

    def test_matrix_job_name_is_kept_after_the_prefix(self):
        self.assertEqual(PROOF["jobs"]["fuzz-target"]["name"], "proof / fuzz-target (${{ matrix.target }})")
        fuzz_steps = "\n".join(step.get("run", "") for step in PROOF["jobs"]["fuzz-target"]["steps"])
        self.assertIn('fuzz run "${TARGET#*_}"', fuzz_steps)
        self.assertIn('Fuzz${TARGET#*_}', fuzz_steps)

    def test_triggers(self):
        on = PROOF[True] if True in PROOF else PROOF["on"]  # PyYAML reads the key `on` as True
        self.assertEqual(set(on), {"workflow_dispatch", "pull_request", "workflow_call"})
        self.assertEqual(on["workflow_call"]["inputs"]["compare_reference"]["default"], False)
        self.assertEqual(on["workflow_dispatch"]["inputs"]["compare_reference"]["default"], True)

        p1_on = P1[True] if True in P1 else P1["on"]
        self.assertEqual(set(p1_on), {"workflow_dispatch", "workflow_call", "push"})

        planner = yaml.safe_load(open(os.path.join(os.path.dirname(g.DST), "proof-plan.yml")))
        planner_on = planner[True] if True in planner else planner["on"]
        self.assertEqual(set(planner_on), {"workflow_dispatch", "workflow_call", "push"})

    def test_pull_request_has_no_parallel_baseline_or_standalone_planner(self):
        compare = PROOF["jobs"]["proof-compare"]
        self.assertIn("github.event_name != 'pull_request'", compare["if"])

    def test_inherit_asks_about_itself(self):
        w = PROOF["jobs"]["inherit"]["with"]
        self.assertEqual((w["caller"], w["workflows"]), ("p1-proof", "p1-proof.yml,corpus.yml"))

    def test_an_unknown_shape_of_p1_is_an_error(self):
        with self.assertRaises(g.Unsupported):
            g.generate("name: other\njobs: {}\n")
        with self.assertRaises(g.Unsupported):
            g.generate(open(g.SRC).read().replace("      caller: p1\n", "      caller: p1\n      caller: p1\n"))


if __name__ == "__main__":
    unittest.main()
