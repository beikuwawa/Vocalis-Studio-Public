"""Real XLSX round trips in disposable tool projects; no model or audio tasks."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.storage import file_hash
from voicepack_service.air_ops import AirOps
from voicepack_service.land_ops import LandOps
from voicepack_service.lyrics_presets import LyricsPresets
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class LyricsPresetTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="vocalis-presets-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.settings = self.root / "程序 目录" / "user_data"
        self.store = ProjectStore(self.root / "recent.json", settings_store=AppSettingsStore(self.settings))

    def project(self, name, category, language="en"):
        projects = ProjectOps(self.store)
        created = projects.create({"workflow": "tools", "category": category, "name": name,
            "parent_dir": str(self.root / "projects"), "language": language, "speakers": []})
        args = {"project_id": created["config"]["project_id"]}
        if category == "air":
            args["language"] = language
            ops = AirOps(projects)
        else:
            ops = LandOps(project_ops=projects)
        return ops, args, ops.store_ensure(args)

    def test_cross_project_real_workbooks(self):
        for category, count in (("air", 65), ("land", 1103)):
            with self.subTest(category=category):
                src, base, store = self.project(category + " 一", category)
                self.assertEqual(src.lyrics_presets(base), {"presets": []})
                item = store["items"][0]["item_id"]
                # The normal project-linked Save As path must survive preset
                # saves/restores, including the very first named save.
                ordinary = self.root / (category + " ordinary.xlsx")
                project_save = src.lyrics_export({**base, "expected_revision": store["revision"], "path": str(ordinary)})
                ordinary_bytes = ordinary.read_bytes()
                edited = src.text_set({**base, "item_id": item, "expected_revision": project_save["revision"],
                                       "text": "Line for reuse"})
                request = {**base, "expected_revision": edited["revision"], "preset_name": "常用 台词"}
                result = src.lyrics_export(request)
                path = Path(result["path"])
                expected = self.settings / "lyrics_presets" / category
                if category == "air":
                    expected /= "en"
                    self.assertEqual(src.lyrics_presets({**base, "language": "jp"})["presets"], [])
                self.assertEqual(path, expected / "常用 台词.xlsx")
                self.assertTrue(result["registered"])
                self.assertEqual(src.store_get(base)["lyrics_path"], str(ordinary))
                self.assertEqual(ordinary.read_bytes(), ordinary_bytes)
                self.assertFalse((expected / ".vocalis-lyrics-backups").exists())
                unchanged = file_hash(path)
                for options in ({}, {"overwrite": True, "expected_sha256": "0" * 64},
                                {"overwrite": True, "expected_sha256": unchanged}):
                    with self.assertRaisesRegex(ProjectOpsError, "lyrics_preset_exists"):
                        src.lyrics_export({**request, **options})
                    self.assertEqual(file_hash(path), unchanged)
                self.assertFalse((expected / ".vocalis-lyrics-backups").exists())
                dst, args, target = self.project(category + " 二", category)
                self.assertEqual(dst.lyrics_presets(args)["presets"], [{"name": "常用 台词", "path": str(path)}])
                preview = dst.lyrics_preview({**args, "path": str(path)})
                self.assertEqual(preview["changed"], 1)
                dst.lyrics_adopt({**args, "path": str(path), "expected_revision": target["revision"],
                                  "expected_sha256": preview["path_sha256"]})
                snapshot = dst.store_get(args)
                self.assertEqual(snapshot["items"][0]["text"], "Line for reuse")
                self.assertEqual(snapshot["counts"]["total"], count)
                reopened = ProjectOps(ProjectStore(self.root / "recent.json",
                    settings_store=AppSettingsStore(self.settings)))
                reopened.open(str(self.root / "projects" / (category + " 二")))
                reopened_ops = AirOps(reopened) if category == "air" else LandOps(project_ops=reopened)
                self.assertEqual(reopened_ops.lyrics_presets(args)["presets"], [{"name": "常用 台词", "path": str(path)}])
                self.assertEqual(reopened_ops.store_get(args)["items"][0]["text"], "Line for reuse")
                self.assertEqual(reopened_ops.lyrics_preview({**args, "path": str(path)})["changed"], 0)

    def test_first_save_creates_only_application_preset_folder(self):
        for category, language in (("land", "en"), ("air", "zh"), ("air", "jp"), ("air", "en"), ("air", "ru")):
            with self.subTest(category=category, language=language):
                ops, args, snapshot = self.project(category + language, category, language)
                folder = self.settings / "lyrics_presets" / category
                if category == "air":
                    folder /= language
                self.assertFalse(folder.exists())
                before = ops.store_get(args)
                saved = ops.lyrics_export({**args, "preset_name": "首次 中文 空格",
                                          "expected_revision": snapshot["revision"]})
                path = folder / "首次 中文 空格.xlsx"
                self.assertEqual(Path(saved["path"]), path)
                self.assertTrue(path.is_file())
                self.assertEqual(ops.store_get(args), before)
                self.assertEqual(ops.lyrics_presets(args)["presets"], [{"name": path.stem, "path": str(path)}])
                self.assertEqual(ops.lyrics_preview({**args, "path": str(path)})["changed"], 0)

    def test_ordinary_export_still_requires_confirmation_and_retains_backup(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, store = self.project(category, category)
                default = store["lyrics_path"] or store["lyrics_default_path"]
                suffix = "空战_en" if category == "air" else "陆战"
                self.assertEqual(Path(default).name, f"{category}_Vocalis 适配台词表_{suffix}.xlsx")
                path = self.root / (category + " exported.xlsx")
                saved = ops.lyrics_export({**args, "path": str(path), "expected_revision": store["revision"]})
                self.assertEqual(ops.store_get(args)["lyrics_path"], str(path))
                original = path.read_bytes()
                edited = ops.text_set({**args, "item_id": store["items"][0]["item_id"],
                                      "expected_revision": saved["revision"], "text": "Changed export"})
                request = {**args, "path": str(path), "expected_revision": edited["revision"]}
                confirm = ops.lyrics_export(request)
                self.assertTrue(confirm["exists"])
                self.assertEqual(path.read_bytes(), original)
                replaced = ops.lyrics_export({**request, "overwrite": True,
                                              "expected_sha256": confirm["path_sha256"]})
                self.assertEqual(Path(replaced["backup_path"]).read_bytes(), original)
                self.assertEqual(ops.lyrics_preview({**args, "path": str(path)})["changed"], 0)

    def test_invalid_service_names_do_not_create_workbook(self):
        for category in ("air", "land"):
            ops, args, snapshot = self.project(category, category)
            for name in ("", "   ", "bad/name", "CON", "name."):
                with self.subTest(category=category, name=name), self.assertRaisesRegex(
                        ProjectOpsError, "lyrics_preset_invalid_name"):
                    ops.lyrics_export({**args, "preset_name": name, "expected_revision": snapshot["revision"]})
            self.assertFalse((self.settings / "lyrics_presets").exists())

    def test_unavailable_directory_fails_without_fallback(self):
        self.settings.mkdir(parents=True, exist_ok=True)
        blocker = self.settings / "lyrics_presets"
        blocker.write_bytes(b"keep existing data")
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, snapshot = self.project(category, category)
                with self.assertRaisesRegex(ProjectOpsError, category + "_lyrics_write_failed"):
                    ops.lyrics_export({**args, "preset_name": "Cannot save", "expected_revision": snapshot["revision"]})
                self.assertEqual(blocker.read_bytes(), b"keep existing data")
                self.assertEqual(ops.store_get(args), snapshot)

    def test_failed_write_keeps_project_and_original_then_can_retry(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, snapshot = self.project(category, category)
                saved = ops.lyrics_export({**args, "preset_name": "Existing", "expected_revision": snapshot["revision"]})
                original = Path(saved["path"]).read_bytes()
                request = {**args, "preset_name": "New copy", "expected_revision": saved["revision"]}
                writer = ("voicepack_backend.air_voicepack._write_lyrics_workbook" if category == "air"
                          else "voicepack_backend.land_lyrics._write_workbook")
                before = ops.store_get(args)
                with patch(writer, side_effect=PermissionError("simulated write denial")):
                    with self.assertRaisesRegex(ProjectOpsError, category + "_lyrics_write_failed"):
                        ops.lyrics_export(request)
                self.assertEqual(ops.store_get(args), before)
                self.assertEqual(Path(saved["path"]).read_bytes(), original)
                self.assertEqual(len(ops.lyrics_presets(args)["presets"]), 1)
                retry = ops.lyrics_export(request)
                self.assertTrue(Path(retry["path"]).is_file())
                self.assertEqual(len(ops.lyrics_presets(args)["presets"]), 2)

    def test_raced_in_same_name_is_not_overwritten_at_publication(self):
        from voicepack_backend import air_voicepack, land_lyrics
        for category in ("air", "land"):
            with self.subTest(category=category):
                ops, args, snapshot = self.project(category, category)
                target = ops.presets.path({"preset_name": "Concurrent"}, category,
                                          args.get("language", ""))
                before = ops.store_get(args)
                if category == "land" and os.name == "nt":
                    hook = "voicepack_backend.land_lyrics.os.rename"
                    publish = os.rename
                else:
                    module = air_voicepack if category == "air" else land_lyrics
                    hook = module.__name__ + "._publish_new_lyrics"
                    publish = module._publish_new_lyrics

                def concurrent_publish(source, destination):
                    self.assertEqual(Path(destination), target)
                    target.write_bytes(b"concurrent writer owns this name")
                    return publish(source, destination)

                with patch(hook, side_effect=concurrent_publish):
                    with self.assertRaisesRegex(ProjectOpsError, "lyrics_preset_exists"):
                        ops.lyrics_export({**args, "preset_name": "Concurrent",
                                           "expected_revision": snapshot["revision"], "overwrite": True})
                self.assertEqual(target.read_bytes(), b"concurrent writer owns this name")
                self.assertEqual(ops.store_get(args), before)

    def test_names_and_redirects(self):
        presets = LyricsPresets(self.settings, None)
        for unsafe in ("", "   ", "../别处", "C:\\outside", "NUL", "文件:流", ".hidden", "name.", "bad/child", "~$临时"):
            with self.subTest(name=unsafe), self.assertRaisesRegex(ProjectOpsError, "lyrics_preset_invalid_name"):
                presets.path({"preset_name": unsafe}, "air", "en")
        with self.assertRaises(ProjectOpsError):
            presets.path({"preset_name": "A", "path": str(self.root / "other.xlsx")}, "land")
        folder = presets.path({"preset_name": "A"}, "land").parent
        outside = self.root / "external"
        outside.mkdir()
        foreign = outside / "workbook.xlsx"
        foreign.write_bytes(b"protected")
        alias_file = folder / "disguised.xlsx"
        os.link(foreign, alias_file)
        with self.assertRaises(ProjectOpsError):
            presets.path({"preset_name": "disguised"}, "land")
        alias_file.unlink()
        alias = folder / ".vocalis-lyrics-backups"
        if os.name == "nt":
            # Directory junction creation does not require symlink privilege.
            from _winapi import CreateJunction
            CreateJunction(str(outside), str(alias))
        else:
            alias.symlink_to(outside, target_is_directory=True)
        try:
            with self.assertRaises(ProjectOpsError):
                presets.path({"preset_name": "A"}, "land")
            self.assertEqual(foreign.read_bytes(), b"protected")
            self.assertEqual(list(outside.iterdir()), [foreign])
        finally:
            if os.name == "nt":
                alias.rmdir()
            else:
                alias.unlink()
