"""Original-XLSX import on isolated files and the existing QtCore job runner.

No widgets, slot parsing, models, audio or DSP execute. Permission denial is an
explicit copy-boundary fault; C++ metadata notification is checked statically.
"""
import copy
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication

from tests.test_service_project_wizard_contract import write_workbook
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_paths import project_descriptor_path, project_record
from voicepack_backend.project_relocation import resolve_project_path
from voicepack_backend.project_store import ProjectStore
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


_APP = QCoreApplication.instance() or QCoreApplication([])


class OverviewLyricsImportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="overview lyrics 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.store = ProjectStore(self.root / "index" / "recent.json", settings_store=self.settings)
        self.ops = ProjectOps(self.store)
        self.project, self.config = self.create_project("原项目")
        self.source = self.root / "用户资料" / "用户 原表.xlsx"
        write_workbook(self.source)
        self.source_bytes = self.source.read_bytes()
        self.events, self.event_threads = [], []
        self.main_thread = threading.get_ident()
        self.ops.bind_lyrics_events(self.receive)

    def create_project(self, name, category="land"):
        payload = {"name": name, "parent_dir": str(self.root / "projects"),
                   "category": category, "workflow": "gsv", "language": "zh",
                   "speakers": ["虚构说话人"], "layout_version": 2}
        if category == "land":
            payload["lyrics_mode"] = "later"
        result = self.ops.create(payload)
        return Path(result["path"]), result["config"]

    def receive(self, op, payload):
        self.events.append((op, copy.deepcopy(payload)))
        self.event_threads.append(threading.get_ident())

    def payload(self, **extra):
        return {"path": str(self.project), "project_id": self.config["project_id"],
                "source_path": str(self.source), **extra}

    def wait_until(self, predicate):
        deadline = time.monotonic() + 4
        while not predicate() and time.monotonic() < deadline:
            _APP.processEvents()
            time.sleep(.002)
        self.assertTrue(predicate(), "bounded QtCore fixture job did not finish")

    def wait_finished(self):
        self.wait_until(lambda: self.ops._lyrics_runner is not None
                        and not self.ops._lyrics_runner.running())
        return self.events[-1][1]

    def test_async_original_copy_updates_only_metadata_and_preserves_slot_record(self):
        record = project_record(self.project, "land_voicepack.json")
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_bytes(b'{"fixture_existing_slots":"unchanged"}')
        result = self.ops.start_lyrics_import(self.payload())
        self.assertEqual(result["status"], "started")
        self.assertTrue(self.ops._lyrics_runner.running())
        done = self.wait_finished()
        self.assertEqual(done["phase"], "done")
        self.assertTrue(done["metadata_updated"])
        current = self.store.load_project(self.project)
        self.assertEqual(current["lyrics"]["status"], "pending_parse")
        self.assertEqual(self.ops.opened["config"]["lyrics"], current["lyrics"])
        saved = resolve_project_path(self.project, current["lyrics"]["source_path"])
        self.assertEqual(saved.read_bytes(), self.source_bytes)
        self.assertEqual(self.source.read_bytes(), self.source_bytes)
        self.assertEqual(record.read_bytes(), b'{"fixture_existing_slots":"unchanged"}')
        self.assertEqual({op for op, _ in self.events}, {"project.lyrics.import.state"})
        self.assertEqual(set(self.event_threads), {self.main_thread})
        self.assertEqual({row[1]["project_id"] for row in self.events}, {self.config["project_id"]})

    def test_air_rejected_without_starting_copy(self):
        project, config = self.create_project("空战项目", "air")
        before = project_descriptor_path(project).read_bytes()
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.start_lyrics_import({"path": str(project), "project_id": config["project_id"],
                                          "source_path": str(self.source)})
        self.assertEqual(caught.exception.code, "bad_params")
        self.assertIsNone(self.ops._lyrics_runner)
        self.assertEqual(project_descriptor_path(project).read_bytes(), before)

    def test_copy_failure_preserves_original_descriptor_and_draft_state(self):
        before = project_descriptor_path(self.project).read_bytes()
        opened = copy.deepcopy(self.ops.opened)
        with patch("voicepack_backend.project_store.shutil.copy2", side_effect=PermissionError("fixture copy denied")):
            self.ops.start_lyrics_import(self.payload())
            failed = self.wait_finished()
        self.assertEqual(failed["phase"], "failed")
        self.assertEqual(failed["error_code"], "project_lyrics_import_failed")
        self.assertEqual(project_descriptor_path(self.project).read_bytes(), before)
        self.assertEqual(self.ops.opened, opened)
        self.assertEqual(self.source.read_bytes(), self.source_bytes)

    def test_old_project_or_missing_identity_is_rejected_before_job(self):
        for extra in ({"project_id": "other"}, {"project_id": ""}, {"path": str(self.root)}):
            with self.subTest(extra=extra), self.assertRaises(ProjectOpsError) as caught:
                self.ops.start_lyrics_import(self.payload(**extra))
            self.assertEqual(caught.exception.code, "project_invalid")
        self.assertIsNone(self.ops._lyrics_runner)

    def test_late_success_keeps_the_newly_opened_project_metadata_unchanged(self):
        other, other_config = self.create_project("另一项目")
        original_context = {"path": self.project, "config": copy.deepcopy(self.config)}
        self.ops.opened = original_context
        started, release = threading.Event(), threading.Event()
        import shutil
        copy2 = shutil.copy2

        def paused_copy(source, destination, *args, **kwargs):
            if Path(source) == self.source:
                started.set()
                if not release.wait(3):
                    raise RuntimeError("fixture copy was not released")
            return copy2(source, destination, *args, **kwargs)

        with patch("voicepack_backend.project_store.shutil.copy2", side_effect=paused_copy):
            self.ops.start_lyrics_import(self.payload())
            self.wait_until(started.is_set)
            with self.assertRaises(ProjectOpsError) as caught:
                self.ops.start_lyrics_import(self.payload())
            self.assertEqual(caught.exception.code, "project_busy")
            self.ops.opened = {"path": other, "config": other_config}
            release.set()
            done = self.wait_finished()
        self.assertEqual(done["phase"], "done")
        self.assertNotIn("metadata_updated", done)
        self.assertEqual(done["project_path"], str(self.project))
        self.assertEqual(self.ops.opened, {"path": other, "config": other_config})
        self.assertEqual(self.store.load_project(self.project)["lyrics"]["status"], "pending_parse")
        self.assertEqual(other_config["lyrics"]["status"], "pending_import")

    def test_project_dispatch_uses_existing_asynchronous_runner(self):
        from voicepack_service import service_main
        connection = SimpleNamespace(sent=[], send=lambda value: connection.sent.append(value))
        envelope = {"type": "req", "id": "fixture-import", "op": "project.lyrics.import",
                    "payload": self.payload()}
        with patch.object(service_main, "_project_ops", return_value=self.ops):
            service_main._dispatch_project(connection, SimpleNamespace(), envelope)
        reply = next(frame for frame in connection.sent if frame.get("id") == "fixture-import")
        self.assertTrue(reply["ok"])
        self.wait_until(lambda: not self.ops._lyrics_runner.running())
        done = [frame for frame in connection.sent if frame.get("op") == "project.lyrics.import.state"
                and frame.get("payload", {}).get("phase") == "done"]
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0]["payload"]["metadata_updated"])

    def test_existing_busy_gate_tracks_actual_import_and_uninitialized_state(self):
        from voicepack_service import service_main
        state = SimpleNamespace(project_ops=self.ops)
        self.assertFalse(service_main._service_busy(state))
        self.ops.start_lyrics_import(self.payload())
        self.assertTrue(service_main._service_busy(state))
        self.wait_finished()
        self.assertFalse(service_main._service_busy(state))

    def test_cpp_metadata_notification_and_ui_contract_static(self):
        root = Path(__file__).resolve().parents[1]
        source = (root / "frontend_cpp/app/service_client.cpp").read_text(encoding="utf-8")
        block = source.split("void ServiceClient::applyLyricsImportEvent", 1)[1].split(
            "void ServiceClient::openProject", 1)[0]
        self.assertIn("emit projectMetadataChanged();", block)
        self.assertNotIn("emit projectOpened();", block)
        self.assertIn("openedProjectId() != project_id || opened_path_ != path", block)
        qml = (root / "frontend_cpp/qml/ProjectWorkspacePage.qml").read_text(encoding="utf-8")
        lyrics = qml.split('objectName: "workspaceLyricsCard"', 1)[1]
        self.assertIn('objectName: "workspaceImportLandLyrics"', lyrics)
        self.assertIn('Shell.client.openedLyricsStatus === "pending_import"', lyrics)


if __name__ == "__main__":
    unittest.main()
