"""Generate the PR proof pipeline .github/workflows/p1-proof.yml from p1.yml.

    python3 tools/proof-plan/gen_p1_proof.py            write the file
    python3 tools/proof-plan/gen_p1_proof.py --check    exit 1 when the file in the repository is not what the generator makes

p1-proof is the sole P1 pipeline on pull requests. Nightly runs the full p1 reference first, then p1-proof on the same event SHA. The proof workflow is generated,
not copied by hand, so that its shared jobs cannot drift from p1. It replaces the source workflow triggers and changes only what the PR proof path needs:

* the workflow name;
* every job gets the display name `proof / <job>`: the checks of a workflow are named by the job alone (`rust`, `quality` ...) and the ruleset
  of `main` requires those names, so a second job called `quality` would be confusable with the required one;
* `workflow_call` takes an explicit graph baseline and comparison flag; nightly can run this workflow after the legacy p1 reference;
* the `inherit` job asks about p1-proof.yml, not p1.yml;
* the jobs `rust` and `go` wait for `proof-plan`, fetch its plan and run their test step through `select_tests.py run` (step 4): the command of p1, minus
  only tests whose earlier result may stand under an authorized plan (evidence and planner from main). An absent or failed plan runs the full p1 test command;
* the job `proof-compare` is added (step 5): after every other job, on manual dual runs it compares conclusions with p1 on the same commit; it is skipped on PRs;
* the job `proof-mutplan` is added (gen_mutation.py): it predicts, from the last nightly FULL on main, which Rust mutant verdicts may stand.
  Full runs use the complete classic Go and Rust mutant populations; both mutation adapters consume the same exact-commit object inventory/DAG,
  and missing or untrusted data falls back to the full suite;
* the job `proof-finish` is added (step 7): the second phase of the planner, after the test jobs: it compares the decisions with what those jobs
  observed in their own runs (select_tests.py --observed-out), traces the reads of the tests that ran, and writes the evidence. The planner does not run the tests again;
* the job `proof-plan` is added (step 2), now only the first phase (decide): the planner of proof-plan.yml, called as a reusable workflow. Nothing waits for it and it is not in
  the `needs` of `quality`: it reports, it decides nothing yet.

Each substitution must match exactly once, otherwise the generator stops: a change in p1.yml that the generator does not understand is an
error, not a silently wrong copy. Job IDs stay aligned with p1; the test checks the explicit planner and mutation dependency changes.
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
SRC = os.path.join(ROOT, ".github", "workflows", "p1.yml")
DST = os.path.join(ROOT, ".github", "workflows", "p1-proof.yml")
PREFIX = "proof / "
HEADER = ("# GENERATED from p1.yml by tools/proof-plan/gen_p1_proof.py: do not edit; change p1.yml or the generator and run it again.\n"
          "# p1-proof is proof-primary for PRs; nightly runs legacy p1 then p1-proof sequentially on one exact SHA.\n")


class Unsupported(Exception):
    """p1.yml has changed in a way the generator does not understand (a substitution did not match exactly once)."""
    pass


def once(text, old, new):
    """`text` with `old` replaced by `new`; Unsupported unless `old` occurs exactly once."""
    if text.count(old) != 1:
        raise Unsupported("expected exactly one %r in p1.yml, found %d" % (old, text.count(old)))
    return text.replace(old, new)


def prefix_job_names(text):
    """`name:` of every job (a key at 4 spaces inside `jobs:`) gets the prefix; a job with no name gets one. The name can be anywhere in
    the block of the job, so the whole block is searched."""
    lines = text.split("\n")
    start = lines.index("jobs:")
    keys = [i for i in range(start + 1, len(lines)) if re.match(r"^  [A-Za-z0-9_-]+:\s*$", lines[i])]
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\S", lines[i])), len(lines))
    out = lines[: start + 1]
    for n, k in enumerate(keys):
        stop = keys[n + 1] if n + 1 < len(keys) else end
        block = lines[k:stop]
        names = [i for i, l in enumerate(block) if re.match(r"^    name:\s*", l)]
        if len(names) > 1:
            raise Unsupported("more than one name in the job " + block[0])
        if names:
            v = re.match(r"^    name:\s*(.*)$", block[names[0]]).group(1).strip()
            if v[:1] in "'\"":
                v = v[0] + PREFIX + v[1:]
            elif '"' in v:
                raise Unsupported("job name with a quote: " + v)
            else:
                v = '"' + PREFIX + v + '"'
            block[names[0]] = "    name: " + v
        else:
            block.insert(1, '    name: "%s%s"' % (PREFIX, block[0].strip()[:-1]))
        out += block
    return "\n".join(out + lines[end:])


PLANNER_JOB = """
  proof-plan:
    name: "proof / proof-plan"
    needs: inherit
    # On a push, inherited-tree detection can show this exact tree already has a proof run; then there is nothing new to plan.
    if: ${{ !cancelled() && needs.inherit.outputs.inherited != 'true' }}
    uses: ./.github/workflows/proof-plan.yml
    with:
      phase: plan
      graph_baseline_kind: ${{ github.event_name == 'pull_request' && 'pr-target' || inputs.graph_baseline_kind || 'full' }}
      graph_baseline_sha: ${{ inputs.graph_baseline_sha || '' }}
    permissions:
      contents: read
      actions: read   # the planner finds and downloads the evidence artifact of an earlier run

  proof-finish:
    name: "proof / proof-finish"
    needs: [inherit, rust, go, proof-plan]
    if: ${{ always() && !cancelled() && needs.inherit.outputs.inherited != 'true' }}   # also when a test job failed: that is what the evidence has to say
    uses: ./.github/workflows/proof-plan.yml
    with:
      phase: finish
    permissions:
      contents: read
      actions: read
