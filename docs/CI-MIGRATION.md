# Moving the CI to the planner pipeline: plan and gate inventory

Source of the new pipeline: CentralInfraResearch/forms-mini-corpus. Taken from cic-primitive-forms `main` at 4dff9aa.
Decided by the owner: the thresholds of this repository stay; `evidence.yml` and `evidence-probes.yml` stay in the first round (only
their lookup of run names is adjusted).

## Order

1. In forms-mini-corpus: configuration instead of built-in paths, a stack for declared commands, mutation judged by a threshold.
2. In the fork: the new pipeline beside the old one.
3. Compare both on the same commits and planted defects; measure times.
4. Remove the old workflows in the fork.
5. Upstream pull request 1 (new beside old), then the owner switches the required checks, then pull request 2 (remove old).

## Inventory

Stack states: `exists` (the mini pipeline has it), `adapt` (has it, needs configuration or a threshold), `new`.
A required check is one of the twelve the upstream `main` demands today.

| old (workflow / job) | required check | new | state |
|---|---|---|---|
| p1 `rust`: fmt, clippy, tests | `rust` | `lint`, `unit-rust` | adapt |
| p1 `rust`: engine vectors and cases, engine harness | `rust` | `checks` | new |
| p1 `go`: gofmt, vet, `-race`, rapid checks, mutation exec tests | `go` | `lint`, `unit-go` (race and rapid settings), `checks` | adapt |
| p1 `branch-coverage`, with its seeded proof | `branch-coverage` | `coverage`, its red case in `faults` | adapt |
| p1 `quality-lines` | `quality-lines` | `coverage` (line) | adapt |
| p1 `quality-mutation-*`, `diff-*`, `diff-gamma`, `fast-*`, `quality` with its seeded proofs | `quality` | `mutation-*`, `mutesting` nightly, `faults`; above 90 %, and all killed below 10 mutants; Rust also with cargo-gamma | adapt |
| p1 `shadow-gamma` | - | dropped: a measurement run, gates nothing | drop |
| p1 `fuzz-target`, `fuzz` with canaries | `fuzz` | `fuzz-rust`, `fuzz-go` (15 Rust targets and the Go ones, 60 s), canaries in `faults` | adapt |
| p1 `seeded-defects` | `seeded-defects` | `seeded` (all files, not the canonical ones only) | adapt |
| p1 `parity` | `parity` | `differential` for the generated inputs, `checks` for the corpora and the end-to-end proof | new |
| p1 `edit-proof`, `diff-proof`, `patch-proof` | - | `checks` | new |
| p1 `quality-gate-selftest` | `quality-gate-selftest` | `checks`; tools tests that die with their tool are dropped with it | new |
| p1 `evidence-selftest` | `evidence-selftest` | `checks` | new |
| p1 `scope` | `scope` | the planner | exists |
| p1 `inherit` | - | none at first: `main` runs full | drop |
| corpus: conformance, coverage, grammar self-test and identity | `corpus` | `checks` | new |
| docgate | - | `checks` | new |
| l2-engine | - | `checks` | new |
| branchcov (qualification of the measurement tools) | - | `checks`, when the tools change | new |
| nightly: full on `main`, and a pull request or issue when it fails | - | nightly; **the failure report is missing in the mini pipeline** | new |
| proof-plan, p1-proof, dual | - | the planner replaces them | drop |
| c0-selftest (research module) | - | `checks`, when that module changes | new |
| coverage-spike (spike branches only) | - | dropped | drop |
| evidence, evidence-probes | - | kept; `EVIDENCE_ENABLED` is not set today, so their jobs are skipped | keep |

## Open

- The twelve required check names: the new CI reports one check (`gate`, from the App). The owner changes the ruleset at step 5.
- The GitHub App, the `gate` environment and its key have to be set up on the fork, later on upstream.
- The number of mutants and the time of a run on this repository are not measured yet.

## Selecting the declared checks

A check in `ci/project.json` may name `paths` (changed files) and `reaches` (regular expressions on the affected objects of the DAG).
The parity and proof checks reach their dump tests, so a change runs only those whose dump test depends on it. Measured on the graph of
this repository: this separates the Go operations well, while every Rust dump test reaches nearly all of `rust/src`, so a Rust change
runs practically all of them. The evaluator has no DAG and requires checks by `paths` only. A pattern that names no object stops the plan.

## Taking over the gate's verdict, and the first gate

A push to `main` runs nothing when the merged tree is bit for bit the tree the gate judged, the merge did not change the CI, and the
latest `gate` check on the pull request head was written by the gate App with success (`ci/inherit.py`). An inherited run has no CI root
and scanned nothing, so a release needs a manual full run first. Long fuzzing and the fault cases then run in the nightly and in releases.

`docgate` is the first step of the plan job: an undocumented declaration stops the run before any stack starts.

<!-- gate probe, not to be merged -->
