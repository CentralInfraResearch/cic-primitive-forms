# SPDX-License-Identifier: Apache-2.0
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shard_count  # noqa: E402

B = {"max_mutants_per_shard": 100, "budget_seconds": 600, "fixed_seconds": 180, "max_shards": 24,
     "max_total_shards": 19,
     "rust": {"seconds_per_mutant": 6}, "go": {"seconds_per_mutant": 2}}


class ShardCount(unittest.TestCase):
    def test_the_measured_state_of_72(self):
        self.assertEqual(shard_count.shard_count(B, "rust", 1059), 16)   # the time bound (70 mutants in 420 s) is stricter than 100
        self.assertEqual(shard_count.shard_count(B, "go", 2045), 21)     # the size bound is stricter

    def test_each_bound_alone(self):
        self.assertEqual(shard_count.shard_count(B, "rust", 100), 2)      # 600 s of work does not fit 420 s
        self.assertEqual(shard_count.shard_count(B, "go", 100), 1)
        self.assertEqual(shard_count.shard_count(B, "go", 101), 2)        # one over the size bound

    def test_the_count_is_at_least_one_and_at_most_the_cap(self):
        self.assertEqual(shard_count.shard_count(B, "go", 0), 1)
        self.assertEqual(shard_count.shard_count(B, "rust", 100000), 24)

    def test_bad_input_is_refused(self):
        with self.assertRaises(ValueError):
            shard_count.shard_count(B, "go", -1)
        with self.assertRaises(ValueError):
            shard_count.shard_count(dict(B, fixed_seconds=600), "go", 10)

    def test_the_committed_budget_is_complete(self):
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "shard_budget.json"), encoding="utf-8") as fh:
            b = json.load(fh)
        for k in ("max_mutants_per_shard", "budget_seconds", "fixed_seconds", "max_shards"):
            self.assertIsInstance(b[k], int, k)
        self.assertGreaterEqual(shard_count.shard_count(b, "rust", 1059), 11)

    def test_combined_plan_respects_shared_ceiling_deterministically(self):
        desired, allocated = shard_count.combined_counts(B, 1059, 2045, reserved_shards=3)
        self.assertEqual(desired, {"rust": 16, "go": 21})
        self.assertEqual(sum(allocated.values()) + 3, 19)
        self.assertGreater(allocated["rust"], 0)
        self.assertGreater(allocated["go"], 0)
        self.assertLessEqual(allocated["rust"], desired["rust"])
        self.assertLessEqual(allocated["go"], desired["go"])
        self.assertEqual(allocated, shard_count.combined_counts(B, 1059, 2045, reserved_shards=3)[1])

    def test_combined_plan_keeps_desired_counts_when_the_cap_does_not_bind(self):
        desired, allocated = shard_count.combined_counts(B, 50, 50)
        self.assertEqual(desired, {"rust": 1, "go": 1})
        self.assertEqual(allocated, desired)

    def test_combined_plan_rejects_bad_inputs(self):
        with self.assertRaises(ValueError):
            shard_count.combined_counts(dict(B, max_total_shards=0), 10, 10)
        with self.assertRaises(ValueError):
            shard_count.combined_counts(B, -1, 10)
        with self.assertRaises(ValueError):
            shard_count.combined_counts(B, 10, 10, reserved_shards=19)


if __name__ == "__main__":
    unittest.main()
