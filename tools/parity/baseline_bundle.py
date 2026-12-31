#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Create and verify the same-run, digest-bound baselines used by edit/diff/patch proof jobs."""

import argparse
import hashlib
import json
import os
import stat
import sys

KINDS = ("edit", "diff", "patch")
FILES = tuple("%s/%s" % (kind, name) for kind in KINDS for name in ("in.jsonl", "rust.jsonl", "go.jsonl"))


def canonical(value):
    """Return the stable UTF-8 JSON representation used for the bundle manifest."""
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def sha256(data):
    """Return the lowercase SHA-256 digest of a byte string."""
    return hashlib.sha256(data).hexdigest()


def regular_bytes(root, rel):
    """Read one regular bundle file, refusing symlinks and other file types."""
    path = os.path.join(root, *rel.split("/"))
    st = os.lstat(path)
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file: " + rel)
    with open(path, "rb") as fh:
        return fh.read()


def create(root, commit, rust_toolchain, go_version):
    """Write a manifest binding every fixed baseline file to source and toolchain."""
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        raise ValueError("commit must be a full lowercase Git SHA-1")
    records = {rel: sha256(regular_bytes(root, rel)) for rel in FILES}
    manifest = {"schema": 1, "source_commit": commit,
                "environment": {"rust_toolchain": rust_toolchain, "go_version": go_version},
                "files": records}
    raw = canonical(manifest)
    path = os.path.join(root, "manifest.json")
    with open(path, "wb") as fh:
        fh.write(raw)
    return sha256(raw)


def verify(root, commit, expected_manifest_sha256):
    """Verify the trusted producer digest, exact source revision, inventory and file bytes."""
    raw = regular_bytes(root, "manifest.json")
    if sha256(raw) != expected_manifest_sha256:
        raise ValueError("manifest digest differs from the producer job output")
    try:
        manifest = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("manifest is not valid JSON") from exc
    if manifest.get("schema") != 1 or manifest.get("source_commit") != commit:
        raise ValueError("baseline bundle is not pinned to this exact source commit")
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != set(FILES):
        raise ValueError("manifest file inventory is incomplete or contains unexpected entries")
    for rel in FILES:
        if sha256(regular_bytes(root, rel)) != files[rel]:
            raise ValueError("file digest mismatch: " + rel)
    return manifest


def main(argv=None):
    """Create or verify a baseline bundle from the command line; fail closed on errors."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("create")
    make.add_argument("--root", required=True)
    make.add_argument("--commit", required=True)
    make.add_argument("--rust-toolchain", required=True)
    make.add_argument("--go-version", required=True)
    make.add_argument("--github-output")
    check = sub.add_parser("verify")
    check.add_argument("--root", required=True)
    check.add_argument("--commit", required=True)
    check.add_argument("--manifest-sha256", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "create":
            digest = create(args.root, args.commit, args.rust_toolchain, args.go_version)
            if args.github_output:
                with open(args.github_output, "a", encoding="utf-8") as fh:
                    fh.write("manifest_sha256=%s\n" % digest)
            print("baseline manifest sha256: " + digest)
        else:
            verify(args.root, args.commit, args.manifest_sha256)
            print("baseline bundle: exact commit and all 9 file digests PASS")
    except (OSError, ValueError, KeyError) as exc:
        print("baseline bundle: FAIL: %s" % exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
