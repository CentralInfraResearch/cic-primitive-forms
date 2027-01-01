"""Build the language-neutral object -> test DAG from preprocessed objects."""
import argparse
import hashlib
import json
import sys

import object_inventory as oi

SCHEMA = "cic-proof-plan/mutation-dag/v2"


def canonical(doc):
    """Return the canonical encoding used to seal the planner DAG."""
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def load(path):
    """Read one JSON artifact once and return its parsed document and raw digest."""
    with open(path, "rb") as stream:
        raw = stream.read()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def build(inventory_path, plan_path, commit):
    """Build all-language test and source-object nodes from trusted plan inputs."""
    inventory, inventory_file_sha = load(inventory_path)
    plan, _plan_sha = load(plan_path)
    if inventory.get("schema") != oi.SCHEMA or inventory.get("commit") != commit or not commit:
        raise ValueError("preprocessed object inventory is missing, untrusted, or stale")
    sealed = dict(inventory)
    inventory_sha = sealed.pop("inventory_sha256", None)
    if not inventory_sha or hashlib.sha256(canonical(sealed)).hexdigest() != inventory_sha:
        raise ValueError("preprocessed object inventory digest is missing or invalid")
    if plan.get("tooling_trust") != "main" or plan.get("tree_commit") != commit:
        raise ValueError("planner or exact tested commit is not trusted")
    if plan.get("extractor_errors"):
        raise ValueError("one or more language extractors reported errors")
    qualified = plan.get("qualified", {})
    nodes = inventory.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("preprocessed object inventory is empty")
    by_id = {node.get("id"): node for node in nodes}
    if len(by_id) != len(nodes) or None in by_id:
        raise ValueError("preprocessed object ids are missing or duplicated")
    tests = [n for n in nodes if n.get("runner")]
    if not tests:
        raise ValueError("preprocessed inventory has no test objects")
    test_ids = {t["id"]: t["runner"] for t in tests}
    if len(set(test_ids.values())) != len(test_ids):
        raise ValueError("preprocessed test runner identities collide")
    reach = {ident: set() for ident in by_id}
    opaque_tests = set()
    for test in tests:
        todo, seen = [test["id"]], set()
        while todo:
            ident = todo.pop()
            if ident in seen:
                continue
            seen.add(ident)
            node = by_id.get(ident)
            if node is None:
                opaque_tests.add(test["runner"])
                continue
            reach[ident].add(test["runner"])
            if node.get("opaque") or node.get("analysis") != "COMPLETE":
                opaque_tests.add(test["runner"])
            lang = node.get("language")
            allowed = set(qualified.get(lang, []))
            if not allowed or not set(node.get("constructs", [])) <= allowed:
                opaque_tests.add(test["runner"])
            todo.extend(node.get("deps", []))
    objects_by_lang = {"go": [], "rust": []}
    tests_by_lang = {lang: sorted(t["runner"][len(lang) + 1:] for t in tests if t["language"] == lang)
                     for lang in ("go", "rust")}
    test_packages = {t["runner"][3:]: t.get("package", "") for t in tests if t["language"] == "go"}
    for node in nodes:
        lang = node.get("language")
        if lang not in objects_by_lang or node.get("test") or not node.get("file") or node.get("line") is None:
            continue
        row = {"file": node["file"], "line": node["line"], "end_line": node.get("end_line", node["line"]),
               "tests": sorted(name.split(":", 1)[1] for name in reach[node["id"]]), "opaque": bool(node.get("opaque")),
               "analysis": node.get("analysis"), "source_id": node.get("source_id")}
        if lang == "go":
            row["package"] = node.get("package", "")
        objects_by_lang[lang].append(row)
    for rows in objects_by_lang.values():
        rows.sort(key=lambda x: (x["file"], x["line"], x["end_line"]))
    edge_rows = []
    dag_nodes = []
    for node in nodes:
        if node.get("runner"):
            dag_nodes.append({"id": "test:" + node["runner"], "kind": "test", "language": node["language"]})
        elif node.get("file") and node.get("line") is not None:
            dag_nodes.append({"id": "object:" + node["id"], "kind": "source-object", "language": node["language"]})
            edge_rows.extend({"from": "object:" + node["id"], "to": "test:" + name} for name in sorted(reach[node["id"]]))
    dag_nodes.sort(key=lambda x: x["id"])
    edge_rows.sort(key=lambda x: (x["from"], x["to"]))
    body = {"schema": SCHEMA, "commit": commit, "inventory_sha256": inventory_sha,
            "inventory_file_sha256": inventory_file_sha,
            "languages": {lang: {"tests": tests_by_lang[lang], "test_packages": test_packages if lang == "go" else {},
                                  "objects": objects_by_lang[lang],
                                  "opaque_tests": sorted(t.split(":", 1)[1] for t in opaque_tests if t.startswith(lang + ":"))}
                          for lang in ("go", "rust")},
            "python": {"status": "UNAVAILABLE", "fallback": "full-suite"},
            "nodes": dag_nodes, "edges": edge_rows}
    body["dag_sha256"] = hashlib.sha256(canonical(body)).hexdigest()
    return body


def main():
    """Build the exact-commit DAG artifact consumed by Go and Rust adapters."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--inventory", required=True)
    ap.add_argument("--plan", required=True)
    ap.add_argument("--commit", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    doc = build(a.inventory, a.plan, a.commit)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(doc, f, sort_keys=True, indent=1)
        f.write("\n")
    print("Proof Planner mutation DAG: %d tests, %d source objects, %d object-test edges; exact commit %s" %
          (sum(n["kind"] == "test" for n in doc["nodes"]),
           sum(n["kind"] == "source-object" for n in doc["nodes"]), len(doc["edges"]), a.commit))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print("mutation DAG unavailable; mutation adapters must use full suites: " + str(exc), file=sys.stderr)
        sys.exit(1)