"""


DOWNLOAD = """      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        continue-on-error: true   # no plan: the test step runs the command of p1
        with:
          name: proof-plan-data
          path: ${{ runner.temp }}/proof
"""
CHECKOUT = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
# what the job's own run of the tests showed, for the finish phase of the planner (which does not run the tests again)
OBSERVED = """      - uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4.6.2
        if: ${{ always() }}
        continue-on-error: true
        with:
          name: proof-observed-%s
          path: ${{ runner.temp }}/observed-%s.json
          if-no-files-found: ignore
          retention-days: 7
"""
# The code that decides what to skip and observes what ran must not be the pull request's: a pull request on main runs main's select_tests.py (the
# base commit's), anything else the tree's own (a push to main or a run by hand on main is main's code already). Without this a pull request could
# skip its own failing tests and report whatever it likes as the observation the evidence is made of.
CHOOSE = r"""      - name: The code that runs the tests is main's when the pull request is on main
        env:
          EVENT: ${{ github.event_name }}
          BASE_SHA: ${{ github.event.pull_request.base.sha }}
          BASE_REF: ${{ github.event.pull_request.base.ref }}
        run: |
          PTOOL="$GITHUB_WORKSPACE/tools/proof-plan"
          if [ "$EVENT" = pull_request ] && [ "$BASE_REF" = main ] && [ -n "$BASE_SHA" ]; then
            git fetch -q --depth=1 origin "$BASE_SHA" && git cat-file -e "$BASE_SHA:tools/proof-plan/select_tests.py" \
              && mkdir -p "$RUNNER_TEMP/trusted" && git archive "$BASE_SHA" tools/proof-plan | tar -x -C "$RUNNER_TEMP/trusted" \
              && PTOOL="$RUNNER_TEMP/trusted/tools/proof-plan"
          fi
          echo "PTOOL=$PTOOL" >> "$GITHUB_ENV"; echo "Test runner code: $PTOOL"
