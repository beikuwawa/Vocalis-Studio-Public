"""Small filesystem/route checks; no models, synthesis, DSP, or user projects."""
import copy
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.export_settings import (ExportSettingsStore, export_defaults,
    export_directory, land_export_directory, land_export_directories, land_export_path_candidates)
from voicepack_backend.land_lyrics import load_default_land_template
from voicepack_backend.storage import write_json


class CompactExportRoutes(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="compact export 中文 ")
        self.addCleanup(self.temporary.cleanup)
        self.project = Path(self.temporary.name)
        self.config = {"schema_version": 2, "layout_version": 2, "project_id": "p1",
            "category": "air", "name": "隔离", "speakers": [], "language": "zh"}
        write_json(self.project / "project.json", self.config)
        self.settings = dict(export_defaults(), export_root="导出成品")

    def compact(self, enabled=True):
        return patch("voicepack_backend.project_paths.compact_storage", return_value=enabled, create=True)

    def test_compact_air_keeps_original_root_and_isolates_switched_languages(self):
        with self.compact():
            for code, folder in (("zh", ""), ("all_zh", ""), ("jp", "jp"), ("all_ja", "jp"),
                                 ("en", "en"), ("ru", "ru")):
                self.assertEqual(export_directory(self.project, dict(self.config, language=code), self.settings,
                    language=code, air=True), self.project / "导出成品" / folder / "all")
            custom = dict(self.settings, export_root="用户指定的英语 成品")
            self.assertEqual(export_directory(self.project, self.config, custom, language="en", air=True),
                self.project / "用户指定的英语 成品/en/all")

    def test_compact_ensure_only_four_air_directories_and_is_idempotent(self):
        with self.compact():
            settings, revision = ExportSettingsStore(self.project).ensure()
            self.assertEqual(revision, 1)
            self.assertEqual(ExportSettingsStore(self.project).ensure(), (settings, revision))
        self.assertEqual({path.name for path in (self.project / "导出成品").iterdir()},
            {"all", "betty", "rita", "xiao906"})

    def test_legacy_routes_include_each_air_language(self):
        with self.compact(False):
            ExportSettingsStore(self.project).ensure()
            self.assertEqual(export_directory(self.project, self.config, self.settings, language="jp", air=True),
                self.project / "导出成品/jp/all")
            self.assertEqual(export_directory(self.project, {"category": "land"}, self.settings,
                language="en", task_id="task1"), self.project / "导出成品/自由合成/task1")
        self.assertEqual({path.name for path in (self.project / "导出成品").iterdir()}, {"zh", "jp", "en", "ru"})

    def test_compact_free_results_need_explicit_mapping_instead_of_guessed_directory(self):
        with self.compact():
            for category in ("air", "land"):
                with self.assertRaisesRegex(ValueError, "先分配.*另存"):
                    export_directory(self.project, {"category": category}, self.settings,
                        language="en", task_id="task1")
        self.assertFalse((self.project / "导出成品").exists())

    def test_all_1103_slots_route_to_exact_ten_leaves_without_template_changes(self):
        template = load_default_land_template()
        before = copy.deepcopy(template)
        store = {"groups": template["groups"], "items": {row["item_id"]: row for row in template["items"]}}
        counts = Counter()
        with self.compact(), patch("voicepack_backend.land_voicepack.load_land_store", return_value=store) as loader:
            routes = land_export_directories(self.project, self.settings, template["items"])
            loader.assert_called_once_with(self.project)
            for row in template["items"]:
                route = routes[row["item_id"]]
                counts[route.relative_to(self.project / "导出成品").as_posix()] += 1
            with self.assertRaisesRegex(ValueError, "完整槽位"):
                land_export_directory(self.project, self.settings, "information")
            forged = dict(template["items"][0], filename="different.wav")
            with self.assertRaisesRegex(ValueError, "不一致"):
                land_export_directory(self.project, self.settings, forged)
        self.assertEqual(counts, {"车组/artillery": 32, "车组/aviation": 3, "车组/chief_m": 31,
            "车组/commander": 239, "车组/driver": 146, "车组/gunner": 102, "车组/loader": 75,
            "无线电/information": 312, "无线电/situation": 66, "无线电/additional_01": 97})
        self.assertEqual(template, before)

    def test_older_land_uses_canonical_writes_and_retains_exact_legacy_read_paths(self):
        template = load_default_land_template()
        store = {"groups": template["groups"], "items": {row["item_id"]: row for row in template["items"]}}
        from voicepack_backend.land_display_groups import display_category
        information = next(row for row in template["items"] if display_category(row) == "information")
        additional = next(row for row in template["items"] if display_category(row) == "additional_01")
        root = self.project / "导出成品"
        with self.compact(False), patch("voicepack_backend.land_voicepack.load_land_store", return_value=store):
            self.assertEqual(land_export_directory(self.project, self.settings, "information"),
                root / "无线电/information")
            self.assertEqual(land_export_directory(self.project, self.settings, information),
                root / "无线电/information")
            paths = land_export_path_candidates(self.project, self.settings, [additional])
            filename = additional["filename"]
            self.assertEqual(paths[additional["item_id"]], (root / "无线电/additional_01" / filename,
                root / "information" / filename))

    def test_backend_and_existing_ui_share_the_exact_additional_inventory(self):
        from voicepack_backend import land_display_groups as backend
        from voicepack_ui import land_display_groups as ui
        self.assertIs(ui.ADDITIONAL_FILENAMES, backend.ADDITIONAL_FILENAMES)
        self.assertEqual(len(backend.ADDITIONAL_FILENAMES), 97)
        self.assertEqual(ui.ADDITIONAL_FILENAMES_SHA256, backend.ADDITIONAL_FILENAMES_SHA256)

    def test_real_info_descriptor_enables_compact_routes_and_protects_info(self):
        from voicepack_backend.export_settings import resolve_export_root
        config = dict(self.config, storage_profile="compact-v1")
        write_json(self.project / "info/project.json", config)
        (self.project / "project.json").unlink()
        settings, _ = ExportSettingsStore(self.project).ensure()
        self.assertEqual(export_directory(self.project, config, settings, language="zh", air=True),
            self.project / "导出成品/all")
        self.assertEqual(export_directory(self.project, config, settings, language="en", air=True),
            self.project / "导出成品/en/all")
        self.assertEqual(export_directory(self.project, config, settings, language="ru", air=True),
            self.project / "导出成品/ru/all")
        with self.assertRaisesRegex(ValueError, "项目配置"):
            resolve_export_root(self.project, dict(settings, export_root="info/不能覆盖"))

    def test_real_compact_land_ensure_creates_only_two_machine_roots(self):
        config = dict(self.config, category="land", storage_profile="compact-v1")
        write_json(self.project / "info/project.json", config)
        (self.project / "project.json").unlink()
        ExportSettingsStore(self.project).ensure()
        root = self.project / "导出成品"
        self.assertEqual({path.name for path in root.iterdir()}, {"车组", "无线电"})
        self.assertEqual({path.name for path in (root / "车组").iterdir()},
            {"artillery", "aviation", "chief_m", "commander", "driver", "gunner", "loader"})
        self.assertEqual({path.name for path in (root / "无线电").iterdir()},
            {"information", "situation", "additional_01"})


if __name__ == "__main__":
    unittest.main()
