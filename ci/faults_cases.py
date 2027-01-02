"""The fault cases of this project (faults.py runs them): edits put into a copy of the tree, and the stack each must turn red.

name: (edits, {stack: None for true, or the text the failure shows for false}); an edit is (file, anchor, replacement).
The red proofs of the measuring tools themselves stay with their own selftests (the declared checks).
"""

GO_FILE, RS_FILE = "go/canonical.go", "rust/src/canonical.rs"
GO_FN = "func CanonicalDigest(b []byte) string {"
RS_FN = "pub fn canonical_digest(bytes: &[u8]) -> String {"

# name: (edits, {stack: None for true, or the text the failure shows for false})
CASES = {
    "go-bug": ([(GO_FILE, GO_FN + ' return "sha256:" + SHA256Hex(b) }', GO_FN + ' return "sha512:" + SHA256Hex(b) }')],
               {"unit-go": "--- FAIL"}),
    "rust-bug": ([(RS_FILE, RS_FN, RS_FN + '\n    if !bytes.is_empty() {\n        return String::new();\n    }')],
                 {"unit-rust": "panicked"}),
    "unformatted": ([(RS_FILE, RS_FN, RS_FN + "\n    let _x  =  1;")], {"lint": "Diff in"}),
    "tampering": ([], {}),
    "blind-extractor": ([], {}),
}
NIGHTLY_CASES = ()