"""
TEST_STEPS = {
    "rust": ('      - run: cargo +"$RUST_TOOLCHAIN" test --locked\n        working-directory: rust\n',
             CHOOSE + '      - run: python3 "$PTOOL/select_tests.py" run rust --plan "$RUNNER_TEMP/proof/plan.json" --repo . --rust-toolchain "$RUST_TOOLCHAIN" --observed-out "$RUNNER_TEMP/observed-rust.json"\n' + OBSERVED % ("rust", "rust")),
    "go": ("      - run: go test -race -count=1 -rapid.checks=1000 ./...\n        working-directory: go\n",
           CHOOSE + '      - run: python3 "$PTOOL/select_tests.py" run go --plan "$RUNNER_TEMP/proof/plan.json" --repo . --observed-out "$RUNNER_TEMP/observed-go.json"\n' + OBSERVED % ("go", "go")),
}


def job_block(text, job):
    """(start, end) of the text of a job: from its key to the next job key."""
    m = re.search(r"^  %s:\n" % re.escape(job), text, re.M)
    if not m:
        raise Unsupported("job %s not found" % job)
    n = re.search(r"^  [A-Za-z0-9_-]+:\s*$", text[m.end():], re.M)
    return m.start(), (m.end() + n.start() if n else len(text))


def wire_tests(text):
    """Rewire the `rust` and `go` jobs onto the plan: they also need proof-plan, download its plan after their first checkout,
    choose main's select_tests.py on a pull request to main (CHOOSE), and run their tests through `select_tests.py run`, uploading
    what they observed. Unsupported when a job's `needs`, first checkout step or test command is not the one expected."""
    for job, (old, new) in TEST_STEPS.items():
        a, b = job_block(text, job)
        block = text[a:b]
        for what, was, now in (("needs", "    needs: inherit\n", "    needs: [inherit, proof-plan]\n"), ("checkout", CHECKOUT, CHECKOUT + DOWNLOAD), ("test step", old, new)):
            # the first checkout of the job is the first step; a later one (the engine's) is another step
            if block.count(was) != (1 if what != "checkout" else block.count(was)) or block.count(was) < 1:
                raise Unsupported("job %s: expected exactly one %s, found %d" % (job, what, block.count(was)))
            if what == "checkout" and not block.split("    steps:\n", 1)[1].startswith(CHECKOUT):
                raise Unsupported("job %s: the first step is not the checkout" % job)
            block = block.replace(was, now, 1)
        text = text[:a] + block + text[b:]
    return text


def wire_mutation_scope(text):
    """Make the Go diff mutator consume the planner's optional exact-commit map.

    No map (old planner, unqualified extractor, failed plan/download) preserves
    the existing full-package test behavior in mutation_diff_exec.sh.
    """
    a, b = job_block(text, "diff-mutation-go")
    block = text[a:b]
    block = once(block, "    needs: [scope, diff-plan]\n", "    needs: [scope, diff-plan, proof-plan]\n")
    # This job is the diff-only adapter. Full populations use the complete
    # classic jobs, whose test selection is driven by the same Planner DAG.
    checkout = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
    download = checkout + """      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        continue-on-error: true   # no trusted map means full package tests
        with:
          name: proof-plan-data
          path: ${{ runner.temp }}/proof
"""
    block = once(block, checkout, download)
    marker = "            export CIC_MUTATION_SHARD=\"${{ matrix.shard }}/$GO_N\" CIC_MUTATION_LEDGER=\"$Q/out/ledger\" CIC_DIFF_LINES=\"$RUNNER_TEMP/scope/diff-lines.json\" CIC_REPO_ROOT=\"$GITHUB_WORKSPACE\"\n"
    replacement = marker + "            export CIC_MUTATION_SCOPE_FILE=\"$RUNNER_TEMP/proof/mutation-dag.json\" CIC_MUTATION_SCOPE_SHA=\"${{ github.sha }}\"\n"
    block = once(block, marker, replacement)
    return text[:a] + block + text[b:]


def wire_rust_mutation_scope(text):
    """Use the planner's exact Rust object->test map for diff mutants; uncertainty runs the full suite."""
    a, b = job_block(text, "diff-mutation-rust")
    block = text[a:b]
    block = once(block, "    needs: [scope, diff-plan]\n", "    needs: [scope, diff-plan, proof-plan]\n")
    checkout = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
    download = checkout + """      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        continue-on-error: true   # no exact map means full Rust test suite
        with:
          name: proof-plan-data
          path: ${{ runner.temp }}/proof
"""
    block = once(block, checkout, download)
    old = '''            (ulimit -v 6291456; cd rust && CIC_FORMS_ROOT="$GITHUB_WORKSPACE" cargo +"$RUST_TOOLCHAIN" mutants --in-diff "$RUNNER_TEMP/scope/rust.patch" -F "$(cat "$Q/re.txt")" \\
              --output "$Q/mut-rust" --jobs 1 --timeout 120 -- --tests) || true
            cp "$Q/mut-rust/mutants.out/outcomes.json" "$Q/out/outcomes.json"
'''
    new = '''            (ulimit -v 6291456; python3 tools/proof-plan/rust_mutation_groups.py run \\
              --scope "$RUNNER_TEMP/proof/mutation-dag.json" --names "$Q/names.json" \\
              --patch "$RUNNER_TEMP/scope/rust.patch" --commit "${{ github.sha }}" --crate "$GITHUB_WORKSPACE/rust" \\
              --toolchain "$RUST_TOOLCHAIN" --outdir "$Q/mut-rust" --timeout 120)
            cp "$Q/mut-rust/outcomes.json" "$Q/out/outcomes.json"
'''
    block = once(block, old, new)
    return text[:a] + block + text[b:]


