"""Offline UI translations preserve device and synthesis protocol values."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QWidget
from voicepack_backend import ui_i18n
from voicepack_ui.asr_controls import AsrControls
from voicepack_ui.device_controls import DeviceControls, TaskDeviceSummaryLabel, format_device_summary
from voicepack_ui.device_preferences import normalize_selection
from voicepack_ui.gsv_settings_section import SynthesisSettingsSection
from voicepack_ui.profile_avatar import AvatarWidget
from voicepack_ui.synthesis_settings import SynthesisParameterEditor


class TrainingReferenceI18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.language = ui_i18n.current_ui_language()
        self.widgets = []

    def tearDown(self):
        for widget in reversed(self.widgets):
            widget.close()
            widget.deleteLater()
        self.app.processEvents()
        ui_i18n.set_ui_language(self.language)

    def test_synthesis_controls_translate_without_changing_parameters(self):
        snapshots = []
        for language, label in (("zh_CN", "高级合成参数"), ("en", "Advanced synthesis parameters"),
                                ("ja", "合成の詳細パラメータ")):
            with self.subTest(language=language):
                ui_i18n.set_ui_language(language)
                editor = SynthesisParameterEditor()
                self.widgets.append(editor)
                self.assertEqual(editor.toggle.text(), label)
                splitting = editor.controls["text_split_method"]
                self.assertEqual([splitting.itemData(i) for i in range(splitting.count())],
                                 ["cut0", "cut1", "cut2", "cut3", "cut4", "cut5"])
                snapshots.append(editor.values())
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(snapshots[1], snapshots[2])

    def test_asr_labels_do_not_change_language_device_or_precision(self):
        settings = []
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            with patch("voicepack_ui.asr_controls.model_parameters", return_value={
                    "model_path": "D:/例 え/model", "vad_path": "", "punc_path": ""}):
                widget = AsrControls()
                self.widgets.append(widget)
                widget.load({"engine": "faster_whisper", "model_size": "large-v3", "language": "ja",
                             "compute_type": "float16", "device": "cpu", "gpu_index": "0"})
                data = widget.settings()
                settings.append(tuple(data[key] for key in ("engine", "model_size", "language", "compute_type", "device")))
                self.assertEqual(widget.language.currentData(), "ja")
                self.assertIn("D:/例 え/model", widget.paths.text())
        self.assertEqual(settings, [settings[0]] * 3)

    def test_device_receipt_preserves_raw_model_name_and_canonical_data(self):
        record = SimpleNamespace(task_id="fixture", request=SimpleNamespace(kind="inference",
            parameters={"is_half": True}, device_selection={"mode": "cuda", "device_id": "GPU-test", "cuda_index": 2}),
            result_data={"resolved_device": {"mode": "cuda", "name": "用户显卡 Name", "device_id": "GPU-test",
                "physical_index": 2, "logical_device": "cuda:0", "effective_precision": "float16"}})
        raw = format_device_summary(record)
        for language, label in (("en", "Requested device:"), ("ja", "要求デバイス：")):
            ui_i18n.set_ui_language(language)
            self.assertEqual(format_device_summary(record), raw)
            widget = TaskDeviceSummaryLabel(compact=True)
            self.widgets.append(widget)
            # No artifact reader or timer is started by this presentation-only update.
            widget._record = record
            widget._update_text()
            self.assertIn(label, widget.text())
            self.assertIn("用户显卡 Name", widget.text())
            self.assertIn("GPU-test", widget.text())
            self.assertIn("cuda:0", widget.text())
        ui_i18n.set_ui_language("ja")
        with self.assertRaisesRegex(ValueError, "设备选择格式无效"):
            normalize_selection(None)

    def test_reference_disclosure_and_avatar_accessibility_translate(self):
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            section = SynthesisSettingsSection(QWidget())
            avatar = AvatarWidget()
            self.widgets.extend([section, avatar])
            self.assertEqual(section.toggle.text(), ui_i18n.tr("合成设置"))
            self.assertEqual(avatar.accessibleName(), ui_i18n.tr("个人头像"))

    def test_canonical_probe_failure_remains_a_hard_gate_in_every_ui_language(self):
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            control = DeviceControls()
            self.widgets.append(control)
            control._selection["mode"] = "cpu"
            control._probe_key = "fixture"
            error = "设备检测不可用：fixture interpreter missing"
            control._probe_completed("fixture", {}, error)
            self.assertEqual(control._routing_error, error)
            self.assertEqual(control.gate_reason(), error)
            self.assertIn("fixture interpreter missing", control.status_label.text())
