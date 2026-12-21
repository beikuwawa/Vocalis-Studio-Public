"""Model scope/archived drafts/UI policy checks; no real GSV or GPU access."""

import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from tests import test_audio_workspace as fixtures
from voicepack_backend.configuration import VERSIONS, config_template, training_entry
from voicepack_backend.version_policy import (
    SUPPORTED_VERSIONS, RETIRED_VERSIONS, require_supported_version,
)
from voicepack_ui.audio_workspace import AudioDraftStore, AudioWorkspace, load_models, request_parameters
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest
from voicepack_ui.synthesis_settings import SynthesisSettingsPanel
from voicepack_ui.training_drafts import TrainingDraftStore, default_profile


class LightweightVersionPolicyTests(unittest.TestCase):
    def test_retained_architectures_keep_real_training_entries(self):
        self.assertEqual(VERSIONS, ("v2ProPlus", "v4", "v5dev", "v5turbo"))
        for version in VERSIONS:
            with self.subTest(version=version):
                sovits = "s2_train.py" if version == "v2ProPlus" else "s2_train_v3_lora.py"
                self.assertEqual(training_entry(version, "sovits_train"), "GPT_SoVITS/" + sovits)
                self.assertEqual(training_entry(version, "gpt_train"), "GPT_SoVITS/s1_train.py")
                self.assertEqual(config_template(version, "gpt_train"), "GPT_SoVITS/configs/s1longer-v2.yaml")
        self.assertEqual(config_template("v2ProPlus", "sovits_train"), "GPT_SoVITS/configs/s2v2ProPlus.json")

    def test_retired_execution_is_rejected_but_historical_requests_deserialize(self):
        for version in RETIRED_VERSIONS:
            with self.subTest(version=version):
                for call in (lambda: require_supported_version(version),
                             lambda: training_entry(version, "gpt_train"),
                             lambda: config_template(version, "sovits_train"),
                             lambda: request_parameters({}, version)):
                    with self.assertRaisesRegex(ValueError, "历史"):
                        call()
                old = TaskRequest(TaskKind.INFERENCE, "archive", Path("."),
                    "speaker", version, {}, {"text": "保留历史"})
                self.assertEqual(TaskRequest.from_dict(old.to_dict()).gsv_version, version)

    def test_shared_v2pro_directory_and_s1v3_remain_named_as_upstream(self):
        profile = default_profile("v2ProPlus")
        self.assertEqual(profile["pretrained_g"], "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth")
        self.assertEqual(profile["pretrained_d"], "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth")
        self.assertEqual(profile["pretrained_gpt"], "GPT_SoVITS/pretrained_models/s1v3.ckpt")


class LightweightVersionUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    setUp = fixtures.AudioWorkspaceTests.setUp
    finish = fixtures.AudioWorkspaceTests.finish
    models = fixtures.AudioWorkspaceTests.models

    def save_historical_audio_draft(self, version):
        store = AudioDraftStore(self.project, self.project_id, self.speakers[0])
        settings, revision = store.load()
        settings.update(synthesis_version=version, text="旧用户台词", prompt_text="旧用户参考")
        store.save(settings, revision)
        return store

    def test_new_training_document_defaults_to_retained_pro_plus(self):
        document = TrainingDraftStore(self.project, self.config).load()
        for speaker in document["speakers"].values():
            self.assertEqual(speaker["selected_version"], "v2ProPlus")

    def test_archived_training_profiles_load_without_touching_bytes(self):
        store = TrainingDraftStore(self.project, self.config)
        document = store.load()
        row = document["speakers"][self.speakers[0]]
        row["selected_version"] = "v2Pro"
        row["profiles"] = {version: default_profile(version) for version in RETIRED_VERSIONS}
        row["profiles"]["v3"]["pretrained_g"] = str(Path("D:/私人模型/保留.pth"))
        store.save(document)
        original = store.path.read_bytes()
        actual = store.load()["speakers"][self.speakers[0]]
        self.assertEqual(actual, row)
        self.assertEqual(store.path.read_bytes(), original)

    def test_new_audio_and_air_settings_offer_exactly_four_versions(self):
        for factory in (AudioWorkspace, SynthesisSettingsPanel):
            with self.subTest(factory=factory.__name__):
                ui = factory(manager=self.manager)
                self.widgets.append(ui)
                ui.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
                self.assertEqual(tuple(ui.version_combo.itemData(i) for i in range(ui.version_combo.count())),
                    SUPPORTED_VERSIONS)

    def test_retired_audio_selection_is_visible_not_silently_replaced_or_applied(self):
        store = self.save_historical_audio_draft("v2Pro")
        original = store.path.read_bytes()
        for factory in (AudioWorkspace, SynthesisSettingsPanel):
            with self.subTest(factory=factory.__name__):
                ui = factory(manager=self.manager)
                self.widgets.append(ui)
                ui.set_context(self.project, self.config, self.project_id, self.speakers[0], "v4")
                self.assertEqual(ui._current_version, "v2Pro")
                index = ui.version_combo.findData("v2Pro")
                self.assertEqual(ui.version_combo.currentIndex(), index)
                self.assertFalse(ui.version_combo.model().item(index).isEnabled())
                self.assertIn("已从轻量组件移除", ui.version_combo.toolTip())
                with self.assertRaisesRegex(ValueError, "已从轻量组件移除"):
                    ui.reference_request()
                self.assertEqual(store.path.read_bytes(), original)
                ui.version_combo.setCurrentIndex(ui.version_combo.findData("v4"))
                self.assertEqual(ui._current_version, "v4")
                self.assertEqual(ui.version_combo.findData("v2Pro"), -1)
                ui.version_combo.setCurrentIndex(-1)
                self.assertEqual(ui._current_version, "v4")
                self.assertEqual(ui.version_combo.currentData(), "v4")

    def test_retired_completed_model_registry_is_readable_not_deleted(self):
        records = self.models()
        model_root = self.project / "speakers" / self.speakers[0] / "models"
        (model_root / "v4").rename(model_root / "v2Pro")
        for row in records:
            row["gsv_version"] = "v2Pro"
            row["path"] = str(model_root / "v2Pro" / row["task_id"] / "exports" / Path(row["path"]).name)
            directory = Path(row["path"]).parent.parent
            run_path = directory / "run.json"
            state_path = self.project / "speakers" / self.speakers[0] / "tasks" / row["task_id"] / "state.json"
            for path in (run_path, state_path):
                data = json.loads(path.read_text(encoding="utf-8"))
                data["request"]["gsv_version"] = "v2Pro"
                if path == run_path:
                    data["exports"] = [row["path"]]
                fixtures._atomic_json_write(path, data)
        fixtures._atomic_json_write(model_root / "index.json", {"schema_version": 1, "records": records})
        original = {Path(row["path"]): Path(row["path"]).read_bytes() for row in records}
        choices, reason = load_models(self.project, self.project_id, self.speakers[0])
        self.assertEqual(len(choices), 2)
        self.assertIn("仅保留历史查看", reason)
        self.assertTrue(all(row["gsv_version"] == "v2Pro" for row in choices))
        for path, content in original.items():
            self.assertEqual(path.read_bytes(), content)

    def test_training_history_remains_visible_but_cannot_be_restarted(self):
        store = TrainingDraftStore(self.project, self.config)
        document = store.load()
        document["speakers"][self.speakers[0]]["selected_version"] = "v3"
        store.save(document)
        from voicepack_ui.project_workspace import ProjectWorkspaceWindow
        window = ProjectWorkspaceWindow(self.store, animate=False)
        self.windows.append(window)
        self.assertTrue(window.open_project(self.project))
        ui = window.training
        self.assertEqual(ui.version_combo.currentText(), "v3")
        self.assertIn("已从轻量组件移除", ui.pro_output_hint.text())
        ui._check_results = {kind: {"ok": True} for kind in ui._buttons()}
        ui._apply_gates()
        for button in ui._buttons().values():
            self.assertFalse(button.isEnabled())
            self.assertIn("已从轻量组件移除", button.toolTip())
        before = copy.deepcopy(ui.document)
        with patch.object(self.manager, "submit") as submit, patch.object(QMessageBox, "warning"):
            ui._submit_task("sovits_train")
            submit.assert_not_called()
        self.assertEqual(ui.document, before)


if __name__ == "__main__":
    unittest.main()