def wire_full_mutation_dag(text):
    """Route the full PR mutation population through the shared Planner DAG.

    The listing/sharding population remains cargo-mutants + go-mutesting. The
    DAG controls tests per mutant; missing or stale scopes fall back to each
    language's complete suite. Fast engines are deliberately not the PR gate.
    """
    # Go's executor selects the exact test closure from the unified DAG. Any
    # missing artifact, unknown object, or stale commit retains full-package.
    a, b = job_block(text, "quality-mutation-go")
    block = text[a:b]
    block = once(block, "    needs: [scope, plan]\n", "    needs: [scope, plan, proof-plan]\n")
    checkout = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
    block = once(block, checkout, checkout + DOWNLOAD)
    marker = '          export CIC_MUTATION_SHARD="${{ matrix.shard }}/$GO_N" CIC_MUTATION_LEDGER="$RUNNER_TEMP/q/ledger"\n'
    replacement = marker + '          export CIC_MUTATION_SCOPE_FILE="$RUNNER_TEMP/proof/mutation-dag.json" CIC_MUTATION_SCOPE_SHA="${{ github.sha }}" CIC_REPO_ROOT="$GITHUB_WORKSPACE"\n'
    block = once(block, marker, replacement)
    text = text[:a] + block + text[b:]

    # Rust uses cargo-mutants only to list and shard the complete population;
    # each shard is executed by groups sharing the DAG-proven test closure.
    a, b = job_block(text, "quality-mutation-rust")
    block = text[a:b]
    checkout = "      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n"
    block = once(block, checkout, checkout + DOWNLOAD)
    old_run = gen_mutation.NEW["run"]
    new_run = r'''          EXARGS=(); [ -s "$RUNNER_TEMP/q/ex.txt" ] && EXARGS=(-E "$(cat "$RUNNER_TEMP/q/ex.txt")")
          NAMES="$RUNNER_TEMP/q/names.json"
          [ ! -s "$RUNNER_TEMP/q/rest.json" ] || NAMES="$RUNNER_TEMP/q/rest.json"
          mkdir -p "$RUNNER_TEMP/q/mut-rust"
          COUNT=$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' "$NAMES")
          if [ "$COUNT" -eq 0 ]; then
            echo '{"caught":0,"missed":0,"timeout":0,"unviable":0,"success":0,"total_mutants":0,"outcomes":[]}' > "$RUNNER_TEMP/q/mut-rust/outcomes.json"
          else
            (ulimit -v 6291456; python3 tools/proof-plan/rust_mutation_groups.py run \
              --scope "$RUNNER_TEMP/proof/mutation-dag.json" --names "$NAMES" --patch "" \
              --commit "${{ github.sha }}" --crate "$GITHUB_WORKSPACE/rust" --toolchain "$RUST_TOOLCHAIN" \
              --outdir "$RUNNER_TEMP/q/mut-rust" --timeout 120)
          fi
          mkdir -p "$RUNNER_TEMP/q/mut-rust/mutants.out"
          cp "$RUNNER_TEMP/q/mut-rust/outcomes.json" "$RUNNER_TEMP/q/mut-rust/mutants.out/outcomes.json"
'''
    block = once(block, old_run, new_run)
    text = text[:a] + block + text[b:]
    return text


