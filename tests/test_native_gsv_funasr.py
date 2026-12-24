"""Offline contracts for the two upstream FunASR adapters."""
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from voicepack_backend import native_gsv_asr as native
from voicepack_backend.asr_models import FUNASR_COMPONENTS, _native_funasr_paths


class FunAsrEntryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.entry = SimpleNamespace(__file__="funasr_asr.py", create_model=Mock(side_effect=AssertionError))
        self.model = object()
        self.worker = SimpleNamespace(task_dir=self.root, check_cancel=Mock())

    def run_entry(self, execute):
        self.entry.execute_asr = execute
        resolved = {"engine": "funasr", "model_path": str(self.root), "language": "zh"}
        def write(path, *args, **kwargs):
            Path(path).touch()
        original = self.entry.create_model
        try:
            with patch.object(native, "load_entry", return_value=self.entry), \
                    patch.dict(sys.modules, soundfile=SimpleNamespace(write=write)):
                return native.transcribe(self.model, None, resolved, self.worker)
        finally:
            self.assertIs(self.entry.create_model, original)
            original.assert_not_called()

    def output(self, folder, out, row="{wav}|input|ZH|你好"):
        path = Path(out) / "input.list"
        path.parent.mkdir()
        path.write_text(row.replace("{wav}", str(Path(folder) / "clip.wav")), encoding="utf8")
        return str(path)

    def test_v5_uses_selected_damo_instead_of_default_nano(self):
        def execute(folder, out, size, language, backend="fun-asr-nano"):
            self.assertEqual(backend, "damo")
            self.assertIs(self.entry.create_model(language, backend=backend), self.model)
            return self.output(folder, out)
        self.assertEqual(self.run_entry(execute), ("你好", "zh"))

    def test_single_argument_factory_still_reuses_session(self):
        def execute(folder, out, size, language):
            self.assertIs(self.entry.create_model(language), self.model)
            return self.output(folder, out)
        self.assertEqual(self.run_entry(execute), ("你好", "zh"))

    def test_no_backend_or_language_substitution_or_typeerror_retry(self):
        for language, options, error in [("en", {}, ValueError), ("zh", {"backend": "fun-asr-nano"}, ValueError),
                                         ("zh", {"unexpected": 1}, TypeError)]:
            with self.subTest(language=language, options=options):
                def execute(folder, out, size, requested, backend="fun-asr-nano"):
                    self.entry.create_model(language, **options)
                with self.assertRaises(error):
                    self.run_entry(execute)
        self.assertEqual(self.worker.check_cancel.call_count, 3)

    def test_normal_return_without_one_valid_row_keeps_upstream_diagnostic(self):
        for row in (None, "", "{wav}|input|ZH| ", "{wav}|input|ZH|None", "{wav}|input|ZH|坏\x00文本",
                    "{wav}|input|ZH|一|二", "{wav}|input|EN|a", "other.wav|input|ZH|一",
                    "{wav}|input|ZH|一\n{wav}|input|ZH|二"):
            with self.subTest(row=row):
                def execute(folder, out, size, language):
                    print("SDK diagnostic")
                    if row is None:
                        return str(Path(out) / "input.list")
                    return self.output(folder, out, row)
                with self.assertRaisesRegex(RuntimeError, "SDK diagnostic"):
                    self.run_entry(execute)

    def test_cancel_after_native_call_precedes_output_validation(self):
        self.worker.check_cancel.side_effect = [None, InterruptedError("cancelled")]
        with self.assertRaisesRegex(InterruptedError, "cancelled"):
            self.run_entry(lambda folder, out, size, language: None)

    def test_v5_catalog_checks_only_damo_factory_and_revision(self):
        script = self.root / "tools/asr/funasr_asr.py"
        script.parent.mkdir(parents=True)
        expected = {k: str(self.root / "tools/asr/models" / v[1]) for k, v in FUNASR_COMPONENTS.items()}
        source = f'''
ASR_MODEL_ROOT = "tools/asr/models"
PARA = f"{{ASR_MODEL_ROOT}}/{FUNASR_COMPONENTS['model_path'][1]}"
VAD = f"{{ASR_MODEL_ROOT}}/{FUNASR_COMPONENTS['vad_path'][1]}"
PUNC = f"{{ASR_MODEL_ROOT}}/{FUNASR_COMPONENTS['punc_path'][1]}"
def create_damo_model(device):
    return AutoModel(model=PARA, vad_model=VAD, punc_model=PUNC,
                     model_revision="v2.0.4", vad_model_revision="v2.0.4", punc_model_revision="v2.0.4")
def create_model(language, backend):
    if backend == "damo":
        return create_damo_model("cpu")
    return AutoModel(model="nano")
'''
        script.write_text(source, encoding="utf8")
        self.assertEqual(_native_funasr_paths(self.root), expected)
        for bad in (source.replace("v2.0.4", "master", 1), source.replace("model=PARA", "model=VAD")):
            script.write_text(bad, encoding="utf8")
            with self.assertRaises(ValueError):
                _native_funasr_paths(self.root)
