"""Language preprocessors emit one normalized source-object set before planning."""
import argparse
import hashlib
import json
import os
import subprocess
import sys

import graph_cache as gc
import rust_graph as rg

SCHEMA = "cic-proof-plan/source-object-inventory/v2"


def canonical_bytes(doc):
    """Encode a normalized inventory deterministically for its content digest."""
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def normalize(go_graph, rust_graph, commit):
    """Merge language-specific preprocessors into one exact-commit source-object set."""
    rows = []
    for language, graph in (("go", go_graph), ("rust", rust_graph)):
        if graph.get("schema") != "cic-lab/typeddeps/v2" or not isinstance(graph.get("nodes"), list):
            raise ValueError(language + " preprocessor returned an unknown graph")
        seen = set()
        for node in graph["nodes"]:
            ident = node.get("id")
            if not isinstance(ident, str) or not ident or ident in seen:
                raise ValueError(language + " preprocessor returned a missing or duplicate object id")
            seen.add(ident)
            entry = bool(node.get("entry"))
            is_test = bool(node.get("test"))
            if language == "go":
                leaf = ident.rsplit("/", 1)[-1].rsplit(".", 1)[-1]
                entry = entry or (is_test and leaf.startswith("Example"))
                runner = "go:" + leaf if is_test and entry else None
            else:
                runner = "rust:" + rg_runner_key(ident) if is_test and entry else None
            rows.append({"id": language + ":" + ident, "language": language,
                         "source_id": ident, "file": (node.get("file") or "").replace(os.sep, "/"),
                         "package": os.path.dirname((node.get("file") or "").replace(os.sep, "/")) if language == "go" else "",
                         "line": node.get("line"), "end_line": node.get("end_line", node.get("line")),
                         "test": is_test, "entry": entry, "runner": runner,
                         "deps": [language + ":" + str(dep) for dep in node.get("deps", [])],
                         "constructs": list(node.get("constructs", [])),
                         "analysis": node.get("analysis", {}).get("status", "UNKNOWN"),
                         "opaque": bool(node.get("opaque"))})
    rows.sort(key=lambda x: x["id"])
    body = {"schema": SCHEMA, "commit": commit,
            "preprocessors": {"go": "typeddeps", "rust": "scipdeps+rust-analyzer"}, "nodes": rows}
    body["inventory_sha256"] = hashlib.sha256(canonical_bytes(body)).hexdigest()
    return body


def rg_runner_key(ident):
    """Translate SCIP test identities to executable Rust libtest names."""
    # Keep the language-specific SCIP -> libtest translation at the preprocessor boundary.
    rest, target = ident, "cic_primitive_forms"
    if rest.startswith("tests/"):
        target, rest = rest[len("tests/"):].split("::", 1)
    rest = rest.replace("<macro>/", "")
    if not rest.endswith("()."):
        raise ValueError("unrecognized Rust test object id: " + ident)
    return target + "::" + rest[:-3].replace("/", "::")


def write_json(path, doc):
    """Write stable JSON consumed by the trusted Planner and later adapters."""
    with open(path, "w", encoding="utf-8") as stream:
        json.dump(doc, stream, sort_keys=True)
        stream.write("\n")


def preprocess(repo, typeddeps, scipdeps, toolchain, commit, outdir):
    """Run Go/Rust front ends and persist their graphs plus the common inventory."""
    os.makedirs(outdir, exist_ok=True)
    go = subprocess.run([os.path.abspath(typeddeps), os.path.join(repo, "go")], capture_output=True, text=True)
    if go.returncode:
        raise ValueError("typeddeps failed: " + go.stderr[-500:])
    go_graph = gc.canonical_graph(json.loads(go.stdout))
    write_json(os.path.join(outdir, "go-graph.json"), go_graph)
    rust_graph = gc.canonical_graph(rg.graph(os.path.join(repo, "rust"), scipdeps, toolchain))
    write_json(os.path.join(outdir, "rust-graph.json"), rust_graph)
    inventory = normalize(go_graph, rust_graph, commit)
    write_json(os.path.join(outdir, "source-object-inventory.json"), inventory)
    return inventory


def main():
    """Parse workflow inputs and emit the language-neutral current source inventory."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=".")
    ap.add_argument("--typeddeps", required=True)
    ap.add_argument("--scipdeps", required=True)
    ap.add_argument("--toolchain", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--outdir", required=True)
    a = ap.parse_args()
    inventory = preprocess(os.path.abspath(a.repo), a.typeddeps, a.scipdeps, a.toolchain, a.commit, a.outdir)
    print("Language preprocessors: %d source objects; %d test objects; exact commit %s" %
          (sum(bool(x["file"] and x["line"] is not None and not x["test"]) for x in inventory["nodes"]),
           sum(x["runner"] is not None for x in inventory["nodes"]), a.commit))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError, subprocess.SubprocessError) as exc:
        print("source-object preprocessing failed: " + str(exc), file=sys.stderr)
        sys.exit(1)
