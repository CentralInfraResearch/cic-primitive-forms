"""Fail-closed Go test selection for an individual diff mutant.

The map is made from the same typeddeps graph used by proof-plan. It is only
emitted when the graph is complete and its constructs were qualified by the
trusted planner. Any uncertainty at execution time means the whole package.
"""
import argparse
import difflib
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

SCHEMA = "cic-proof-plan/mutation-scope/v1"
RUST_SCHEMA = "cic-proof-plan/rust-mutation-scope/v1"
DAG_SCHEMA = "cic-proof-plan/mutation-dag/v2"


def adapter_scope(document, language, expected_schema, expected_commit):
    """Resolve one language adapter only through the shared, pinned DAG document."""
    if document.get("schema") == DAG_SCHEMA:
        if document.get("commit") != expected_commit or not expected_commit:
            raise ValueError("mutation DAG is not bound to the exact tested commit")
        sealed = dict(document)
        recorded = sealed.pop("dag_sha256", None)
        actual = hashlib.sha256(json.dumps(sealed, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        if not recorded or recorded != actual:
            raise ValueError("mutation DAG digest is missing or invalid")
        adapter = document.get("languages", {}).get(language)
        if not isinstance(adapter, dict):
            raise ValueError("mutation DAG language adapter is missing")
        if not isinstance(adapter.get("tests"), list) or not isinstance(adapter.get("objects"), list):
            raise ValueError("mutation DAG language adapter is malformed")
        if language == "go":
            packages = {}
            test_packages = adapter.get("test_packages", {})
            for test in adapter["tests"]:
                packages.setdefault(test_packages.get(test, ""),
                                    {"tests": [], "objects": [], "opaque_tests": []})["tests"].append(test)
            for test in adapter.get("opaque_tests", []):
                packages.setdefault(test_packages.get(test, ""),
                                    {"tests": [], "objects": [], "opaque_tests": []})["opaque_tests"].append(test)
            for obj in adapter["objects"]:
                package = obj.get("package", "")
                packages.setdefault(package, {"tests": [], "objects": [], "opaque_tests": []})["objects"].append(obj)
            return {"schema": expected_schema, "commit": expected_commit, "packages": packages}
        return {"schema": expected_schema, "commit": expected_commit, "tests": adapter["tests"],
                "objects": adapter["objects"], "opaque_tests": adapter.get("opaque_tests", [])}
    # Older standalone scopes are accepted only by the explicit compatibility
    # callers used by existing unit tests; CI passes the unified DAG artifact.
    if document.get("schema") == expected_schema and document.get("commit") == expected_commit:
        return document
    raise ValueError("unknown or unpinned mutation DAG")


def build(graph, plan, commit):
    """Create a qualified exact-commit Go object-to-test reachability map."""
    if plan.get("tooling_trust") != "main" or plan.get("extractor_errors", {}).get("go"):
        raise ValueError("planner/extractor is not trusted and clean")
    qualified = set(plan.get("qualified", {}).get("go", []))
    if not qualified:
        raise ValueError("Go extractor has no measured qualification")
    if graph.get("schema") != "cic-lab/typeddeps/v2" or not graph.get("nodes"):
        raise ValueError("missing or unknown typeddeps graph")

    nodes = {}
    for node in graph["nodes"]:
        ident = node.get("id")
        if not ident or ident in nodes:
            raise ValueError("missing or duplicate graph node id")
        if node.get("analysis", {}).get("status") != "COMPLETE":
            raise ValueError("incomplete analysis: " + ident)
        constructs = set(node.get("constructs", []))
        if not constructs <= qualified:
            raise ValueError("unqualified construct in " + ident)
        nodes[ident] = node

    def is_test_entry(node):
        # typeddeps marks TestX/FuzzX as entries. Go also runs ExampleX
        # examples whose output is declared, and `-run` can select them; include
        # every ExampleX conservatively because the graph does not parse Output.
        name = node.get("id", "").rsplit(".", 1)[-1]
        return bool(node.get("entry") or (node.get("test") and name.startswith("Example")))

    tests = [n for n in nodes.values() if is_test_entry(n)]
    if not tests:
        raise ValueError("graph has no Go test entries")
    reach = {ident: set() for ident in nodes}
    for test in tests:
        todo, seen = [test["id"]], set()
        while todo:
            ident = todo.pop()
            if ident in seen:
                continue
            if ident not in nodes:  # an external dependency has no source object in this repository
                continue
            seen.add(ident)
            reach[ident].add(test["id"])
            todo.extend(nodes[ident].get("deps", []))

    packages = {}
    for node in nodes.values():
        if not node.get("file"):
            continue
        directory = os.path.dirname(node["file"]).replace(os.sep, "/")
        row = packages.setdefault(directory, {"tests": [], "objects": [], "opaque_tests": []})
        if is_test_entry(node):
            name = node["id"].rsplit(".", 1)[-1]
            row["tests"].append(name)
            closure = reach[node["id"]]
            if any(nodes[i].get("opaque") or nodes[i].get("analysis", {}).get("status") != "COMPLETE" for i in closure):
                row["opaque_tests"].append(name)
        elif not node.get("test") and node.get("line") is not None:
            row["objects"].append({"file": node["file"].replace(os.sep, "/"), "line": node["line"],
                                   "end_line": node.get("end_line", node["line"]),
                                   "tests": sorted(nodes[t]["id"].rsplit(".", 1)[-1] for t in reach[node["id"]]),
                                   "opaque": bool(node.get("opaque")),
                                   "analysis": node.get("analysis", {}).get("status")})

    for row in packages.values():
        row["tests"] = sorted(set(row["tests"]))
        row["opaque_tests"] = sorted(set(row["opaque_tests"]))
        row["objects"].sort(key=lambda o: (o["file"], o["line"], o["end_line"]))
        if not row["tests"]:
            raise ValueError("a package has no recognized test entries")
    return {"schema": SCHEMA, "commit": commit, "packages": packages}


def changed_old_ranges(original, changed):
    """Return old-file line ranges touched by a unified replacement, fail on no diff."""
    a, b = original.splitlines(), changed.splitlines()
    ranges = []
    for tag, i1, i2, _j1, _j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag != "equal":
            # Insertions have no old line; bind to the closest existing line.
            lo = max(1, i1 + 1)
            hi = max(lo, i2)
            ranges.append((lo, hi))
    return ranges


def rust_runner_key(node_id):
    """The libtest identity emitted by the planner for one SCIP entry node."""
    rest = node_id
    target = "cic_primitive_forms"
    if rest.startswith("tests/"):
        target, rest = rest[len("tests/"):].split("::", 1)
    rest = rest.replace("<macro>/", "")
    if not rest.endswith("()."):
        raise ValueError("Rust test node has an unrecognized SCIP id: " + node_id)
    return "%s::%s" % (target, rest[:-3].replace("/", "::"))


def build_rust(graph, current, plan, commit):
    """Make an exact-commit Rust object->test map, only for a complete qualified graph and matching test inventory."""
    if plan.get("tooling_trust") != "main" or plan.get("extractor_errors", {}).get("rust"):
        raise ValueError("planner/extractor is not trusted and clean")
    qualified = set(plan.get("qualified", {}).get("rust", []))
    if not qualified:
        raise ValueError("Rust extractor has no measured qualification")
    if graph.get("schema") != "cic-lab/typeddeps/v2" or not graph.get("nodes"):
        raise ValueError("missing or unknown typeddeps graph")
    if current.get("schema") != "cic-proof-plan/evidence/v1" or current.get("commit") != commit:
        raise ValueError("Rust test inventory is not bound to the exact commit")

    nodes = {}
    for node in graph["nodes"]:
        ident = node.get("id")
        if not ident or ident in nodes:
            raise ValueError("missing or duplicate graph node id")
        if node.get("analysis", {}).get("status") not in ("COMPLETE", "INCOMPLETE"):
            raise ValueError("unknown analysis status: " + ident)
        if not set(node.get("constructs", [])) <= qualified:
            raise ValueError("unqualified construct in " + ident)
        nodes[ident] = node

    entries = [n for n in nodes.values() if n.get("entry") and n.get("test")]
    by_id = {n["id"]: rust_runner_key(n["id"]) for n in entries}
    if len(set(by_id.values())) != len(by_id):
        raise ValueError("Rust graph has colliding test-runner identities")
    observed = {k[5:] for k in current.get("tests", {}) if k.startswith("rust:")}
    if not observed or set(by_id.values()) != observed:
        raise ValueError("SCIP test entries do not exactly match the planner's Rust test inventory")

    reach = {ident: set() for ident in nodes}
    for entry in entries:
        todo, seen = [entry["id"]], set()
        while todo:
            ident = todo.pop()
            if ident in seen:
                continue
            if ident not in nodes:
                continue
            seen.add(ident)
            reach[ident].add(entry["id"])
            todo.extend(nodes[ident].get("deps", []))
    opaque = set()
    for entry in entries:
        closure = reach[entry["id"]]
        if any(nodes[i].get("opaque") or nodes[i].get("analysis", {}).get("status") != "COMPLETE" for i in closure):
            opaque.add(by_id[entry["id"]])
    objects = []
    for node in nodes.values():
        if node.get("test") or not node.get("file") or node.get("line") is None:
            continue
        objects.append({"file": node["file"].replace(os.sep, "/"), "line": node["line"],
                        "end_line": node.get("end_line", node["line"]),
                        "tests": sorted(by_id[t] for t in reach[node["id"]]),
                        "opaque": bool(node.get("opaque")),
                        "analysis": node.get("analysis", {}).get("status")})
    objects.sort(key=lambda o: (o["file"], o["line"], o["end_line"]))
    if not objects or not entries:
        raise ValueError("Rust graph has no testable objects or entries")
    return {"schema": RUST_SCHEMA, "commit": commit, "tests": sorted(observed),
            "opaque_tests": sorted(opaque), "objects": objects}


def rust_select(scope, mutant_name, expected_commit):
    """Return selected libtest names for a cargo-mutants item; None means run the whole test suite."""
    try:
        from shard_plan import parse_name, PlanError
        scope = adapter_scope(scope, "rust", RUST_SCHEMA, expected_commit)
        file, line, _col, _what = parse_name(mutant_name)
        hits = [o for o in scope["objects"] if o["file"] == file and o["line"] <= line <= o["end_line"]]
        if not hits:
            raise ValueError("mutant does not map to a known Rust object")
        smallest = min(o["end_line"] - o["line"] for o in hits)
        targets = [o for o in hits if o["end_line"] - o["line"] == smallest]
        if any(o["opaque"] or o["analysis"] != "COMPLETE" for o in targets):
            raise ValueError("mutated Rust object has opaque or incomplete dependencies")
        selected = set(scope["opaque_tests"])
        for obj in targets:
            selected.update(obj["tests"])
        all_tests = set(scope["tests"])
        if not selected or not selected <= all_tests or selected == all_tests:
            raise ValueError("selection is empty, invalid, or the full test suite")
        # libtest --skip uses substring matching. If any excluded identity can match a selected
        # test, narrowing could silently remove required coverage; use the full suite instead.
        excluded = all_tests - selected
        selected_names = [x.split("::", 1)[1] for x in selected]
        excluded_names = [x.split("::", 1)[1] for x in excluded]
        if len(set(selected_names)) != len(selected_names) or len(set(excluded_names)) != len(excluded_names):
            raise ValueError("test names collide across Cargo targets")
        skips = sorted(excluded_names)
        if any(skip in chosen for skip in skips for chosen in selected_names):
            raise ValueError("libtest substring skip would exclude a selected test")
        if sum(len(x) + 10 for x in skips) > 16000:
            raise ValueError("libtest exclusions exceed the conservative argument-size bound")
        return {"mode": "selected", "tests": sorted(selected), "skip": skips,
                "reason": "qualified Rust object reachability"}
    except (KeyError, TypeError, ValueError, PlanError) as exc:
        return {"mode": "full", "tests": [], "skip": [], "reason": str(exc)}


def select(scope, package_dir, rel_file, original, changed, expected_commit=None):
    """Return (mode, regex, reason), using full-package execution on uncertainty."""
    try:
        scope = adapter_scope(scope, "go", SCHEMA, expected_commit)
        package = scope["packages"][package_dir]
        ranges = changed_old_ranges(original, changed)
        if not ranges:
            raise ValueError("cannot locate changed lines")
        candidates = [o for o in package["objects"] if o["file"] == rel_file and any(
            o["line"] <= hi and lo <= o["end_line"] for lo, hi in ranges)]
        if not candidates:
            raise ValueError("changed lines do not map to a known object")
        # If a changed range intersects nested declarations, the smallest enclosing
        # declaration is the mutation target. Include every hunk's smallest match.
        selected = set(package["opaque_tests"])
        for lo, hi in ranges:
            hit = [o for o in candidates if o["line"] <= hi and lo <= o["end_line"]]
            if not hit:
                raise ValueError("one changed range has no object mapping")
            if any(o["opaque"] or o["analysis"] != "COMPLETE" for o in hit):
                raise ValueError("mutated object has opaque or incomplete dependencies")
            size = min(o["end_line"] - o["line"] for o in hit)
            selected.update(t for o in hit if o["end_line"] - o["line"] == size for t in o["tests"])
        all_tests = set(package["tests"])
        if not selected or not selected <= all_tests:
            raise ValueError("empty or invalid selected test set")
        if selected == all_tests:
            return "full", "", "selected set is the complete package suite"
        regex = "^(" + "|".join(re.escape(t) for t in sorted(selected)) + ")$"
        return "selected", regex, "object reachability"
    except (KeyError, TypeError, ValueError) as exc:
        return "full", "", str(exc)


def main():
    """Build or apply a fail-closed Go mutation test scope map."""
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--graph", required=True)
    b.add_argument("--plan", required=True)
    b.add_argument("--commit", required=True)
    b.add_argument("--out", required=True)
    s = sub.add_parser("select")
    s.add_argument("--map", required=True)
    s.add_argument("--package-dir", required=True)
    s.add_argument("--file", required=True)
    s.add_argument("--original", required=True)
    s.add_argument("--changed", required=True)
    s.add_argument("--commit", required=True)
    rb = sub.add_parser("build-rust")
    rb.add_argument("--graph", required=True)
    rb.add_argument("--current", required=True)
    rb.add_argument("--plan", required=True)
    rb.add_argument("--commit", required=True)
    rb.add_argument("--out", required=True)
    rs = sub.add_parser("select-rust")
    rs.add_argument("--map", required=True)
    rs.add_argument("--mutant", required=True)
    rs.add_argument("--commit", required=True)
    a = ap.parse_args()
    try:
        if a.cmd == "build":
            result = build(json.load(open(a.graph)), json.load(open(a.plan)), a.commit)
            with open(a.out, "w") as f:
                json.dump(result, f, sort_keys=True, indent=1)
        elif a.cmd == "select":
            result = select(json.load(open(a.map)), a.package_dir, a.file,
                            open(a.original, errors="replace").read(), open(a.changed, errors="replace").read(), a.commit)
            print(json.dumps({"mode": result[0], "regex": result[1], "reason": result[2]}))
        elif a.cmd == "build-rust":
            result = build_rust(json.load(open(a.graph)), json.load(open(a.current)), json.load(open(a.plan)), a.commit)
            with open(a.out, "w") as f:
                json.dump(result, f, sort_keys=True, indent=1)
        else:
            print(json.dumps(rust_select(json.load(open(a.map)), a.mutant, a.commit)))
        return 0
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print("mutation scope unavailable; use full package: " + str(exc), file=sys.stderr)
        if a.cmd == "select":
            print(json.dumps({"mode": "full", "regex": "", "reason": str(exc)}))
            return 0
        return 1


if __name__ == "__main__":
    sys.exit(main())
