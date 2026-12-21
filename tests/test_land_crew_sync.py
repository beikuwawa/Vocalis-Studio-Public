import unittest

from voicepack_backend.land_allocation import crew_track_sync_slots, plan_crew_track_sync
from voicepack_backend.land_lyrics import load_default_land_template


class CrewTrackSyncTests(unittest.TestCase):
    def setUp(self):
        self.slots = crew_track_sync_slots(load_default_land_template()["items"])
        self.assertEqual(len(self.slots), 108)

    def plan(self, *available, prefer_loader=False):
        keys_by_id = {row["item_id"]: key for key, row in self.slots.items()}
        ids = {self.slots[key]["item_id"] for key in available}
        order = ("loader", "driver") if prefer_loader else ("driver", "loader")
        return {keys_by_id[target["item_id"]]: keys_by_id[source["item_id"]]
                for source, target in plan_crew_track_sync(self.slots, ids, gunner_source_order=order)}

    def test_requires_same_state_and_variant_for_both_teammates(self):
        self.assertEqual(self.plan(("driver", "gunner_stunned", 1),
                                   ("driver", "loader_stunned", 2),
                                   ("driver", "loader_unconscious", 1)), {})

    def test_driver_two_complete_lines_map_to_both_views(self):
        g = ("driver", "gunner_stunned", 1)
        l = ("driver", "loader_stunned", 1)
        self.assertEqual(self.plan(g, l), {("gunner", "driver_stunned", 1): g, ("gunner", "loader_stunned", 1): l,
                                           ("loader", "driver_stunned", 1): l, ("loader", "gunner_stunned", 1): g})

    def test_gunner_chooses_one_complete_source_then_falls_back(self):
        dg = ("driver", "gunner_unconscious", 2)
        dl = ("driver", "loader_unconscious", 2)
        ld = ("loader", "driver_unconscious", 2)
        lg = ("loader", "gunner_unconscious", 2)
        gd, gl = ("gunner", "driver_unconscious", 2), ("gunner", "loader_unconscious", 2)
        for prefer_loader, expected in ((False, (dg, dl)), (True, (ld, lg))):
            with self.subTest(prefer_loader=prefer_loader):
                for occupied in (ld, lg):
                    self.slots[occupied]["current_audio"] = {"existing": True}
                self.assertEqual(self.plan(dg, dl, ld, lg, prefer_loader=prefer_loader), dict(zip((gd, gl), expected)))
        self.assertEqual(self.plan(dg, ld, lg), {gd: ld, gl: lg})

    def test_selected_event_does_not_pick_unrelated_tracks(self):
        catalog = load_default_land_template()["items"]
        for event, suffix, count in (("fire", "fire", 9), ("stunned", "stunned", 18),
                                     ("unconscious", "unconscious", 18)):
            with self.subTest(event=event):
                slots = crew_track_sync_slots(catalog, event=event)
                self.assertEqual(len(slots), count)
                self.assertTrue(all(key[1].rsplit("_", 1)[-1] == suffix for key in slots))
        slots = crew_track_sync_slots(catalog, event="fire_engine")
        self.assertEqual(len(slots), 9)
        self.assertTrue(all(key[1] == "fire_engine" for key in slots))

    def test_fills_only_empty_and_keeps_first_person_event(self):
        source = ("driver", "damaged", 3)
        kept, missing = ("gunner", "damaged", 3), ("loader", "damaged", 3)
        self.slots[kept]["current_audio"] = {"existing": True}
        self.assertEqual(self.plan(source, ("loader", "fire_engine", 2)), {missing: source})


if __name__ == "__main__":
    unittest.main()
