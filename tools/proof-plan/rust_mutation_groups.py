"""Run exact diff-mutant groups against only their proven Rust test closure.

If the exact planner inventory and SCIP graph cannot prove a safe test set, the
mutant is assigned the complete `cargo test --tests` suite. The caller still
uses the original listed-mutant population and the ordinary quality gate.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mutation_scope as ms  # noqa: E402
from shard_plan import PlanError, regex_of  # noqa: E402


def make_groups(scope, names, commit):
    """Group Rust mutants by proven test exclusions, with a full-suite fallback group."""
    groups = {}
    for name in names:
        choice = ms.rust_select(scope, name, commit)
        key = tuple(choice["skip"]) if choice["mode"] == "selected" else None
        groups.setdefault(key, []).append(name)
    rows = []
    for skip, mutants in sorted(groups.items(), key=lambda row: (row[0] is not None, row[0] or ())):
        rows.append({"mutants": sorted(mutants), "skip": list(skip or []),
                     "mode": "selected" if skip is not None else "full"})
    return rows


def cargo_args(skip):
    """cargo-mutants trailing args: Cargo selects test targets, libtest excludes unrelated tests."""
    args = ["--", "--tests"]
    if skip:
        args += ["--"] + [part for name in skip for part in ("--skip", name)]
    return args


def aggregate(reports, expected, out):
    """Combine group reports only when every expected mutant appears exactly once."""
    outcomes = []
    seen = []
    totals = {"caught": 0, "missed": 0, "timeout": 0, "unviable": 0}
    summary = {"CaughtMutant": "caught", "MissedMutant": "missed", "Timeout": "timeout", "Unviable": "unviable"}
    for path in reports:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        rows = doc.get("outcomes")
        if not isinstance(rows, list):
            raise ValueError("missing cargo-mutants outcomes in " + path)
        for row in rows:
            scenario = row.get("scenario", {})
            mutant = scenario.get("Mutant", {}) if isinstance(scenario, dict) else {}
            name = mutant.get("name")
            verdict = row.get("summary")
            if not isinstance(name, str) or verdict not in summary:
                raise ValueError("unrecognized or non-mutant outcome in " + path)
            seen.append(name)
            totals[summary[verdict]] += 1
            outcomes.append(row)
    if sorted(seen) != sorted(expected) or len(seen) != len(set(seen)):
        raise ValueError("group reports do not cover the planned mutant list exactly once")
    result = dict(totals, success=0, total_mutants=len(outcomes), outcomes=outcomes)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, sort_keys=True, indent=1)
        fh.write("\n")


def run_groups(scope_path, names_path, patch, commit, crate, toolchain, outdir, timeout=120):
    """Run each exact Rust mutant group after a full unmutated test baseline."""
    scope = None
    if scope_path and os.path.isfile(scope_path):
        try:
            with open(scope_path, encoding="utf-8") as fh:
                scope = json.load(fh)
        except (OSError, ValueError):
            print("Rust mutation test scope unreadable; full-suite fallback")
    with open(names_path, encoding="utf-8") as fh:
        names = json.load(fh)
    if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
        raise PlanError("shard mutant names are malformed or empty")
    if scope is None:
        groups = [{"mutants": names, "skip": [], "mode": "full"}]
        print("Rust mutation test scope unavailable; full-suite fallback")
    else:
        groups = make_groups(scope, names, commit)
    # cargo-mutants' baseline=skip is safe only after this complete unmutated test run.
    baseline = subprocess.run(["cargo", "+" + toolchain, "test", "--locked", "--tests"], cwd=crate)
    if baseline.returncode:
        raise PlanError("full Rust baseline failed; no mutant was run")
    os.makedirs(outdir, exist_ok=True)
    reports = []
    for i, group in enumerate(groups):
        group_names = os.path.join(outdir, "group-%03d-names.json" % i)
        with open(group_names, "w", encoding="utf-8") as fh:
            json.dump(group["mutants"], fh)
        regex = regex_of(group["mutants"])
        list_cmd = ["cargo", "+" + toolchain, "mutants", "--list", "--json"]
        if patch:
            list_cmd += ["--in-diff", patch]
        listed = subprocess.run(list_cmd + ["-F", regex],
                                cwd=crate, capture_output=True, text=True)
        if listed.returncode:
            raise PlanError("cargo-mutants failed to list a planned group")
        selected_path = os.path.join(outdir, "group-%03d-selected.json" % i)
        with open(selected_path, "w", encoding="utf-8") as fh:
            fh.write(listed.stdout)
        # Reuse the repository's exact-list verifier before each mutation group.
        verified = subprocess.run([sys.executable, os.path.join(os.path.dirname(__file__), "..", "shard_plan.py"),
                                   "verify", "--names", group_names, "--selected", selected_path], cwd=crate)
        if verified.returncode:
            raise PlanError("cargo-mutants group selection differs from the planned exact names")
        dest = os.path.join(outdir, "group-%03d" % i)
        cmd = ["cargo", "+" + toolchain, "mutants"]
        if patch:
            cmd += ["--in-diff", patch]
        cmd += ["-F", regex, "--baseline=skip",
               "--output", dest, "--jobs", "1", "--timeout", str(timeout)] + cargo_args(group["skip"])
        print("Rust mutation group %d/%d: %d mutant(s), %s tests" %
              (i + 1, len(groups), len(group["mutants"]), group["mode"]), flush=True)
        env = dict(os.environ, CIC_FORMS_ROOT=os.environ.get("GITHUB_WORKSPACE", ""))
        # cargo-mutants returns nonzero for survivors; outcomes.json is the authoritative report.
        subprocess.run(cmd, cwd=crate, env=env, check=False)
        report = os.path.join(dest, "mutants.out", "outcomes.json")
        if not os.path.isfile(report):
            raise PlanError("cargo-mutants did not write outcomes.json for group %d" % i)
        reports.append(report)
    aggregate(reports, names, os.path.join(outdir, "outcomes.json"))


def main():
    """Build mutant groups, execute them, or validate and aggregate their outcomes."""
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("groups")
    p.add_argument("--scope", required=True)
    p.add_argument("--names", required=True, help="exact names.json selected by shard_plan.py")
    p.add_argument("--commit", required=True)
    p.add_argument("--out", required=True)
    ag = sub.add_parser("aggregate")
    ag.add_argument("--names", required=True)
    ag.add_argument("--reports", nargs="+", required=True)
    ag.add_argument("--out", required=True)
    rn = sub.add_parser("run")
    rn.add_argument("--scope")
    rn.add_argument("--names", required=True)
    rn.add_argument("--patch", required=True)
    rn.add_argument("--commit", required=True)
    rn.add_argument("--crate", required=True)
    rn.add_argument("--toolchain", required=True)
    rn.add_argument("--outdir", required=True)
    rn.add_argument("--timeout", type=int, default=120)
    a = ap.parse_args()
    if a.cmd == "groups":
        with open(a.scope, encoding="utf-8") as fh:
            scope = json.load(fh)
        with open(a.names, encoding="utf-8") as fh:
            names = json.load(fh)
        if not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names):
            raise PlanError("shard mutant names are malformed or empty")
        rows = make_groups(scope, names, a.commit)
        json.dump({"schema": "cic-proof-plan/rust-mutant-groups/v1", "commit": a.commit, "groups": rows},
                  open(a.out, "w", encoding="utf-8"), sort_keys=True, indent=1)
        print("Rust diff mutants: %d in %d test-scope group(s); %d use full-suite fallback" %
              (len(names), len(rows), sum(g["mode"] == "full" for g in rows)))
        return 0
    if a.cmd == "aggregate":
        with open(a.names, encoding="utf-8") as fh:
            names = json.load(fh)
        aggregate(a.reports, names, a.out)
        return 0
    if a.cmd == "run":
        run_groups(a.scope, a.names, a.patch, a.commit, a.crate, a.toolchain, a.outdir, a.timeout)
        return 0
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, json.JSONDecodeError, PlanError) as exc:
        print("Rust mutation test scoping unavailable: " + str(exc), file=sys.stderr)
        sys.exit(1)
