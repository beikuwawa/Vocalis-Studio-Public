"""Real isolated project/table/routes; no models, FFmpeg or publication run."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import land_voicepack as land
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.export_settings import ExportSettingsStore, land_export_directories
from voicepack_backend.land_display_groups import CATEGORY_ORDER, display_category
from voicepack_backend.project_paths import project_record
from voicepack_backend.project_store import ProjectStore
from voicepack_service.air_audio_ops import AirAudioOps
from voicepack_service.air_ops import AirOps
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class LandDisplayScopeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="land-display-scope-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.projects = ProjectOps(ProjectStore(self.root / "recent.json", settings_store=settings))
        created = self.projects.create({"workflow": "tools", "category": "land", "name": "分类 导出",
            "parent_dir": str(self.root / "projects"), "language": "en", "speakers": []})
        self.project = Path(created["path"])
        self.ops = LandOps(project_ops=self.projects)
        self.snapshot = self.ops.store_ensure({})
        self.store = land.load_land_store(self.project)
        self.record = project_record(self.project, land.STORE_NAME)
        self.before = self.record.read_bytes()

    def ids(self, category):
        return [key for key in self.store["order"]
                if display_category(self.store["items"][key]) == category]

    def test_display_projection_preserves_native_groups_and_additional_identity(self):
        shown = self.snapshot["display_groups"]
        self.assertEqual(sum(row["count"] for row in shown), 1103)
        expected = [category for categories in CATEGORY_ORDER.values() for category in categories
                    if self.ids(category)]
        self.assertEqual([row["group_id"] for row in shown], expected)
        additional = next(row for row in shown if row["group_id"] == "additional_01")
        self.assertEqual(additional["section"], "radio")
        self.assertEqual(additional["label"], "additional_01")
        self.assertEqual(additional["count"], len(self.ids("additional_01")))
        self.assertNotIn("additional_01", [row["group_id"] for row in self.snapshot["groups"]])
        self.assertIn("information", [row["group_id"] for row in self.snapshot["groups"]])
        self.assertTrue(all(self.store["items"][key]["group_id"] == "information"
                            for key in self.ids("additional_01")))
        self.assertEqual(self.record.read_bytes(), self.before)

    def test_category_export_uses_whole_authority_not_search_or_page(self):
        category = "additional_01"
        selected = self.ids(category)
        self.assertGreater(len(selected), 2)
        first = self.ops.store_get({"display_category": category, "limit": 1})
        second = self.ops.store_get({"display_category": category, "limit": 1, "offset": 1})
        self.assertEqual(first["matched"], len(selected))
        self.assertEqual(first["items"][0]["item_id"], selected[0])
        self.assertEqual(second["items"][0]["item_id"], selected[1])
        self.assertEqual(self.ops.store_get({"group_id": "information", "limit": 1})["matched"],
            sum(row["group_id"] == "information" for row in self.store["items"].values()))
        payload = {"display_category": category, "query": "cannot-match", "limit": 1, "offset": 900}
        preview = self.ops.export_preview(payload)
        started = self.ops.export_start(payload)
        # Fixtures have no audio. The blocked set proves both operations selected
        # the entire category, including rows outside the visible/search page.
        self.assertEqual(preview["blocked_count"], len(selected))
        self.assertEqual(started["blocked_count"], len(selected))
        self.assertFalse(started["started"])
        self.assertIsNone(self.ops._coordinator)
        self.assertEqual(self.ops.export_preview({"item_ids": [selected[0]]})["blocked_count"], 1)
        self.assertEqual(self.ops.export_preview({"item_ids": []})["ready"], 0)
        self.assertEqual(self.ops.export_preview({})["ready"], 0)
        self.assertEqual(self.record.read_bytes(), self.before)

    def test_display_filter_does_not_change_additional_actual_export_route(self):
        key = self.ids("additional_01")[0]
        row = self.store["items"][key]
        settings, _revision = ExportSettingsStore(self.project).load()
        before = land_export_directories(self.project, settings, [row])[key]
        self.ops.store_get({"display_category": "additional_01"})
        self.ops.export_preview({"display_category": "additional_01"})
        after = land_export_directories(self.project, settings,
            [land.load_land_store(self.project)["items"][key]])[key]
        self.assertEqual(before, after)
        self.assertEqual(after.parts[-2:], ("无线电", "additional_01"))
        self.assertEqual(row["group_id"], "information")
        self.assertEqual(self.record.read_bytes(), self.before)

    def test_invalid_scope_is_rejected_before_it_can_fall_back_to_all(self):
        key = self.store["order"][0]
        cases = [{"display_category": value} for value in ("missing", "", None, 3)]
        cases += [{"item_ids": value} for value in (None, "all", [key, 2], [key, key], ["missing"])]
        cases += [{"item_ids": [key], "display_category": "additional_01"}]
        with patch.object(self.ops, "_export_plan", side_effect=AssertionError("invalid scope reached all export")):
            for payload in cases:
                for handler in (self.ops.export_preview, self.ops.export_start):
                    with self.subTest(payload=payload, handler=handler.__name__), self.assertRaises(ProjectOpsError):
                        handler(payload)
        with self.assertRaises(ProjectOpsError):
            self.ops.store_get({"display_category": "missing"})
        self.assertEqual(self.record.read_bytes(), self.before)

    def test_air_inherits_only_explicit_items_or_all_not_land_categories(self):
        created = self.projects.create({"workflow": "tools", "category": "air", "name": "空战 范围",
            "parent_dir": str(self.root / "projects"), "language": "en", "speakers": []})
        air = AirOps(self.projects)
        payload = {"project_id": created["config"]["project_id"], "language": "en"}
        air.store_ensure(payload)
        adapter = AirAudioOps(air, audio_backend=self.ops)
        for handler in (adapter.export_preview, adapter.export_start):
            with self.subTest(handler=handler.__name__), self.assertRaises(ProjectOpsError) as raised:
                handler({**payload, "display_category": "additional_01"})
            self.assertEqual(raised.exception.code, "bad_params")
            self.assertEqual(raised.exception.params, {"field": "display_category"})
        self.assertEqual(adapter.export_preview(payload)["ready"], 0)
        self.assertEqual(adapter.export_preview({**payload, "item_ids": []})["ready"], 0)
        self.assertIsNone(adapter._coordinator)


if __name__ == "__main__":
    unittest.main()