def wire_fuzz_scope(text):
    """Use exact-commit object-to-fuzz reachability only on the proof PR pipeline."""
    a, b = job_block(text, "fuzz-target")
    block = text[a:b]
    block = once(block, "    needs: scope\n", "    needs: [scope, fuzz-plan]\n")
    block = once(block, "    needs: [scope, fuzz-plan]\n", "    needs: [scope, fuzz-plan]\n    if: ${{ always() }}\n")
    # Use a static one-dimensional matrix. Include-only and dependent-output
    # matrices were skipped by Actions; one scalar target reliably expands
    # into one job per target. Each job's steps are planner-gated.
    import importlib.util
    fuzz_path = os.path.join(ROOT, "tools", "fuzz_matrix.py")
    spec = importlib.util.spec_from_file_location("cic_fuzz_matrix", fuzz_path)
    fuzz = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fuzz)
    entries = [{"lang": lang, "name": name}
               for lang, names in (("go", fuzz.GO_TARGETS), ("rust", fuzz.RUST_TARGETS))
               for name in names]
    targets = ", ".join("%s_%s" % (x["lang"], x["name"]) for x in entries)
    block = once(block, "    if: ${{ needs.scope.outputs.mode != 'light' && needs.scope.outputs.fuzz_matrix != '[]' }}\n", "")
    block = once(block, "      matrix:\n        target: ${{ fromJSON(needs.scope.outputs.fuzz_matrix) }}\n",
                 "      matrix:\n        target: [%s]\n" % targets)
    block = block.replace("${{ matrix.target.lang }}", "${{ matrix.target }}")
    block = block.replace("${{ matrix.target.name }}", "${{ matrix.target }}")
    block = block.replace("${{ matrix.target }} ${{ matrix.target }}", "${{ matrix.target }}")
    block = once(block,
                 "    steps:\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n",
                 "    steps:\n      - id: selected\n        env:\n          TARGET_NAME: ${{ matrix.target }}\n          SELECTED: ${{ needs.fuzz-plan.outputs.selected }}\n        run: |\n          case \"$SELECTED\" in\n            *\"|$TARGET_NAME|\"*) echo 'run=true' >> \"$GITHUB_OUTPUT\" ;;\n            *) echo 'run=false' >> \"$GITHUB_OUTPUT\" ;;\n          esac\n      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0\n        if: ${{ steps.selected.outputs.run == 'true' }}\n")
    for language in ("go", "rust"):
        block = block.replace("if: ${{ matrix.target.lang == '%s' }}" % language,
                              "if: ${{ steps.selected.outputs.run == 'true' && startsWith(matrix.target, '%s_') }}" % language)
    block = block.replace("${TARGET}", "${TARGET#*_}")
    # The proof matrix carries language-qualified IDs (rust_access/go_Access), while
    # cargo-fuzz and the native test commands require the actual target name.
    block = block.replace('"$TARGET"', '"${TARGET#*_}"')
    text = text[:a] + block + text[b:]
    a, b = job_block(text, "fuzz")
    block = text[a:b]
    block = once(block, "    needs: [scope, fuzz-target]\n", "    needs: [scope, fuzz-plan, fuzz-target]\n")
    block = once(block, "          MATRIX: ${{ needs.scope.outputs.fuzz_matrix }}\n",
                 "          MATRIX: ${{ needs.fuzz-plan.outputs.matrix }}\n          MATRIX_COUNT: ${{ needs.fuzz-plan.outputs.matrix_count }}\n")
    block = once(block, "            success) echo \"fuzz: every target of the matrix passed: $MATRIX\" ;;\n",
                 "            success) if [ \"$MATRIX_COUNT\" -eq 0 ]; then echo \"fuzz: not run - no target is needed for this diff\"; else echo \"fuzz: every selected target passed: $MATRIX\"; fi ;;\n")
    block = once(block, "            skipped) test \"$MATRIX\" = '[]' || { echo \"the fuzz targets were needed ($MATRIX) and did not run\"; exit 1; }\n",
                 "            skipped) test \"$MATRIX_COUNT\" = 0 || { echo \"the fuzz targets were needed ($MATRIX) and did not run\"; exit 1; }\n")
    return text[:a] + block + text[b:]


