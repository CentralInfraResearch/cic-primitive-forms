"""Exact-commit raw dependency graph cache helpers for proof-planner CI.

Artifacts are reusable only when their commit and extractor/toolchain identity match.
The seven-day GitHub artifact is a convenience cache, never an authority source.
"""
import argparse
import gzip
import hashlib
import json
import os
import re
import sys

SCHEMA = "cic-proof-plan/graph-cache/v1"
SHA = re.compile(r"^[0-9a-f]{40}$")
BUILDER_FILES = ("plan.py", "graph_cache.py", "rust_graph.py")


def read_json(path):
    """Read a UTF-8 JSON file from the graph-cache bundle."""
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def canonical_graph(graph):
    """Normalize only set-valued graph arrays; preserve entries and all semantic fields."""
    if graph.get("schema") != "cic-lab/typeddeps/v2" or not isinstance(graph.get("nodes"), list):
        raise ValueError("unsupported dependency graph")
    out = json.loads(json.dumps(graph))
    for field in ("scope", "external"):
        if isinstance(out.get(field), list):
            out[field] = sorted(out[field])
    for node in out["nodes"]:
        if isinstance(node.get("deps"), list):
            node["deps"] = sorted(node["deps"])
        if isinstance(node.get("constructs"), list):
            node["constructs"] = sorted(node["constructs"])
    ids = [node.get("id") for node in out["nodes"]]
    if any(not isinstance(ident, str) or not ident for ident in ids) or len(ids) != len(set(ids)):
        raise ValueError("dependency graph has missing or duplicate node IDs")
    out["nodes"] = sorted(out["nodes"], key=lambda n: n.get("id", ""))
    return out


def resolve(kind, event, base_ref="", base_sha="", nightly_sha="", branch_sha=""):
    """Resolve the requested comparison commit without silently changing modes."""
    if kind == "auto":
        kind = "pr-target" if event == "pull_request" else "full"
    if kind == "pr-target":
        if not SHA.fullmatch(base_sha):
            raise ValueError("PR target baseline requires an exact 40-character base SHA")
        return {"schema": SCHEMA, "mode": kind, "commit": base_sha, "branch": base_ref or None,
                "status": "requested", "reason": "exact pull-request target HEAD"}
    if kind == "nightly-previous":
        if not nightly_sha:
            return {"schema": SCHEMA, "mode": kind, "commit": None, "branch": "main",
                    "status": "no-previous-run", "reason": "no prior nightly FULL commit was supplied"}
        if not SHA.fullmatch(nightly_sha):
            raise ValueError("nightly baseline is not an exact 40-character SHA")
        return {"schema": SCHEMA, "mode": kind, "commit": nightly_sha, "branch": "main",
                "status": "requested", "reason": "commit measured by the previous nightly FULL"}
    if kind == "full":
        return {"schema": SCHEMA, "mode": kind, "commit": None, "branch": None,
                "status": "no-baseline", "reason": "full run starts a fresh graph baseline"}
    if kind == "branch-previous":
        # Deliberately disabled: branch-local graph history is not trusted/activated yet.
        return {"schema": SCHEMA, "mode": kind, "commit": None, "branch": None,
                "status": "disabled", "reason": "branch-local previous-commit reuse is not enabled"}
    raise ValueError("unknown graph baseline mode: " + kind)


