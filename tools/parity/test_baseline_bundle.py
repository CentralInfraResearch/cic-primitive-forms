#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import baseline_bundle as b


class BaselineBundleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        for rel in b.FILES:
            path = os.path.join(self.root, *rel.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(("fixture:" + rel).encode())
        self.commit = "a" * 40
        self.digest = b.create(self.root, self.commit, "1.99.1", "go version go1.27.2 linux/amd64")

    def test_exact_commit_and_every_file_digest_verify(self):
        manifest = b.verify(self.root, self.commit, self.digest)
        self.assertEqual(set(manifest["files"]), set(b.FILES))

    def test_wrong_commit_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "exact source commit"):
            b.verify(self.root, "b" * 40, self.digest)

    def test_wrong_manifest_digest_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            b.verify(self.root, self.commit, "0" * 64)

    def test_tampered_input_or_dump_is_rejected(self):
        path = os.path.join(self.root, "edit", "rust.jsonl")
        with open(path, "ab") as fh:
            fh.write(b"tamper")
        with self.assertRaisesRegex(ValueError, "file digest mismatch"):
            b.verify(self.root, self.commit, self.digest)

    def test_missing_file_is_rejected(self):
        os.unlink(os.path.join(self.root, "patch", "go.jsonl"))
        with self.assertRaises(FileNotFoundError):
            b.verify(self.root, self.commit, self.digest)

    def test_manifest_with_missing_inventory_entry_is_rejected(self):
        path = os.path.join(self.root, "manifest.json")
        import json
        with open(path, "rb") as fh:
            manifest = json.load(fh)
        del manifest["files"]["edit/in.jsonl"]
        with open(path, "wb") as fh:
            fh.write(b.canonical(manifest))
        with open(path, "rb") as fh:
            changed_digest = b.sha256(fh.read())
        with self.assertRaisesRegex(ValueError, "inventory is incomplete"):
            b.verify(self.root, self.commit, changed_digest)

    def test_symlink_is_rejected(self):
        path = os.path.join(self.root, "diff", "go.jsonl")
        os.unlink(path)
        os.symlink(os.path.join(self.root, "edit", "go.jsonl"), path)
        with self.assertRaisesRegex(ValueError, "not a regular file"):
            b.verify(self.root, self.commit, self.digest)


if __name__ == "__main__":
    unittest.main()