FUZZ_PLAN_JOB = r"""
  fuzz-plan:
    name: "proof / fuzz-plan"
    needs: [scope, proof-plan]
    if: ${{ always() && !cancelled() && needs.scope.result == 'success' }}
    runs-on: ubuntu-latest
    outputs:
      matrix: ${{ steps.select.outputs.matrix }}
      matrix_count: ${{ steps.select.outputs.matrix_count }}
      selected: ${{ steps.select.outputs.selected }}
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
        with:
          fetch-depth: 0
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        with:
          name: diff-scope
          path: ${{ runner.temp }}/scope
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        continue-on-error: true
        with:
          name: proof-plan-data
          path: ${{ runner.temp }}/proof
      - id: select
        env:
          COARSE: ${{ needs.scope.outputs.fuzz_matrix }}
          MODE: ${{ needs.scope.outputs.mode }}
          HEAD_SHA: ${{ github.sha }}
          EVENT: ${{ github.event_name }}
          BASE_REF: ${{ github.event.pull_request.base.ref }}
          BASE_SHA: ${{ github.event.pull_request.base.sha }}
        run: |
          set -e
          mkdir -p "$RUNNER_TEMP/fuzz-scope"
          printf '%s' "$COARSE" > "$RUNNER_TEMP/fuzz-scope/coarse.json"
          git diff --name-only HEAD^1 HEAD | python3 -c 'import json,sys; print(json.dumps([x.rstrip("\n") for x in sys.stdin]))' > "$RUNNER_TEMP/fuzz-scope/changed.json"
          echo '{}' > "$RUNNER_TEMP/fuzz-scope/go-ranges.json"
          if [ -f "$RUNNER_TEMP/scope/diff-lines.json" ]; then cp "$RUNNER_TEMP/scope/diff-lines.json" "$RUNNER_TEMP/fuzz-scope/go-ranges.json"; fi
          if [ -f "$RUNNER_TEMP/scope/rust.patch" ]; then cp "$RUNNER_TEMP/scope/rust.patch" "$RUNNER_TEMP/fuzz-scope/rust.patch"; else : > "$RUNNER_TEMP/fuzz-scope/rust.patch"; fi
          SELECTED="$RUNNER_TEMP/fuzz-scope/coarse.json"
          SELECT_TOOL="$GITHUB_WORKSPACE/tools/proof-plan/fuzz_scope.py"
          if [ "$EVENT" = pull_request ] && [ "$BASE_REF" = main ] && [ -n "$BASE_SHA" ] && git cat-file -e "$BASE_SHA:tools/proof-plan/fuzz_scope.py" 2>/dev/null; then
            mkdir -p "$RUNNER_TEMP/trusted-fuzz"
            git archive "$BASE_SHA" tools/proof-plan/fuzz_scope.py | tar -x -C "$RUNNER_TEMP/trusted-fuzz"
            SELECT_TOOL="$RUNNER_TEMP/trusted-fuzz/tools/proof-plan/fuzz_scope.py"
          elif [ "$EVENT" = pull_request ]; then
            SELECT_TOOL=""
          fi
          if [ "$MODE" = diff ] && [ -n "$SELECT_TOOL" ] && [ -s "$RUNNER_TEMP/proof/fuzz-target-scope.json" ] && python3 "$SELECT_TOOL" select \
              --map "$RUNNER_TEMP/proof/fuzz-target-scope.json" --changed "$RUNNER_TEMP/fuzz-scope/changed.json" \
              --go-ranges "$RUNNER_TEMP/fuzz-scope/go-ranges.json" --rust-patch "$RUNNER_TEMP/fuzz-scope/rust.patch" \
              --coarse "$RUNNER_TEMP/fuzz-scope/coarse.json" --commit "$HEAD_SHA" --out "$RUNNER_TEMP/fuzz-scope/selected.json"; then
            SELECTED="$RUNNER_TEMP/fuzz-scope/selected.json"
          else
            if [ "$MODE" = diff ]; then
              echo 'Exact fuzz target map unavailable or invalid; retaining the full existing language matrix.' | tee -a "$GITHUB_STEP_SUMMARY"
            else
              echo 'Full/light mode: retaining the existing unrefined fuzz matrix.' | tee -a "$GITHUB_STEP_SUMMARY"
            fi
          fi
          MATRIX=$(cat "$SELECTED")
          MATRIX_OBJECT=$(python3 -c 'import json,sys; print(json.dumps({"include": json.load(open(sys.argv[1]))}, separators=(",", ":")))' "$SELECTED")
          MATRIX_COUNT=$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))))' "$SELECTED")
          SELECTED_KEYS=$(python3 -c 'import json,sys; print("|" + "|".join(x["lang"] + "_" + x["name"] for x in json.load(open(sys.argv[1]))) + "|")' "$SELECTED")
          echo "matrix=$MATRIX_OBJECT" >> "$GITHUB_OUTPUT"
          echo "matrix_count=$MATRIX_COUNT" >> "$GITHUB_OUTPUT"
          echo "selected=$SELECTED_KEYS" >> "$GITHUB_OUTPUT"
          echo "Fuzz target matrix: $MATRIX_OBJECT" | tee -a "$GITHUB_STEP_SUMMARY"
"""


