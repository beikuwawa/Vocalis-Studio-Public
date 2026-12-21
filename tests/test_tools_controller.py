"""Audio-only controller wiring: real isolated records/Qt, fake model/audio jobs.

These tests do not run GSV, FFmpeg or claim native listening verification.
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from tests.test_land_controller import (_Coordinator, _Exporter, _ExportSettings,
    _Manager, _Settings)
from tests.test_land_workspace import _Player
from voicepack_backend.air_voicepack import ensure_air_language, load_air_store
from voicepack_ui.land_controller import LandWorkspaceController
from voicepack_ui.land_workspace import LandVoicepackWorkspace
from voicepack_ui.project_store import ProjectDraft, ProjectStore, ToolProjectDraft
from voicepack_ui.tools_controller import ToolsWorkspaceController
from voicepack_ui.tools_workbench import ToolsWorkbench


class ToolsControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="tools controller 中文 ")
        self.parent = Path(self.temporary.name)
        self.store = ProjectStore(self.parent / "recent.json")
        self.project = self.store.create_tool_project(ToolProjectDraft(category="air",
            name="空战工具", parent_dir=self.parent, language="zh"))
        self.config = self.store.load_project(self.project)
        self.manager, self.exporter = _Manager(), _Exporter()
        self.coordinator = _Coordinator()
        self.views, self.controllers = [], []
        self.coordinator_patch = patch("voicepack_ui.land_controller.get_land_coordinator",
            return_value=self.coordinator)
        self.coordinator_patch.start()
        self.view = ToolsWorkbench(player=_Player())
        self.views.append(self.view)
        owner = self.config["speakers"][0]["id"]
        self.view.set_context(self.project, self.config, self.config["project_id"], owner)
        self.controller = ToolsWorkspaceController(self.view, self.manager, exporter=self.exporter)
        self.controllers.append(self.controller)

    def wait_for(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)  # Let Python QRunnables acquire the GIL.
        self.app.processEvents()
        self.assertTrue(predicate(), "controller work did not reach the expected state")

    def drain(self, controller=None):
        controller = controller or self.controller
        self.wait_for(lambda: not controller._jobs)

    def begin(self):
        self.controller.set_context(self.project, self.config, self.config["project_id"],
            self.config["speakers"][0]["id"])

    def tearDown(self):
        for controller in self.controllers:
            self.drain(controller)
            controller._failed_texts.clear()
            controller._write_errors.clear()
            self.assertTrue(controller.shutdown())
        for view in self.views:
            view.close()
            view.deleteLater()
        self.app.processEvents()
        self.coordinator_patch.stop()
        self.temporary.cleanup()

    def test_switch_during_first_load_queues_current_scope_and_discards_old_callback(self):
        entered, release = threading.Event(), threading.Event()
        calls, displays = [], []
        original_set_store = self.view.set_store

        def shown(value):
            displays.append((self.controller.language, len(value.get("items", {}))))
            original_set_store(value)

        def delayed(project, language, project_id):
            calls.append(language)
            if language == "zh":
                entered.set()
                if not release.wait(5):
                    raise AssertionError("test release timed out")
            return ensure_air_language(project, language, project_id)

        self.view.set_store = shown
        with patch("voicepack_ui.tools_controller.ensure_air_language", side_effect=delayed):
            try:
                self.begin()
                self.wait_for(entered.is_set)
                self.view.language.setCurrentIndex(self.view.language.findData("jp"))
                # An old in-flight load cannot suppress the current language load.
                self.assertEqual("jp", self.controller.language)
                self.assertEqual(2, len(self.controller._jobs))
                current_jobs = len(self.controller._jobs)
                self.controller.reload_table()
                self.assertEqual(current_jobs, len(self.controller._jobs))
            finally:
                release.set()
            self.drain()

        self.assertEqual(["zh", "jp"], calls)
        self.assertEqual([("jp", 0), ("jp", 65)], displays)
        self.assertEqual(65, len(self.controller.store["items"]))
        self.assertEqual(65, len(self.view.model.items))
        self.assertTrue(all(row["text"] == "" for row in self.controller.store["items"].values()))
        self.assertEqual([], self.manager.requests)
        self.assertEqual([], self.exporter.prepares)
        self.assertEqual([], self.exporter.adoptions)

    def test_air_failed_draft_retry_uses_air_store_and_preserves_other_language(self):
        self.begin()
        self.drain()
        self.view.language.setCurrentIndex(self.view.language.findData("jp"))
        self.drain()
        identity = self.controller.store["order"][0]
        with patch("voicepack_ui.tools_controller.update_air_text", side_effect=OSError("模拟写入失败")):
            self.controller.edit_text(identity, "手元に残す日本語")
            self.drain()
        self.assertEqual({identity: "手元に残す日本語"}, self.controller._failed_texts)
        self.assertEqual("", load_air_store(self.project)["languages"]["jp"]["items"][identity]["text"])

        with patch.object(self.controller, "_confirm", return_value=True), patch(
                "voicepack_ui.land_controller.load_land_store", side_effect=AssertionError("air must not read land")):
            self.controller.retry_texts()
            self.drain()

        result = load_air_store(self.project)["languages"]
        self.assertEqual("手元に残す日本語", result["jp"]["items"][identity]["text"])
        self.assertEqual("", result["zh"]["items"][identity]["text"])
        self.assertEqual({}, self.controller._failed_texts)
        self.assertEqual({}, self.controller._write_errors)
        self.assertEqual([], self.manager.requests)
        self.assertEqual([], self.exporter.prepares)

    def test_tools_direct_and_hidden_generation_signal_never_submit_model_task(self):
        self.begin()
        self.drain()
        identity = self.controller.store["order"][0]
        self.controller.generate(identity)
        self.view.generate_requested.emit(identity)
        self.assertEqual([], self.manager.requests)
        self.assertIn("不生成语音", self.view.task_status.text())
        self.assertEqual([], self.exporter.prepares)

    def test_normal_gsv_controller_single_generation_is_unchanged(self):
        project = self.store.create_project(ProjectDraft(category="land", name="普通制作",
            parent_dir=self.parent, language="zh", speakers=["原说话人"], lyrics_mode="later"))
        config = self.store.load_project(project)
        owner = config["speakers"][0]["id"]
        with patch("voicepack_ui.land_workspace.SynthesisSettingsPanel", _Settings), patch(
                "voicepack_ui.land_workspace.ExportSettingsPanel", _ExportSettings), patch(
                "voicepack_ui.land_workspace.AudioPlayer", _Player):
            view = LandVoicepackWorkspace(manager=self.manager)
        self.views.append(view)
        view.set_context(project, config, config["project_id"], owner)
        controller = LandWorkspaceController(view, self.manager, exporter=self.exporter,
            coordinator=self.coordinator)
        self.controllers.append(controller)
        controller.set_context(project, config, config["project_id"], owner)
        self.drain(controller)
        identity = controller.store["order"][0]
        controller.edit_text(identity, "普通项目仍可生成")
        self.drain(controller)
        controller.generate(identity)
        self.assertEqual(1, len(self.manager.requests))
        request = self.manager.requests[0]
        self.assertEqual(config["project_id"], request.project_id)
        self.assertEqual("普通项目仍可生成", request.parameters["items"][0]["text"])
        self.assertEqual([identity], [row["item_id"] for row in request.parameters["land_context"]["items"]])


if __name__ == "__main__":
    unittest.main()