def digest(path):
    """Return the SHA-256 digest and byte size for one cache member."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def builder_identity(directory):
    """Bind cached graphs to the exact source files that orchestrate and normalize extraction."""
    return {name: digest(os.path.join(directory, name)) for name in BUILDER_FILES}


def stamp(directory, plan_path, tree_commit):
    """Create an exact-input manifest binding raw graphs to commit and tool identities."""
    plan = read_json(plan_path)
    plan_commit = plan.get("commit")
    if not isinstance(plan_commit, str) or not SHA.fullmatch(plan_commit) or not SHA.fullmatch(tree_commit):
        raise ValueError("plan/tree is not bound to exact 40-character commit identifiers")
    extractors = plan.get("extractors")
    toolchain = plan.get("toolchain")
    builder = plan.get("graph_builder")
    if not isinstance(extractors, dict) or set(extractors) != {"go", "rust"} or not all(extractors.values()):
        raise ValueError("plan lacks exact Go/Rust extractor identities")
    if not isinstance(toolchain, dict) or not toolchain:
        raise ValueError("plan lacks toolchain identity")
    if not isinstance(builder, dict) or set(builder) != set(BUILDER_FILES):
        raise ValueError("plan lacks graph-builder source identity")
    graphs = {}
    for lang in ("go", "rust"):
        path = os.path.join(directory, lang + "-graph.json")
        graph = read_json(path)
        if graph.get("schema") != "cic-lab/typeddeps/v2" or not graph.get("nodes"):
            raise ValueError("missing, empty, or unknown %s graph" % lang)
        with open(path, "rb") as fh:
            raw = fh.read()
        graphs[lang] = {"file": lang + "-graph.json", "sha256": digest(path), "nodes": len(graph["nodes"]),
                        "size_bytes": len(raw), "gzip_bytes_estimate": len(gzip.compress(raw, mtime=0))}
    return {"schema": SCHEMA, "commit": tree_commit, "plan_commit": plan_commit,
            "extractors": extractors, "toolchain": toolchain, "graph_builder": builder,
            "graphs": graphs}


def verify(directory, expected_commit, expected_plan=None):
    """Verify cache members and reject mismatched commit, manifest, or planner identity."""
    meta_path = os.path.join(directory, "graph-cache.json")
    meta = read_json(meta_path)
    if meta.get("schema") != SCHEMA or meta.get("commit") != expected_commit or not SHA.fullmatch(expected_commit):
        raise ValueError("graph cache is not bound to the requested exact commit")
    for lang in ("go", "rust"):
        row = meta.get("graphs", {}).get(lang, {})
        if row.get("file") != lang + "-graph.json":
            raise ValueError("unexpected graph filename")
        path = os.path.join(directory, row["file"])
        if digest(path) != row.get("sha256"):
            raise ValueError("%s graph digest mismatch" % lang)
        graph = read_json(path)
        if graph.get("schema") != "cic-lab/typeddeps/v2" or len(graph.get("nodes", [])) != row.get("nodes"):
            raise ValueError("%s graph schema or node count mismatch" % lang)
    if not meta.get("extractors") or not meta.get("toolchain") or not meta.get("graph_builder"):
        raise ValueError("graph cache lacks extractor/toolchain/builder provenance")
    if expected_plan:
        plan = read_json(expected_plan)
        if (meta.get("extractors") != plan.get("extractors") or meta.get("toolchain") != plan.get("toolchain")
                or meta.get("graph_builder") != plan.get("graph_builder")):
            raise ValueError("graph cache extractor, toolchain, or builder identity differs from current run")
    return meta


def compare_graphs(before_path, after_path):
    """Summarize node-level source/dependency changes; no test selection is inferred here."""
    before = read_json(before_path)
    after = read_json(after_path)
    if before.get("schema") != "cic-lab/typeddeps/v2" or after.get("schema") != before.get("schema"):
        raise ValueError("graph schemas differ or are unsupported")
    def rows(graph):
        out = {}
        for n in graph.get("nodes", []):
            ident = n.get("id")
            if not ident or ident in out:
                raise ValueError("graph has missing or duplicate node id")
            # Compare the complete canonical node, not only source/dependency hashes:
            # ownership/construct edges and future schema fields are part of the graph too.
            out[ident] = json.dumps(n, sort_keys=True, separators=(",", ":"))
        return out
    old, new = rows(before), rows(after)
    common = set(old) & set(new)
    changed = sorted(k for k in common if old[k] != new[k])
    return {"schema": "cic-proof-plan/graph-delta/v1", "before_nodes": len(old), "after_nodes": len(new),
            "added": sorted(set(new) - set(old)), "removed": sorted(set(old) - set(new)), "changed": changed,
            "note": "descriptive graph delta only; it does not authorize skipping tests"}


def main():
    """Resolve, stamp, verify, compare, or annotate a raw dependency graph cache."""
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("resolve")
    r.add_argument("--kind", choices=("auto", "pr-target", "nightly-previous", "full", "branch-previous"), required=True)
    r.add_argument("--event", required=True)
    r.add_argument("--base-ref", default="")
    r.add_argument("--base-sha", default="")
    r.add_argument("--nightly-sha", default="")
    s = sub.add_parser("stamp")
    s.add_argument("--directory", required=True)
    s.add_argument("--plan", required=True)
    s.add_argument("--tree-commit", required=True)
    s.add_argument("--out", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--directory", required=True)
    v.add_argument("--expected-commit", required=True)
    v.add_argument("--expected-plan")
    c = sub.add_parser("compare")
    c.add_argument("--before", required=True)
    c.add_argument("--after", required=True)
    c.add_argument("--out", required=True)
    m = sub.add_parser("mark")
    m.add_argument("--selection", required=True)
    m.add_argument("--status", choices=("cache-hit", "cache-miss", "identity-mismatch", "no-baseline", "disabled", "no-previous-run"), required=True)
    m.add_argument("--source")
    a = ap.parse_args()
    try:
        if a.cmd == "resolve":
            out = resolve(a.kind, a.event, a.base_ref, a.base_sha, a.nightly_sha)
            print(json.dumps(out, sort_keys=True))
        elif a.cmd == "stamp":
            out = stamp(a.directory, a.plan, a.tree_commit)
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(out, fh, sort_keys=True, indent=2)
                fh.write("\n")
        elif a.cmd == "verify":
            out = verify(a.directory, a.expected_commit, a.expected_plan)
            print(json.dumps({"status": "PASS", "commit": out["commit"]}, sort_keys=True))
        elif a.cmd == "compare":
            with open(a.out, "w", encoding="utf-8") as fh:
                json.dump(compare_graphs(a.before, a.after), fh, sort_keys=True, indent=2)
                fh.write("\n")
        else:
            selection = read_json(a.selection)
            selection["cache_status"] = a.status
            if a.source and os.path.isfile(a.source):
                selection["source_run"] = read_json(a.source)
            with open(a.selection, "w", encoding="utf-8") as fh:
                json.dump(selection, fh, sort_keys=True, indent=2)
                fh.write("\n")
        return 0
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print("graph cache unavailable: " + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
