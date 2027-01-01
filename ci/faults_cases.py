"""The fault cases of this project (faults.py runs them): edits put into a copy of the tree, and the stack each must turn red.

name: (edits, {stack: None for true, or the text the failure shows for false}); an edit is (file, anchor, replacement). The red proofs
of the gates themselves are still missing here: they are ported next from the seeded proofs of p1.
"""

CASES = {
    "tampering": ([], {}),
    "blind-extractor": ([], {}),
}
NIGHTLY_CASES = ()
