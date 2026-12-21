"""Focused service creation tests using isolated, real project files.

The only injected failure is a denied source-copy operation; creation and rollback
still run through the real ProjectStore. No GUI or model services are started.
"""
from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_relocation import resolve_project_path
from voicepack_backend.project_paths import project_descriptor_path
from voicepack_backend.project_store import ProjectStore
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


def write_workbook(path: Path) -> None:
    """Small valid XLSX fixture; the wizard preserves it without parsing rows."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", '''<?xml version="1.0"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
</Types>''')
        archive.writestr("_rels/.rels", '''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>''')
        archive.writestr("xl/workbook.xml", '''<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
<sheets><sheet name="用户原表" sheetId="1" r:id="rId1"/></sheets></workbook>''')
        archive.writestr("xl/_rels/workbook.xml.rels", '''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>
</Relationships>''')
        archive.writestr("xl/worksheets/sheet1.xml", '''<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">
<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>保留原表，不在向导解析</t></is></c></row></sheetData></worksheet>''')


class ProjectWizardContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="project_wizard_contract_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.parent = self.root / "中文 项目父目录"
        self.source = self.root / "用户素材" / "用户 台词.xlsx"
        write_workbook(self.source)
        self.settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.store = ProjectStore(self.root / "index" / "recent.json", settings_store=self.settings)
        self.ops = ProjectOps(self.store)

    def payload(self, **updates):
        result = {"name": "陆战 测试", "category": "land", "workflow": "gsv",
                  "parent_dir": str(self.parent), "language": "自定义语种",
                  "speakers": ["甲,乙", "第二位"], "lyrics_mode": "file",
                  "lyrics_source": str(self.source), "layout_version": 2}
        result.update(updates)
        return result

    def assert_no_created_project(self):
        self.assertFalse(self.parent.exists() and any(self.parent.iterdir()),
                         "failed creation must not leave a project or staging directory")

    def filesystem_snapshot(self):
        # These fixtures contain only small, isolated test files, never user data.
        return {path.relative_to(self.root).as_posix():
                ("dir" if path.is_dir() else path.read_bytes())
                for path in self.root.rglob("*")}

    def test_selected_cover_crop_is_persisted_at_sixteen_by_ten(self):
        from PySide6.QtGui import QColor, QImage, QPainter

        source = self.root / "cover.png"
        image = QImage(400, 200, QImage.Format.Format_RGB32)
        image.fill(QColor("red"))
        painter = QPainter(image)
        painter.fillRect(200, 0, 200, 200, QColor("blue"))
        painter.end()
        self.assertTrue(image.save(str(source)))
        result = self.ops.create(self.payload(cover={
            "source_path": str(source), "crop": {"x": 1, "y": 0.5, "zoom": 2},
        }))
        cover = Path(result["cover_path"])
        self.assertEqual(cover.parent, Path(result["path"]) / "info")
        saved = QImage(str(cover))
        self.assertEqual(saved.width() * 10, saved.height() * 16)
        self.assertEqual(saved.pixelColor(saved.width() // 2, saved.height() // 2), QColor("blue"))
        self.assertEqual(self.ops.open(result["path"])["cover_path"], str(cover))
        self.assertEqual(QImage(str(source)).size(), image.size())

    def test_invalid_cover_crop_leaves_no_project(self):
        from PySide6.QtGui import QColor, QImage

        source = self.root / "cover.png"
        image = QImage(320, 200, QImage.Format.Format_RGB32)
        image.fill(QColor("blue"))
        self.assertTrue(image.save(str(source)))
        with self.assertRaises(ProjectOpsError) as raised:
            self.ops.create(self.payload(cover={
                "source_path": str(source), "crop": {"x": -1, "y": 0.5, "zoom": 2},
            }))
        self.assertEqual(raised.exception.code, "project_cover_invalid")
        self.assert_no_created_project()

    def test_name_step_validates_without_creating_directories(self):
        before = self.filesystem_snapshot()
        self.assertEqual(self.ops.validate_draft_step({"step": "name", "name": "新 项目",
                         "parent_dir": str(self.parent)}), {"step": "name", "valid": True})
        self.assertEqual(self.filesystem_snapshot(), before)
        self.assertFalse(self.parent.exists())
        self.assertIsNone(self.ops.opened)

    def test_name_step_rejects_illegal_name_or_existing_conflict_read_only(self):
        existing = self.parent / "已有项目"
        existing.mkdir(parents=True)
        (existing / "保留.txt").write_text("existing bytes", encoding="utf-8")
        before = self.filesystem_snapshot()
        for name in ("Bad?Name", "已有项目"):
            with self.subTest(name=name):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.validate_draft_step({"step": "name", "name": name,
                                                 "parent_dir": str(self.parent)})
                self.assertEqual(raised.exception.code, "project_create_failed")
                self.assertTrue(raised.exception.params.get("detail"))
                self.assertEqual(self.filesystem_snapshot(), before)

    def test_name_step_rejects_relative_parent_or_wrong_shape(self):
        before = self.filesystem_snapshot()
        for payload, field in (({"name": "Test", "parent_dir": "relative"}, "parent_dir"),
                               ({"name": "Test", "parent_dir": None}, "parent_dir"),
                               ({"name": 7, "parent_dir": str(self.parent)}, "name")):
            with self.subTest(field=field, payload=payload):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.validate_draft_step({"step": "name", **payload})
                self.assertEqual(raised.exception.code, "bad_params")
                self.assertEqual(raised.exception.params, {"field": field})
        self.assertEqual(self.filesystem_snapshot(), before)

    def test_lyrics_step_valid_workbook_and_later_are_read_only(self):
        before = self.filesystem_snapshot()
        for mode in ("file", "later"):
            payload = {"step": "lyrics", "workflow": "gsv", "category": "land", "lyrics_mode": mode}
            if mode == "file":
                payload["lyrics_source"] = str(self.source)
            with self.subTest(mode=mode):
                self.assertEqual(self.ops.validate_draft_step(payload), {"step": "lyrics", "valid": True})
                self.assertEqual(self.filesystem_snapshot(), before)
                self.assertIsNone(self.ops.opened)

    def test_lyrics_step_invalid_sources_are_read_only(self):
        broken = self.root / "破损.xlsx"
        broken.write_bytes(b"broken XLSX")
        wrong_suffix = self.root / "原表.txt"
        wrong_suffix.write_bytes(self.source.read_bytes())
        before = self.filesystem_snapshot()
        for source in (broken, wrong_suffix, self.root / "missing.xlsx"):
            with self.subTest(source=source.name):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.validate_draft_step({"step": "lyrics", "workflow": "gsv", "category": "land",
                        "lyrics_mode": "file", "lyrics_source": str(source)})
                self.assertEqual(raised.exception.code, "project_create_failed")
                self.assertEqual(self.filesystem_snapshot(), before)

    def test_draft_step_rejects_unknown_step_or_inapplicable_lyrics(self):
        before = self.filesystem_snapshot()
        cases = (({"step": "other"}, "step"),
                 ({"step": "lyrics", "workflow": "tools", "category": "land", "lyrics_mode": "file"}, "workflow"),
                 ({"step": "lyrics", "workflow": "gsv", "category": "air", "lyrics_mode": "file"}, "category"),
                 ({"step": "lyrics", "workflow": "gsv", "category": "land", "lyrics_mode": ""}, "lyrics_mode"),
                 ({"step": "lyrics", "workflow": "gsv", "category": "land", "lyrics_mode": "later",
                   "lyrics_source": str(self.root / "missing.xlsx")}, "lyrics_source"))
        for payload, field in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.validate_draft_step(payload)
                self.assertEqual(raised.exception.code, "bad_params")
                self.assertEqual(raised.exception.params, {"field": field})
        self.assertEqual(self.filesystem_snapshot(), before)

    def test_validate_step_rpc_dispatch_returns_real_validation_reply(self):
        from voicepack_service.service_main import _dispatch_project

        messages = []
        conn = SimpleNamespace(send=messages.append)
        state = SimpleNamespace(project_ops=self.ops)
        before = self.filesystem_snapshot()
        for step in ("name", "other"):
            _dispatch_project(conn, state, {"kind": "req", "id": len(messages) + 1,
                "op": "project.draft.validate_step", "payload": {
                    "step": step, "name": "新项目", "parent_dir": str(self.parent)}})
        self.assertTrue(messages[0]["ok"])
        self.assertEqual(messages[0]["payload"], {"step": "name", "valid": True})
        self.assertFalse(messages[1]["ok"])
        self.assertEqual(messages[1]["payload"]["code"], "bad_params")
        self.assertEqual(messages[1]["payload"]["params"], {"field": "step"})
        self.assertEqual(self.filesystem_snapshot(), before)

    def test_land_file_uses_existing_transaction_and_preserves_source(self):
        original = self.source.read_bytes()
        response = self.ops.create(self.payload())
        project = Path(response["path"])
        config = self.store.load_project(project)
        self.assertTrue(response["recent_recorded"])
        self.assertEqual(config["lyrics"]["status"], "pending_parse")
        self.assertEqual(config["lyrics"]["original_filename"], self.source.name)
        copied = resolve_project_path(project, config["lyrics"]["source_path"])
        self.assertNotEqual(copied, self.source)
        self.assertEqual(copied.read_bytes(), original)
        self.assertEqual(self.source.read_bytes(), original)
        self.assertTrue(project_descriptor_path(project).is_file())
        self.assertEqual(config["language"], "自定义语种")
        self.assertFalse(list(self.parent.glob(".voicepack-creating-*")))

    def test_speaker_array_preserves_commas_and_independent_names(self):
        response = self.ops.create(self.payload())
        self.assertEqual([row["name"] for row in response["config"]["speakers"]],
                         ["甲,乙", "第二位"])
        self.assertEqual(len({row["id"] for row in response["config"]["speakers"]}), 2)

    def test_invalid_missing_and_non_xlsx_fail_without_partial_project(self):
        broken = self.root / "破损.xlsx"
        broken.write_bytes(b"not an XLSX")
        other = self.root / "not-xlsx.txt"
        other.write_bytes(self.source.read_bytes())
        for source in (self.root / "missing.xlsx", broken, other):
            with self.subTest(source=source.name):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.create(self.payload(lyrics_source=str(source)))
                self.assertEqual(raised.exception.code, "project_create_failed")
                self.assert_no_created_project()

    def test_file_requires_absolute_nonempty_string(self):
        for value in (None, "", "relative.xlsx", 42):
            with self.subTest(value=value):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.create(self.payload(lyrics_source=value))
                self.assertEqual(raised.exception.code, "bad_params")
                self.assertEqual(raised.exception.params, {"field": "lyrics_source"})
                self.assert_no_created_project()

    def test_tools_and_air_reject_file_mode_before_source_inspection(self):
        for workflow, category in (("tools", "land"), ("tools", "air"), ("gsv", "air")):
            with self.subTest(workflow=workflow, category=category):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.create(self.payload(workflow=workflow, category=category,
                                                 lyrics_source=str(self.root / "does-not-exist.xlsx")))
                self.assertEqual(raised.exception.code, "bad_params")
                self.assertEqual(raised.exception.params, {"field": "lyrics_mode"})
                self.assert_no_created_project()

    def test_non_file_mode_rejects_unexpected_source(self):
        with self.assertRaises(ProjectOpsError) as raised:
            self.ops.create(self.payload(workflow="tools", lyrics_mode="later"))
        self.assertEqual(raised.exception.code, "bad_params")
        self.assertEqual(raised.exception.params, {"field": "lyrics_source"})
        self.assert_no_created_project()

    def test_unknown_workflow_or_category_rejected(self):
        for field, value in (("workflow", "other"), ("category", "sea")):
            with self.subTest(field=field):
                with self.assertRaises(ProjectOpsError) as raised:
                    self.ops.create(self.payload(**{field: value}))
                self.assertEqual(raised.exception.code, "bad_params")
                self.assertEqual(raised.exception.params, {"field": field})
                self.assert_no_created_project()

    def test_empty_and_later_legacy_modes_still_work(self):
        cases = (("gsv", "air", ""), ("gsv", "air", "later"),
                 ("tools", "air", ""), ("tools", "land", "later"),
                 ("gsv", "land", "later"))
        for index, (workflow, category, mode) in enumerate(cases):
            with self.subTest(workflow=workflow, category=category, mode=mode):
                response = self.ops.create(self.payload(name=f"旧请求 {index}", workflow=workflow,
                    category=category, lyrics_mode=mode, lyrics_source=None))
                config = response["config"]
                self.assertEqual(config["category"], category)
                if workflow == "tools":
                    self.assertEqual(config["lyrics"], {"status": "tool_slots"})
                    self.assertEqual(len(config["speakers"]), 1)
                    self.assertEqual(config["speakers"][0]["role"], "tool_audio_owner")
                elif category == "land":
                    self.assertEqual(config["lyrics"]["status"], "pending_import")
                else:
                    self.assertEqual(config["lyrics"], {"status": "builtin_pending"})

    def test_duplicate_creation_keeps_existing_bytes(self):
        response = self.ops.create(self.payload())
        project = Path(response["path"])
        descriptor = project_descriptor_path(project)
        before = descriptor.read_bytes()
        copied = resolve_project_path(project, response["config"]["lyrics"]["source_path"])
        before_workbook = copied.read_bytes()
        with self.assertRaises(ProjectOpsError) as raised:
            self.ops.create(self.payload())
        self.assertEqual(raised.exception.code, "project_create_failed")
        self.assertEqual(descriptor.read_bytes(), before)
        self.assertEqual(copied.read_bytes(), before_workbook)
        self.assertEqual(self.store.load_project(project)["project_id"], response["config"]["project_id"])
        self.assertFalse(list(self.parent.glob(".voicepack-creating-*")))

    def test_copy_failure_rolls_back_real_staging(self):
        original = self.source.read_bytes()
        with mock.patch("voicepack_backend.project_store.shutil.copy2",
                        side_effect=PermissionError("injected source-copy denial")):
            with self.assertRaises(ProjectOpsError) as raised:
                self.ops.create(self.payload())
        self.assertEqual(raised.exception.code, "project_create_failed")
        self.assert_no_created_project()
        self.assertEqual(self.source.read_bytes(), original)
        self.assertFalse((self.root / "index" / "recent.json").exists())


if __name__ == "__main__":
    unittest.main()
