"""ASR UI settings, shared paths and safe wheel routing; no SDK imports."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget
from voicepack_ui.asr_controls import AsrControls, ModelPathsDialog, load_models, model_parameters
from voicepack_backend.tool_paths import LEGACY_GSV_ROOT, get_tool_paths, override_tool_paths
from voicepack_ui.controls import ScrollSafeComboBox

class AsrControlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.settings = Path(self.temp.name) / "shared.json"
        paths = override_tool_paths(Path(self.temp.name) / "app")
        paths.__enter__()
        self.addCleanup(paths.__exit__, None, None, None)
        source = get_tool_paths().gsv_root / "tools/asr/config.py"
        source.parent.mkdir(parents=True)
        source.write_text("model_size_list = ['tiny', 'base', 'medium', 'large-v3']\n", encoding="utf-8")
        settings = patch("voicepack_ui.asr_controls.shared_settings_path", return_value=self.settings)
        settings.start()
        self.addCleanup(settings.stop)
        self.window = QWidget()
        outer = QVBoxLayout(self.window)
        self.scroll = QScrollArea()
        outer.addWidget(self.scroll)
        self.controls = AsrControls()
        self.controls.setMinimumHeight(1500)
        self.scroll.setWidget(self.controls)
        self.scroll.setWidgetResizable(True)
        self.window.resize(620, 430)
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.window.close)

    def test_backend_profiles_and_fixed_funasr_parameters(self):
        ui = self.controls
        ui.size.setCurrentText("medium")
        ui.language.setCurrentText("jp")
        ui.precision.setCurrentText("int8")
        ui.engine.setCurrentIndex(1)
        self.assertEqual(ui.size.currentData(), "large")
        self.assertEqual(ui.precision.currentData(), "float32")
        self.assertFalse(ui.size.isEnabled())
        self.assertFalse(ui.precision.isEnabled())
        self.assertEqual(ui.language.currentData(), "ja")  # Preserved invalid choice, blocked by preflight.
        ui.engine.setCurrentIndex(0)
        self.assertEqual(ui.size.currentData(), "medium")
        self.assertEqual(ui.language.currentText(), "jp")
        self.assertEqual(ui.parameters()["language"], "ja")
        self.assertEqual(ui.precision.currentData(), "int8")

    def test_unknown_saved_values_preserved_and_load_not_dirty(self):
        spy = QSignalSpy(self.controls.changed)
        self.controls.load({"engine": "faster_whisper", "model_size": "legacy custom", "language": "xx",
                            "device": "cpu", "compute_type": "float16", "gpu_index": 7})
        self.assertEqual(spy.count(), 0)
        self.assertEqual(self.controls.settings()["model_size"], "legacy custom")
        self.assertEqual(self.controls.settings()["language"], "xx")
        self.assertEqual(self.controls.settings()["compute_type"], "float16")
        self.assertEqual(self.controls.parameters()["gpu_index"], 7)

    def test_legacy_profile_model_refs_and_other_metadata_survive_editing(self):
        legacy = str(LEGACY_GSV_ROOT / "tools/asr/models/faster-whisper-medium")
        self.controls.load({"engine": "faster_whisper", "model_size": "medium", "language": "ja",
                            "device": "cpu", "compute_type": "int8", "gpu_index": 1,
                            "model_path": legacy, "custom_metadata": "preserved",
                            "profiles": {"faster_whisper": {"model_size": "medium", "model_path": legacy},
                                         "funasr": {"language": "zh", "custom_metadata": 3}}})
        self.controls.engine.setCurrentIndex(1)
        self.controls.engine.setCurrentIndex(0)
        settings = self.controls.settings()
        self.assertEqual(settings["model_path"], "tools/asr/models/faster-whisper-medium")
        self.assertEqual(settings["profiles"]["faster_whisper"]["model_path"], settings["model_path"])
        self.assertEqual(settings["profiles"]["funasr"]["custom_metadata"], 3)
        self.assertEqual(settings["custom_metadata"], "preserved")
        self.assertEqual(self.controls.parameters()["model_path"], str(get_tool_paths().models_root / "faster-whisper-medium"))
        self.assertNotIn("custom_metadata", self.controls.parameters())

    def test_all_asr_dropdowns_route_wheel_with_and_without_focus(self):
        for combo in (self.controls.engine, self.controls.size, self.controls.language,
                      self.controls.precision, self.controls.device):
            self.assertIsInstance(combo, ScrollSafeComboBox)
            for focused in (False, True):
                self.scroll.verticalScrollBar().setValue(0)
                combo.setFocus() if focused else combo.clearFocus()
                before = self.controls.settings()
                spy = QSignalSpy(self.controls.changed)
                center = QPointF(combo.rect().center())
                event = QWheelEvent(center, QPointF(combo.mapToGlobal(center.toPoint())), QPoint(0, 0),
                    QPoint(0, -120), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                    Qt.ScrollPhase.NoScrollPhase, False)
                QApplication.sendEvent(combo, event)
                self.app.processEvents()
                self.assertEqual(self.controls.settings(), before)
                self.assertEqual(spy.count(), 0)
                self.assertGreater(self.scroll.verticalScrollBar().value(), 0)

    def test_shared_config_retains_single_model_reference(self):
        dialog = ModelPathsDialog("large-v3")
        root = str(Path(self.temp.name) / "模型 local")
        dialog.edits["models_root"].setText(root)
        dialog.edits["whisper"].setText(root + "/large-v3")
        dialog._save()
        settings = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(settings["models_root"], root)
        self.assertEqual(model_parameters("faster_whisper", "large-v3")["model_path"], root + "/large-v3")
        self.assertFalse(Path(root).exists())

    def test_managed_settings_migrate_and_save_portable_refs_without_changing_custom_models(self):
        legacy = str(LEGACY_GSV_ROOT)
        custom = str(Path(self.temp.name) / "自选模型")
        original = {"schema_version": 1, "models_root": legacy + "/tools/asr/models",
                    "whisper_overrides": {"large-v3": legacy + "/tools/asr/models/faster-whisper-large-v3",
                                          "medium": custom},
                    "funasr_path": "", "vad_path": custom, "punc_path": "", "custom_field": {"keep": True}}
        self.settings.write_text(json.dumps(original), encoding="utf-8")
        before = self.settings.read_bytes()
        loaded = load_models()
        self.assertEqual(loaded["models_root"], "tools/asr/models")
        self.assertEqual(loaded["whisper_overrides"]["large-v3"], "tools/asr/models/faster-whisper-large-v3")
        self.assertEqual(loaded["whisper_overrides"]["medium"], custom)
        self.assertEqual(self.settings.read_bytes(), before)
        self.assertEqual(model_parameters("faster_whisper", "large-v3")["model_path"],
                         str(get_tool_paths().models_root / "faster-whisper-large-v3"))
        self.assertEqual(model_parameters("faster_whisper", "medium")["model_path"], custom)
        dialog = ModelPathsDialog("large-v3")
        dialog.edits["whisper"].setText(str(get_tool_paths().models_root / "faster-whisper-large-v3"))
        dialog._save()
        saved = json.loads(self.settings.read_text(encoding="utf-8"))
        self.assertEqual(saved["whisper_overrides"]["large-v3"], "tools/asr/models/faster-whisper-large-v3")
        self.assertEqual(saved["vad_path"], custom)
        self.assertEqual(saved["custom_field"], {"keep": True})

if __name__ == "__main__":
    unittest.main()
