#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""How many shards a mutation run is cut into: a shard has at most `max_mutants_per_shard` mutants and takes at most `budget_seconds`,
whichever bound is reached first (docs/DELTA-DIFF-GATE.md, 9.2).

    shard_count.py --lang rust|go --mutants N [--budget tools/shard_budget.json] [--github-output FILE]

    shards = max(ceil(N / max_mutants), ceil(N * seconds_per_mutant / (budget - fixed)))   at least 1, at most max_shards

It prints the count and the matrix list ([0, 1, ...]); with --github-output it writes `<lang>_n` and `<lang>_shards`. It decides only how the
work is cut. The gate still requires every mutant in exactly one shard's report, whatever the count is.
"""
import argparse
import json
import math
import sys


def shard_count(budget, lang, mutants):
    """Return the shard count for `mutants` mutants of `lang` under the budget manifest.

    The larger of the size bound and the time bound, clamped to [1, max_shards]. Raises
    ValueError for a negative mutant count or a fixed cost that leaves no usable budget.
    """
    if mutants < 0:
        raise ValueError("a negative number of mutants")
    usable = budget["budget_seconds"] - budget["fixed_seconds"]
    if usable <= 0:
        raise ValueError("the fixed cost is not smaller than the budget")
    by_size = math.ceil(mutants / budget["max_mutants_per_shard"])
    by_time = math.ceil(mutants * budget[lang]["seconds_per_mutant"] / usable)
    return max(1, min(max(by_size, by_time), budget["max_shards"]))


def combined_counts(budget, rust_mutants, go_mutants, reserved_shards=0):
    """Allocate one shared shard ceiling across Rust and Go using the measured per-mutant costs.

    The tool-native shard selectors still own mutant identity and completeness. This function only
    decides how many independently scheduled workers each language gets. When both languages need
    more shards than the shared ceiling permits, repeatedly give the next slot to the language with
    the larger predicted shard duration (fixed setup plus estimated mutant work). Ties are stable.
    """
    if rust_mutants < 0 or go_mutants < 0:
        raise ValueError("a negative number of mutants")
    cap = budget.get("max_total_shards")
    if not isinstance(cap, int) or isinstance(cap, bool) or cap < 1:
        raise ValueError("max_total_shards must be a positive integer")
    if not isinstance(reserved_shards, int) or isinstance(reserved_shards, bool) or reserved_shards < 0 or reserved_shards >= cap:
        raise ValueError("reserved_shards must be an integer in [0, max_total_shards)")
    counts = {"rust": rust_mutants, "go": go_mutants}
    desired = {lang: (shard_count(budget, lang, count) if count else 0)
               for lang, count in counts.items()}
    available = cap - reserved_shards
    if sum(desired.values()) <= available:
        return desired, desired

    allocated = {lang: int(count > 0) for lang, count in counts.items()}
    slots = min(available, sum(desired.values()))
    while sum(allocated.values()) < slots:
        candidates = [lang for lang in ("rust", "go") if allocated[lang] < desired[lang]]
        if not candidates:
            break
        def predicted(lang):
            return (budget["fixed_seconds"] + counts[lang] * budget[lang]["seconds_per_mutant"]) / allocated[lang]
        chosen = max(candidates, key=lambda lang: (predicted(lang), lang == "rust"))
        allocated[chosen] += 1
    return desired, allocated


def main():
    """Parse the command line, print the count and write `<lang>_n` and `<lang>_shards` to --github-output."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lang", choices=("rust", "go"))
    ap.add_argument("--mutants", type=int)
    ap.add_argument("--combined", action="store_true", help="allocate both language counts under one shared ceiling")
    ap.add_argument("--rust-mutants", type=int)
    ap.add_argument("--go-mutants", type=int)
    ap.add_argument("--reserved-shards", type=int, default=0,
                    help="shards concurrently allocated by other mutation jobs in this workflow run")
    ap.add_argument("--budget", default="tools/shard_budget.json")
    ap.add_argument("--github-output")
    a = ap.parse_args()
    with open(a.budget, encoding="utf-8") as fh:
        budget = json.load(fh)
    if a.combined:
        if a.rust_mutants is None or a.go_mutants is None:
            ap.error("--combined requires --rust-mutants and --go-mutants")
        desired, allocated = combined_counts(budget, a.rust_mutants, a.go_mutants, a.reserved_shards)
        print("shared shard budget: %d; Rust %d mutants -> %d/%d shards; Go %d mutants -> %d/%d shards" %
              (budget["max_total_shards"] - a.reserved_shards, a.rust_mutants, allocated["rust"], desired["rust"],
               a.go_mutants, allocated["go"], desired["go"]))
        if allocated != desired:
            print("::warning::shared shard ceiling binds; predicted shard duration exceeds the per-language target")
        if a.github_output:
            with open(a.github_output, "a", encoding="utf-8") as fh:
                for lang in ("rust", "go"):
                    n = allocated[lang]
                    fh.write("%s_n=%d\n%s_shards=%s\n" % (lang, n, lang, json.dumps(list(range(n)))))
                fh.write("total_shards=%d\nreserved_shards=%d\n" % (sum(allocated.values()), a.reserved_shards))
        return 0
    if a.lang is None or a.mutants is None:
        ap.error("single-language mode requires --lang and --mutants")
    n = shard_count(budget, a.lang, a.mutants)
    shards = list(range(n))
    print("%s: %d mutants -> %d shards of about %d" % (a.lang, a.mutants, n, math.ceil(a.mutants / n) if n else 0))
    if a.github_output:
        with open(a.github_output, "a", encoding="utf-8") as fh:
            fh.write("%s_n=%d\n%s_shards=%s\n" % (a.lang, n, a.lang, json.dumps(shards)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