import gen_mutation  # noqa: E402

COMPARE_JOB = """
  proof-compare:
    name: "proof / proof-compare"
    needs: [%s]
    if: ${{ always() && !cancelled() && github.event_name != 'pull_request' && inputs.compare_reference == true }}   # enabled only for an intentional same-commit reference comparison
    runs-on: ubuntu-latest
    timeout-minutes: 40   # it waits for the p1 run of the same commit
    permissions:
      contents: read
      actions: read
    steps:
      - uses: actions/checkout@11d5960a326750d5838078e36cf38b85af677262 # v4.4.0
      - uses: actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4.3.0
        continue-on-error: true
        with:
          name: proof-evidence
          path: ${{ runner.temp }}/proof
      - run: |
          # an inherited tree: the planner did not run (nothing to decide, nothing was run), so the planner's own comparison is not asked for; the jobs are
          NOPLAN=""; if [ "$INHERITED" = true ]; then NOPLAN="--no-planner"; fi
          python3 tools/proof-plan/compare_runs.py --repo "$GITHUB_REPOSITORY" --sha "$HEAD_SHA" --event "$EVENT" --own-run "$GITHUB_RUN_ID" \\
            --comparison "$RUNNER_TEMP/proof/comparison.json" $NOPLAN | tee -a "$GITHUB_STEP_SUMMARY"
          exit "${PIPESTATUS[0]}"
        env:
          GH_TOKEN: ${{ github.token }}
          EVENT: ${{ github.event_name }}
          INHERITED: ${{ needs.inherit.outputs.inherited }}
          HEAD_SHA: ${{ github.event.pull_request.head.sha || github.sha }}   # the pull request run is named by the head, not by the merge commit
"""


def generate(src_text):
    """The text of p1-proof.yml made from the text of p1.yml (the substitutions listed in the module doc).

    Pure; raises Unsupported when any substitution does not match exactly once. proof-compare needs every job of the result."""
    t = once(src_text, "name: p1\n", "name: p1-proof\n" + HEADER)
    triggers = """on:
  workflow_dispatch:
    inputs:
      graph_baseline_kind:
        description: "Raw graph comparison baseline"
        type: choice
        options: [auto, pr-target, nightly-previous, full, branch-previous]
        default: auto
      graph_baseline_sha:
        description: "Exact previous nightly FULL commit when selected"
        type: string
        required: false
      compare_reference:
        description: "Compare against a separately dispatched p1 reference run"
        type: boolean
        default: true
  pull_request:
  workflow_call:
    inputs:
      graph_baseline_kind:
        type: string
        default: auto
      graph_baseline_sha:
        type: string
        default: ""
      compare_reference:
        type: boolean
        default: false
"""
    t, n = re.subn(r"(?ms)^on:\n.*?(?=^permissions:\n)", triggers, t)
    if n != 1:
        raise Unsupported("workflow trigger block not found exactly once")
    t = once(t, "      caller: p1\n", "      caller: p1-proof\n")
    t = once(t, "      workflows: p1.yml,corpus.yml\n", "      workflows: p1-proof.yml,corpus.yml\n")
    t = gen_mutation.wire(wire_fuzz_scope(wire_rust_mutation_scope(wire_mutation_scope(wire_tests(t)))), job_block, Unsupported)
    t = wire_full_mutation_dag(t)
    t = prefix_job_names(t)
    ids = re.findall(r"^  ([A-Za-z0-9_-]+):\s*$", t[t.index("\njobs:"):], re.M)
    return t.rstrip("\n") + "\n" + PLANNER_JOB + gen_mutation.MUTPLAN_JOB + FUZZ_PLAN_JOB + COMPARE_JOB % ", ".join(ids + ["proof-plan", "proof-finish", "proof-mutplan", "fuzz-plan"])


def main(argv):
    """Write p1-proof.yml, or with --check compare it with the generator's output and return 1 on a difference."""
    out = generate(open(SRC).read())
    if "--check" in argv:
        have = open(DST).read() if os.path.exists(DST) else None
        if have != out:
            print("p1-proof.yml is not what gen_p1_proof.py makes from p1.yml: run it and commit the result", file=sys.stderr)
            return 1
        return 0
    open(DST, "w").write(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
