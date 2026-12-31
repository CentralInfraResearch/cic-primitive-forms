"""Exact-commit object-to-fuzz-target scope for the proof-primary PR pipeline.

Targets are narrowed only when the qualified Go dependency graph or the Rust
fuzz-target API roots prove a path from the changed object. Corpus and target
source edits select their direct targets. Any uncertainty preserves the
existing language-wide fuzz matrix.
"""
import argparse
import json
import os
import re
import sys

SCHEMA = "cic-proof-plan/fuzz-scope/v1"
GO_TARGETS = ("Parse", "Validate", "Access", "ExpandCollapse", "ApplyDefaults", "Normalize", "ResolvePolicy",
              "SourceSpan", "EditScalar", "Diff", "Patch", "ReadDiff", "Canonical", "Materialize", "Receipt")
RUST_TARGETS = ("parse", "validate", "access", "expand", "defaults", "normalize", "resolve", "source_span",
                "edit_scalar", "diff", "patch", "read_diff", "canonical", "materialize", "receipt")
PATCH_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
GO_BUILD = re.compile(r"^go/(go\.mod|go\.sum|go\.work|go\.work\.sum)$")
RUST_BUILD = re.compile(r"^(rust/(Cargo\.toml|Cargo\.lock)|rust/fuzz/(Cargo\.toml|Cargo\.lock)|\.cargo/config\.toml|rust/\.cargo/config\.toml)$")


def graph_reach(nodes, entries):
    """Map every dependency node to the fuzz targets that can reach it."""
    reach = {ident: set() for ident in nodes}
    for ident, target in entries:
        todo, seen = [ident], set()
        while todo:
            cur = todo.pop()
            if cur in seen or cur not in nodes:
                continue
            seen.add(cur)
            reach[cur].add(target)
            todo.extend(nodes[cur].get("deps", []))
    return reach


def build_go(graph, plan):
    """Build a qualified Go object-to-fuzz-target map from the typed dependency graph."""
    if plan.get("extractor_errors", {}).get("go"):
        raise ValueError("Go extractor reported an error")
    qualified = set(plan.get("qualified", {}).get("go", []))
    if not qualified or graph.get("schema") != "cic-lab/typeddeps/v2":
        raise ValueError("Go graph or qualification is unavailable")
    nodes = {n.get("id"): n for n in graph.get("nodes", [])}
    if not nodes or None in nodes or len(nodes) != len(graph.get("nodes", [])):
        raise ValueError("Go graph has missing or duplicate nodes")
    if any(n.get("analysis", {}).get("status") != "COMPLETE" or not set(n.get("constructs", [])) <= qualified for n in nodes.values()):
        raise ValueError("Go graph is incomplete or contains unqualified constructs")
    entries = []
    for ident, n in nodes.items():
        short = ident.rsplit(".", 1)[-1]
        if n.get("entry") and short.startswith("Fuzz"):
            target = short[4:]
            if target not in GO_TARGETS:
                raise ValueError("unregistered Go fuzz target: " + target)
            entries.append((ident, target))
    if {t for _, t in entries} != set(GO_TARGETS):
        raise ValueError("Go graph fuzz entries do not match the registered target list")
    reach = graph_reach(nodes, entries)
    opaque = set()
    for ident, target in entries:
        if any(nodes[i].get("opaque") or nodes[i].get("analysis", {}).get("status") != "COMPLETE" for i in reach if target in reach[i]):
            opaque.add(target)
    objects = []
    for ident, n in nodes.items():
        if n.get("test") or not n.get("file") or n.get("line") is None:
            continue
        objects.append({"file": n["file"].replace(os.sep, "/"), "line": n["line"],
                        "end_line": n.get("end_line", n["line"]),
                        "targets": sorted(reach[ident]), "opaque": bool(n.get("opaque")),
                        "analysis": n.get("analysis", {}).get("status")})
    return {"targets": sorted(GO_TARGETS), "opaque_targets": sorted(opaque), "objects": objects}


