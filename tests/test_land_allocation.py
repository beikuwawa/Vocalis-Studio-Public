from __future__ import annotations

import unittest
from dataclasses import FrozenInstanceError
from unittest.mock import patch

from voicepack_backend.land_allocation import build_allocation_plan


class LandAllocationTests(unittest.TestCase):
    def slots(self, count):
        return tuple("slot-{}".format(index) for index in range(count))

    def plan(self, count, source_indexes=(0, 1, 2), *, mode="fill", occupied=None):
        slots = self.slots(count)
        sources = tuple(slots[index] for index in source_indexes)
        return build_allocation_plan(
            "exact-group", slots, sources, sources if occupied is None else occupied, mode=mode
        )

    def source_numbers(self, plan):
        return "".join(str(plan.source_slot_ids.index(row.source_slot_id) + 1) for row in plan.assignments)

    def test_fill_six_total_slots_preserves_sources(self):
        plan = self.plan(6)
        self.assertEqual(self.source_numbers(plan), "123")
        self.assertEqual(tuple(row.target_slot_id for row in plan.assignments), self.slots(6)[3:])
        self.assertEqual(plan.preserved_slot_ids, self.slots(6)[:3])
        self.assertFalse(plan.requires_overwrite_confirmation)

    def test_fill_nine_and_twelve_total_slots_use_123_cycle(self):
        for count, expected in ((9, "123123"), (12, "123123123")):
            with self.subTest(count=count):
                self.assertEqual(self.source_numbers(self.plan(count)), expected)

    def test_fill_respects_source_order_and_skips_all_occupied(self):
        slots = self.slots(9)
        plan = self.plan(9, (2, 0, 1), occupied=(slots[0], slots[1], slots[2], slots[5]))
        self.assertEqual(self.source_numbers(plan), "12312")
        self.assertEqual(tuple(row.target_index for row in plan.assignments), (3, 4, 6, 7, 8))
        self.assertEqual(plan.preview[0], (slots[2], slots[3]))
        self.assertIn(slots[5], plan.preserved_slot_ids)
        self.assertTrue(all(row.action == "fill" for row in plan.assignments))

    def test_all_occupied_fill_is_noop(self):
        slots = self.slots(6)
        plan = self.plan(6, occupied=slots)
        self.assertEqual(plan.assignments, ())
        self.assertEqual(plan.preserved_slot_ids, slots)
        self.assertFalse(plan.requires_overwrite_confirmation)

    def test_rearrange_is_explicit_preview_requiring_confirmation(self):
        plan = self.plan(9, mode="rearrange")
        self.assertEqual(self.source_numbers(plan), "123123123")
        self.assertFalse(plan.requires_overwrite_confirmation)  # first three are same-slot no-ops
        occupied = self.slots(9)
        plan = self.plan(9, mode="rearrange", occupied=occupied)
        self.assertTrue(plan.requires_overwrite_confirmation)
        self.assertEqual([row.action for row in plan.assignments[:4]], ["keep", "keep", "keep", "overwrite"])
        self.assertEqual(plan.preserved_slot_ids, occupied[:3])

    def test_average_canonical_nine_and_twelve(self):
        for count, expected in ((9, "111222333"), (12, "111222333111")):
            with self.subTest(count=count):
                plan = self.plan(count, mode="average")
                self.assertEqual(self.source_numbers(plan), expected)
                self.assertTrue(plan.requires_overwrite_confirmation)
                self.assertEqual(len(plan.preview), count)

    def test_average_sources_in_distinct_original_buckets(self):
        self.assertEqual(self.source_numbers(self.plan(9, (0, 3, 6), mode="average")), "111222333")
        self.assertEqual(self.source_numbers(self.plan(12, (0, 3, 6), mode="average")), "111222333111")

    def test_average_special_source_indexes_zero_six_nine(self):
        # Original buckets 0, 2, 3 keep priority; empty bucket 1 uses sources[1].
        self.assertEqual(self.source_numbers(self.plan(12, (0, 6, 9), mode="average")), "111222222333")

    def test_average_displaced_sources_preserve_input_order(self):
        self.assertEqual(self.source_numbers(self.plan(12, (2, 1, 0), mode="average")), "111222333111")

    def test_average_two_sources_uses_bucket_index_cycle(self):
        self.assertEqual(self.source_numbers(self.plan(9, (0, 1), mode="average")), "111222111")

    def test_average_six_is_unavailable_and_normal_requires_explicit_call(self):
        with self.assertRaisesRegex(ValueError, "至少 9"):
            self.plan(6, mode="average")
        self.assertEqual(self.plan(6, mode="fill").mode, "fill")

    def test_average_rejects_non_multiple_of_three_and_too_many_sources(self):
        with self.assertRaisesRegex(ValueError, "3 的倍数"):
            self.plan(10, mode="average")
        with self.assertRaisesRegex(ValueError, "来源数超过"):
            self.plan(9, (0, 1, 2, 3), mode="average")

    def test_explicit_owner_map_rejects_cross_group_and_missing_owner(self):
        slots = self.slots(6)
        owners = {slot: "g" for slot in slots}
        build_allocation_plan("g", slots, slots[:3], slots[:3], owner_by_slot=owners)
        owners[slots[-1]] = "another-group"
        with self.assertRaisesRegex(ValueError, "跨组"):
            build_allocation_plan("g", slots, slots[:3], slots[:3], owner_by_slot=owners)
        del owners[slots[-1]]
        with self.assertRaisesRegex(ValueError, "归属缺失"):
            build_allocation_plan("g", slots, slots[:3], slots[:3], owner_by_slot=owners)

    def test_unknown_source_or_occupied_id_rejected(self):
        slots = self.slots(6)
        for sources, occupied in ((("foreign",), ("foreign",)), (slots[:1], (slots[0], "foreign"))):
            with self.subTest(sources=sources, occupied=occupied), self.assertRaisesRegex(ValueError, "不属于"):
                build_allocation_plan("g", slots, sources, occupied)

    def test_duplicate_ids_rejected_in_each_input(self):
        slots = self.slots(6)
        cases = ((slots + slots[:1], slots[:1], slots[:1]),
                 (slots, (slots[0], slots[0]), slots[:1]),
                 (slots, slots[:1], (slots[0], slots[0])))
        for args in cases:
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "重复"):
                build_allocation_plan("g", *args)

    def test_invalid_or_unordered_inputs_and_unoccupied_source_rejected(self):
        slots = self.slots(6)
        for args in (("", slots, slots[:1], slots[:1]),
                     ("g", (), (), ()),
                     ("g", slots, (), ()),
                     ("g", set(slots), slots[:1], slots[:1]),
                     ("g", slots, set(slots[:1]), slots[:1]),
                     ("g", slots, slots[:1], ())):
            with self.subTest(args=args), self.assertRaises(ValueError):
                build_allocation_plan(*args)
        with self.assertRaisesRegex(ValueError, "未知分配模式"):
            build_allocation_plan("g", slots, slots[:1], slots[:1], mode="auto")

    def test_exact_case_sensitive_ids_no_suffix_group_inference(self):
        slots = ("same__v1_1", "same__v1_2", "same__v1_3")
        plan = build_allocation_plan("explicit-split-v1", slots, slots[:1], slots[:1])
        self.assertEqual(tuple(row.target_slot_id for row in plan.assignments), slots[1:])
        for invalid in ("same__v2", "SAME__v1_1"):
            with self.assertRaises(ValueError):
                build_allocation_plan("explicit-split-v1", slots, (invalid,), (invalid,))

    def test_no_io_deterministic_and_snapshot_immutable(self):
        slots = list(self.slots(9))
        sources = slots[:3]
        occupied = list(sources)
        with patch("builtins.open", side_effect=AssertionError("allocator must not open files")):
            first = build_allocation_plan("g", slots, sources, occupied)
            self.assertEqual(first, build_allocation_plan("g", slots, sources, occupied))
        slots.reverse()
        sources.clear()
        occupied.clear()
        self.assertEqual(first.slot_ids, self.slots(9))
        self.assertEqual(first.source_slot_ids, self.slots(9)[:3])
        with self.assertRaises(FrozenInstanceError):
            first.mode = "average"
        with self.assertRaises(FrozenInstanceError):
            first.assignments[0].action = "overwrite"


if __name__ == "__main__":
    unittest.main()
