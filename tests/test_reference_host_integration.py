"""Reference cards use existing synthesis hosts and freeze/lock real requests.

GPU execution is intentionally disabled by the established isolated UI fixture.
"""
import copy
import time
import unittest
from unittest.mock import patch

from PySide6.QtCore import QThreadPool
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from tests import test_audio_workspace as fixtures
from voicepack_backend.reference_cards import ReferenceCardStore
from voicepack_ui.audio_workspace import AudioDraftStore, AudioWorkspace
from voicepack_ui.air_workspace import AudioPageRouter
from voicepack_ui.gsv_task_contract import TaskKind, TaskStatus
from voicepack_ui.synthesis_settings import SynthesisSettingsPanel


class ReferenceHostIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = fixtures.AudioWorkspaceTests.setUp
    models = fixtures.AudioWorkspaceTests.models
    reference = fixtures.AudioWorkspaceTests.reference
    workspace = fixtures.AudioWorkspaceTests.workspace
    fill = fixtures.AudioWorkspaceTests.fill
    window = fixtures.AudioWorkspaceTests.window

    def finish(self):
        fixtures.AudioWorkspaceTests.finish(self)
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()

    def wait(self, predicate, timeout=5):
        started = time.monotonic()
        while not predicate() and time.monotonic() - started < timeout:
            self.app.processEvents()
            QTest.qWait(5)
        self.assertTrue(predicate())

    def card(self, name="平静 · 测试", text="参考音频实际文本。", speaker=None):
        store = ReferenceCardStore(self.project, self.project_id, speaker or self.speakers[0])
        document = store.save_card(name=name, prompt_text=text, prompt_lang="all_zh",
            source_audio=self.reference(), expected_revision=store.load()["revision"], gsv_version="v4")
        return store, store.get(document["saved_card_id"])

    def panel(self, speaker=None):
        ui = SynthesisSettingsPanel(manager=self.manager)
        self.widgets.append(ui)
        ui.set_context(self.project, self.config, self.project_id, speaker or self.speakers[0], "v4")
        self.wait(lambda: not ui.reference_cards.busy)
        return ui

    def choose(self, ui, card):
        ui.reference_cards.reload()
        self.wait(lambda: not ui.reference_cards.busy)
        self.assertTrue(ui.reference_cards.select_card(card["id"]))
        self.wait(lambda: not ui.reference_cards.busy)
        self.assertEqual(ui.settings()["reference_card_selection"]["card_id"], card["id"])

    def test_card_applies_only_reference_trio_without_task_or_model_change(self):
        self.models()
        store, card = self.card()
        ui = self.panel()
        ui.parameters_editor.controls["speed_factor"].setValue(1.3)
        before = copy.deepcopy(ui.settings())
        self.choose(ui, card)
        after = ui.settings()
        for key in before.keys() - {"ref_audio_path", "prompt_text", "prompt_lang", "reference_card_selection"}:
            self.assertEqual(after[key], before[key], key)
        self.assertEqual(after["ref_audio_path"], str(store.resolve_audio(card)))
        self.assertEqual(after["prompt_text"], card["prompt_text"])
        self.assertFalse([r for r in self.manager.records() if r.request.kind == TaskKind.INFERENCE])

    def test_save_selected_card_can_immediately_build_air_request(self):
        self.models()
        _, card = self.card()
        ui = self.panel()
        self.choose(ui, card)
        self.assertTrue(ui.save_current())
        # Air generation saves the draft and builds its request in the same
        # call; a redundant asynchronous library reload must not block it.
        self.assertFalse(ui.reference_cards.busy)
        self.assertEqual(ui.reference_cards.ready_reason(), "")
        request = ui.request_for_items([{"item_id": "air.test", "text": "测试目标。"}])
        self.assertEqual(request.inputs["reference_card"]["id"], card["id"])
        self.assertEqual(request.parameters["prompt_text"], card["prompt_text"])
        self.assertFalse([r for r in self.manager.records() if r.request.kind == TaskKind.INFERENCE])

    def test_air_and_land_router_consume_the_same_speaker_card_library(self):
        self.models()
        store, card = self.card()
        router = AudioPageRouter(manager=self.manager)
        self.widgets.append(router)
        router.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        self.wait(lambda: not router.air.settings_panel.reference_cards.busy)
        self.choose(router.air.settings_panel, card)
        router.show_free()
        self.wait(lambda: not router.free.reference_cards.busy)
        self.assertEqual(router.free.reference_cards.selection()["card_id"], card["id"])
        # Exercise the existing land routing branch with the same immutable
        # project/speaker identity; this does not rewrite project.json.
        router.set_context(self.project, dict(self.config, category="land"),
                           self.project_id, self.speakers[0], "v4")
        self.wait(lambda: not router.free.reference_cards.busy)
        self.assertIs(router.pages.currentWidget(), router.free)
        self.assertEqual(router.free.reference_cards.cards[0]["id"], card["id"])
        self.assertEqual(router.free.settings()["ref_audio_path"], str(store.resolve_audio(card)))
        self.assertEqual(router.free.settings()["prompt_text"], card["prompt_text"])

    def test_shared_hosts_reopen_selection_and_do_not_overwrite_manual_edits(self):
        self.models()
        store, card = self.card()
        panel = self.panel()
        self.choose(panel, card)
        panel.prompt_edit.setPlainText("人工修改，只影响当前设置。")
        self.assertTrue(panel.reference_cards.selection()["modified"])
        self.assertEqual(store.get(card["id"])["prompt_text"], card["prompt_text"])
        self.assertTrue(panel.save_current())
        full = self.workspace()
        self.wait(lambda: not full.reference_cards.busy)
        self.assertEqual(full.reference_cards.selection()["card_id"], card["id"])
        self.assertEqual(full.prompt_edit.toPlainText(), "人工修改，只影响当前设置。")
        self.assertTrue(full.reference_cards.selection()["modified"])
        self.assertEqual(full.reference_cards.cards[0]["id"], card["id"])
        settings, _ = AudioDraftStore(self.project, self.project_id, self.speakers[0]).load()
        self.assertFalse(settings["ref_audio_path"].startswith(".."))

    def test_library_isolated_after_speaker_switch_and_version_profile_restore(self):
        self.models()
        _, card = self.card()
        ui = self.panel()
        self.choose(ui, card)
        ui.set_context(self.project, self.config, self.project_id, self.speakers[1], "v4")
        self.wait(lambda: not ui.reference_cards.busy)
        self.assertEqual(ui.reference_cards.cards, [])
        self.assertEqual(ui.reference_cards.selection(), {})
        ui.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
        self.wait(lambda: not ui.reference_cards.busy)
        self.assertEqual(ui.reference_cards.selection()["card_id"], card["id"])

    def test_project_task_locks_hidden_hosts_other_speaker_and_terminal_unlocks(self):
        self.models()
        _, card = self.card()
        ui = self.workspace()
        self.wait(lambda: not ui.reference_cards.busy)
        self.choose(ui, card)
        self.fill(ui)
        self.choose(ui, card)
        request = ui.request()
        other = self.panel(self.speakers[1])
        task_id = self.manager.submit(request)
        record = self.manager.get(task_id)
        for status in (TaskStatus.QUEUED, TaskStatus.PREFLIGHTING, TaskStatus.RUNNING, TaskStatus.CANCELLING):
            record.status = status
            self.manager.record_changed.emit(task_id)
            for host in (ui, other):
                self.assertFalse(host.reference_edit.isEnabled())
                self.assertFalse(host.reference_browse.isEnabled())
                self.assertFalse(host.prompt_edit.isEnabled())
                self.assertFalse(host.prompt_language.isEnabled())
                self.assertFalse(host.parameters_editor.aux_edit.isEnabled())
                self.assertFalse(host.version_combo.isEnabled())
                original = host.settings()
                original_version = host._current_version
                host.version_combo.setCurrentIndex(host.version_combo.findData("v2ProPlus"))
                self.assertEqual(host._current_version, original_version)
                self.assertEqual(host.settings()["ref_audio_path"], original["ref_audio_path"])
                self.assertEqual(host.settings()["prompt_text"], original["prompt_text"])
            self.assertFalse(ui.reference_cards.select_card(card["id"]))
        for status in (TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.SUCCEEDED):
            record.status = status
            self.manager.record_changed.emit(task_id)
            self.assertTrue(ui.reference_edit.isEnabled())
            self.assertTrue(other.prompt_edit.isEnabled())
            self.assertTrue(ui.version_combo.isEnabled())

    def test_request_records_actual_modified_reference_and_immutable_card_source(self):
        self.models()
        store, card = self.card()
        ui = self.workspace()
        self.wait(lambda: not ui.reference_cards.busy)
        self.choose(ui, card)
        ui.text_edit.setPlainText("独立的目标文本。")
        ui.prompt_edit.setPlainText("改变后的实际参考文本。")
        request = ui.request()
        self.assertTrue(request.inputs["reference_card"]["deviated"])
        identifier = self.manager.submit(request)
        frozen = self.manager.get(identifier).request
        ui.prompt_edit.setPlainText("模拟程序外修改，不能改写任务。")
        self.assertEqual(frozen.parameters["prompt_text"], "改变后的实际参考文本。")
        self.assertEqual(frozen.inputs["reference_card"]["prompt_text"], card["prompt_text"])
        self.assertNotEqual(frozen.inputs["ref_audio_path"], str(store.resolve_audio(card)))
        self.manager.cancel(identifier)

    def test_removed_selected_card_keeps_reference_and_original_text(self):
        self.models()
        store, card = self.card()
        ui = self.panel()
        self.choose(ui, card)
        before = ui.settings()
        store.remove_card(card["id"], expected_revision=store.load()["revision"])
        ui.reference_cards.reload()
        self.wait(lambda: not ui.reference_cards.busy)
        self.assertEqual(ui.settings()["reference_card_selection"], {})
        self.assertEqual(ui.settings()["ref_audio_path"], before["ref_audio_path"])
        self.assertEqual(ui.settings()["prompt_text"], before["prompt_text"])
        self.assertTrue(store.resolve_audio(card).is_file())

    def test_optional_training_entry_is_available_without_training_or_generation(self):
        window = self.window()
        self.assertTrue(window.training.reference_cards_action.isEnabled())
        window.training.reference_cards_action.click()
        dialog = window.training._reference_managers[-1]
        self.wait(lambda: not dialog.busy)
        self.assertFalse([r for r in self.manager.records() if r.request.kind == TaskKind.INFERENCE])
        self.assertTrue(dialog.close())
        self.assertTrue(window.training.confirm_close())


if __name__ == "__main__":
    unittest.main()