def rust_import_roots(path, text):
    """Extract simple public API imports; unsupported use-tree shapes mark the target opaque."""
    roots, found = set(), False
    pattern = re.compile(r"\buse\s+cic_primitive_forms::([^;]+);", re.S)
    for match in pattern.finditer(text):
        found = True
        body = match.group(1).strip()
        if body.startswith("{") and body.endswith("}"):
            body = body[1:-1]
            parts = [p.strip() for p in body.split(",") if p.strip()]
            for part in parts:
                if "{" in part or "}" in part:
                    return None
                roots.add(part.split(" as ", 1)[0].split("::")[-1].strip())
        elif "{" not in body and "}" not in body:
            roots.add(body.split(" as ", 1)[0].split("::")[-1].strip())
        else:
            return None
    for name in re.findall(r"\bcic_primitive_forms::([A-Za-z_][A-Za-z0-9_]*)", text):
        roots.add(name)
        found = True
    return sorted(roots) if found and roots else None


def rust_symbol(node_id):
    """Extract the Rust symbol name from a supported SCIP node identifier."""
    tail = node_id.rsplit("::", 1)[-1]
    for suffix in ("().", "#", "."):
        if tail.endswith(suffix):
            return tail[:-len(suffix)]
    return tail


def rust_source_is_opaque(target, text):
    """Reject narrowing for source constructs the import-root mapper cannot model."""
    modules = re.findall(r"^\s*mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:;|\{)", text, re.M)
    if modules and (target != "receipt" or set(modules) != {"receipt_check"}):
        return True
    attributes = re.findall(r"#\[\s*([A-Za-z_][A-Za-z0-9_]*)", text)
    known_attributes = {"derive", "allow", "cfg", "path", "inline", "doc", "warn", "deny", "expect",
                        "deprecated", "must_use", "repr", "test", "macro_use", "forbid"}
    if any(name not in known_attributes for name in attributes):
        return True
    macros = re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)!\s*[({\[]", text)
    known_macros = {"fuzz_target", "assert", "assert_eq", "assert_ne", "panic", "format", "format_args",
                    "vec", "matches", "unreachable", "todo", "dbg"}
    return any(name not in known_macros for name in macros)


def build_rust(graph, plan, repo):
    """Build a conservative Rust fuzz-target map from qualified API roots and graph reachability."""
    if plan.get("extractor_errors", {}).get("rust"):
        raise ValueError("Rust extractor reported an error")
    qualified = set(plan.get("qualified", {}).get("rust", []))
    if not qualified or graph.get("schema") != "cic-lab/typeddeps/v2":
        raise ValueError("Rust graph or qualification is unavailable")
    nodes = {n.get("id"): n for n in graph.get("nodes", [])}
    if not nodes or None in nodes or len(nodes) != len(graph.get("nodes", [])):
        raise ValueError("Rust graph has missing or duplicate nodes")
    by_name = {}
    for ident, n in nodes.items():
        by_name.setdefault(rust_symbol(ident), []).append(ident)
    root = os.path.join(repo, "rust", "fuzz", "fuzz_targets")
    if not os.path.isdir(root):
        raise ValueError("Rust fuzz target directory is missing")
    targets, closures, opaque = [], {}, []
    for filename in sorted(x for x in os.listdir(root) if x.endswith(".rs")):
        target = filename[:-3]
        if target not in RUST_TARGETS:
            raise ValueError("unregistered Rust fuzz target: " + target)
        with open(os.path.join(root, filename), encoding="utf-8") as fh:
            text = fh.read()
        roots = rust_import_roots(os.path.join(root, filename), text)
        source_opaque = rust_source_is_opaque(target, text)
        if target == "receipt":
            with open(os.path.join(repo, "rust", "fuzz", "receipt_check.rs"), encoding="utf-8") as fh:
                receipt_text = fh.read()
            receipt_roots = rust_import_roots("receipt_check.rs", receipt_text)
            roots = sorted(set(roots or ()) | set(receipt_roots or ())) if roots or receipt_roots else None
            source_opaque = source_opaque or rust_source_is_opaque("receipt_check", receipt_text)
        targets.append(target)
        matches = []
        if roots:
            for name in roots:
                found = by_name.get(name, [])
                if len(found) != 1:
                    matches = []
                    break
                matches.extend(found)
        if not matches:
            opaque.append(target)
            closures[target] = set()
            continue
        todo, seen = list(matches), set()
        while todo:
            ident = todo.pop()
            if ident in seen or ident not in nodes:
                continue
            seen.add(ident)
            todo.extend(nodes[ident].get("deps", []))
        if source_opaque or any(nodes[i].get("analysis", {}).get("status") != "COMPLETE" or
               not set(nodes[i].get("constructs", [])) <= qualified for i in seen):
            opaque.append(target)
        closures[target] = seen
    if sorted(targets) != sorted(RUST_TARGETS):
        raise ValueError("Rust fuzz sources do not match the registered target list")
    objects = []
    for target, closure in closures.items():
        for ident in closure:
            n = nodes[ident]
            if n.get("file") and n.get("line") is not None:
                objects.append({"target": target, "file": n["file"].replace(os.sep, "/"), "line": n["line"],
                                "end_line": n.get("end_line", n["line"])})
    return {"targets": sorted(RUST_TARGETS), "opaque_targets": sorted(set(opaque)), "objects": objects}


def build(go_graph, rust_graph, plan, repo, commit):
    """Combine exact-commit Go and Rust maps, preserving opaque target fallbacks."""
    if plan.get("tooling_trust") != "main":
        raise ValueError("planner is not trusted from main")
    return {"schema": SCHEMA, "commit": commit,
            "go": build_go(go_graph, plan), "rust": build_rust(rust_graph, plan, repo)}


def rust_patch_ranges(text):
    """Read changed Rust source line ranges from the diff-gate unified patch."""
    current, ranges = None, {}
    for line in text.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
        elif current and line.startswith("@@"):
            m = PATCH_HUNK.match(line)
            if not m:
                raise ValueError("cannot parse Rust fuzz diff hunk")
            start, count = int(m.group(1)), int(m.group(2) or 1)
            ranges.setdefault(current, []).append((start, start + max(count, 1) - 1))
    return ranges


def target_scope(scope, changed, go_ranges, rust_patch):
    """Select target names by direct target/corpus changes or proven object reachability."""
    selected = {"go": set(), "rust": set()}
    fallback = {"go": False, "rust": False}
    shared = any(p.startswith(("corpus/", "testdata/")) for p in changed)
    if shared:
        return {"go": list(GO_TARGETS), "rust": list(RUST_TARGETS)}, ["shared corpus changed"]
    for path in changed:
        if GO_BUILD.match(path):
            fallback["go"] = True
        elif RUST_BUILD.match(path):
            fallback["rust"] = True
        elif path.startswith("go/testdata/fuzz/"):
            tail = path.split("/", 3)[-1].split("/", 1)[0]
            name = tail[4:] if tail.startswith("Fuzz") else ""
            if name in GO_TARGETS:
                selected["go"].add(name)
            else:
                fallback["go"] = True
        elif path == "go/receipt_fuzz_test.go":
            selected["go"].add("Receipt")
        elif path == "go/fuzz_test.go":
            fallback["go"] = True
        elif path.startswith("rust/fuzz/corpus/"):
            name = path.split("/", 3)[-1].split("/", 1)[0]
            if name in RUST_TARGETS:
                selected["rust"].add(name)
            else:
                fallback["rust"] = True
        elif path.startswith("rust/fuzz/fuzz_targets/") and path.endswith(".rs"):
            name = os.path.basename(path)[:-3]
            if name in RUST_TARGETS:
                selected["rust"].add(name)
            else:
                fallback["rust"] = True
        elif path == "rust/fuzz/receipt_check.rs":
            selected["rust"].add("receipt")
        elif path.startswith("rust/fuzz/"):
            fallback["rust"] = True
        elif path.startswith("go/") and path not in go_ranges and not path.startswith("go/testdata/fuzz/"):
            # The coarse matrix says Go is relevant, but the object-range file
            # is absent (for example a deletion or an unmodelled Go file).
            fallback["go"] = True
        elif path.startswith("rust/src/") and path[5:] not in rust_patch:
            # Never combine one direct target selection with an unaccounted
            # product-code edit whose synthetic patch has no usable hunk.
            fallback["rust"] = True
    for path, spans in go_ranges.items():
        if not path.startswith("go/"):
            fallback["go"] = True
            continue
        objects = [o for o in scope["go"]["objects"] if o["file"] == path[3:]]
        for start, end in spans:
            hits = [o for o in objects if o["line"] <= end and start <= o["end_line"]]
            if not hits or any(o["opaque"] or o["analysis"] != "COMPLETE" for o in hits):
                fallback["go"] = True
                break
            size = min(o["end_line"] - o["line"] for o in hits)
            selected["go"].update(t for o in hits if o["end_line"] - o["line"] == size for t in o["targets"])
    for path, spans in rust_patch.items():
        # diff_gate emits crate-relative paths; graph providers may emit either
        # crate-relative or repository-relative paths. Normalize only the
        # known rust/ prefix, and retain fail-closed behavior on no match.
        rel = path[5:] if path.startswith("rust/") else path
        objects = [o for o in scope["rust"]["objects"]
                   if (o["file"][5:] if o["file"].startswith("rust/") else o["file"]) == rel]
        for start, end in spans:
            hits = [o for o in objects if o["line"] <= end and start <= o["end_line"]]
            if not hits:
                fallback["rust"] = True
                break
            selected["rust"].update(o["target"] for o in hits)
    for lang in ("go", "rust"):
        selected[lang].update(scope[lang]["opaque_targets"])
        if fallback[lang] or not selected[lang]:
            selected[lang] = set(scope[lang]["targets"])
    return {"go": [t for t in GO_TARGETS if t in selected["go"]],
            "rust": [t for t in RUST_TARGETS if t in selected["rust"]]}, []


def main(argv=None):
    """Build or apply a fuzz-target scope map, falling back conservatively on uncertainty."""
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    for opt in ("go-graph", "rust-graph", "plan", "repo", "commit", "out"):
        b.add_argument("--" + opt, required=True)
    s = sub.add_parser("select")
    for opt in ("map", "changed", "go-ranges", "rust-patch", "coarse", "commit", "out"):
        s.add_argument("--" + opt, required=True)
    a = ap.parse_args(argv)
    if a.cmd == "build":
        with open(a.go_graph, encoding="utf-8") as f: gg = json.load(f)
        with open(a.rust_graph, encoding="utf-8") as f: rg = json.load(f)
        with open(a.plan, encoding="utf-8") as f: plan = json.load(f)
        result = build(gg, rg, plan, a.repo, a.commit)
    else:
        with open(a.map, encoding="utf-8") as f: scope = json.load(f)
        with open(a.changed, encoding="utf-8") as f: changed = json.load(f)
        with open(a.go_ranges, encoding="utf-8") as f: gr = json.load(f)
        with open(a.rust_patch, encoding="utf-8") as f: rp = rust_patch_ranges(f.read())
        with open(a.coarse, encoding="utf-8") as f: coarse = json.load(f)
        if scope.get("schema") != SCHEMA or scope.get("commit") != a.commit:
            result = coarse
        else:
            result, _ = target_scope(scope, changed, gr, rp)
            # Only refine the existing matrix: this layer can remove targets,
            # never add a language or target that the coarse policy omitted.
            for lang in ("go", "rust"):
                allowed = {x.get("name") for x in coarse if x.get("lang") == lang}
                result[lang] = [name for name in result[lang] if name in allowed]
            result = [{"lang": lang, "name": name} for lang in ("go", "rust") for name in result[lang]]
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(result, f, separators=(",", ":"))
        return 0
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(result, f, sort_keys=True, indent=1)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        print("fuzz target scope unavailable: " + str(exc), file=sys.stderr)
        sys.exit(1)
