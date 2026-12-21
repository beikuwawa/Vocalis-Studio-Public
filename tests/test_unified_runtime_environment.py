"""Unified task environment routing; synthetic files, no GPU/model claims."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import language_resources, portable_runtime
from voicepack_backend.overlay import patched_source


class UnifiedRuntimeEnvironmentTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="统一 运行库 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "tool/gsv"
        self.source.mkdir(parents=True)
        base = self.source / "runtimes/unified-py312-cu128-v1"
        runtime = base / "runtime"
        for relative in ("", "Lib/site-packages/torch/lib", "Lib/site-packages/ctranslate2"):
            (runtime / relative).mkdir(parents=True, exist_ok=True)
        self.profile = SimpleNamespace(runtime_dir=runtime, resources=base / "resources",
                                       profile_id="fixture-unified", fingerprint="fixture-fingerprint")
        self.system = self.root / "Windows"
        for relative in ("", "System32", "System32/Wbem", "System32/WindowsPowerShell/v1.0"):
            (self.system / relative).mkdir(parents=True, exist_ok=True)

    def selected(self):
        return patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=self.profile)

    def make_resources(self):
        dictionary = self.profile.resources / "open_jtalk_dic_utf_8-1.11"
        tagger = self.profile.resources / "nltk_data/taggers/averaged_perceptron_tagger_eng"
        for path in ([dictionary / name for name in language_resources.OPEN_JTALK_FILES] +
                     [tagger / name for name in language_resources.NLTK_ENG_FILES]):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic-resource")
        return dictionary, tagger

    def test_all_dll_directories_belong_to_selected_runtime(self):
        with self.selected():
            directories = portable_runtime.runtime_directories(self.source)
        self.assertEqual(directories[0], self.profile.runtime_dir)
        self.assertEqual(len(directories), 3)
        self.assertTrue(all(value.is_relative_to(self.profile.runtime_dir) for value in directories))

    def test_strict_path_does_not_inherit_conda_legacy_or_arbitrary_entries(self):
        inherited = os.pathsep.join([str(self.root / "anaconda3/Library/bin"),
                                    str(self.source / "runtime"), str(self.root / "ordinary")])
        with self.selected(), patch.dict(os.environ, {"SystemRoot": str(self.system)}):
            parts = portable_runtime.runtime_path(self.source, inherited).split(os.pathsep)
        expected = [self.profile.runtime_dir, self.profile.runtime_dir / "Lib/site-packages/torch/lib",
                    self.profile.runtime_dir / "Lib/site-packages/ctranslate2", self.system / "System32",
                    self.system, self.system / "System32/Wbem", self.system / "System32/WindowsPowerShell/v1.0"]
        self.assertEqual(parts, [str(value) for value in expected])

    def test_missing_system_root_fails_instead_of_inheriting(self):
        with self.selected(), patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "系统目录"):
                portable_runtime.runtime_path(self.source, "foreign-dll-directory")

    def test_invalid_selected_profile_does_not_fall_back_to_legacy(self):
        with patch("voicepack_backend.runtime_profile.resolve_runtime", side_effect=ValueError("profile corrupt")):
            with self.assertRaisesRegex(ValueError, "profile corrupt"):
                portable_runtime.runtime_directories(self.source)

    def test_unselected_runtime_keeps_original_directories(self):
        with patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=None):
            directories = portable_runtime.runtime_directories(self.source)
        self.assertEqual(directories[0], self.source / "runtime")

    def test_language_data_is_unified_for_legacy_and_v5_without_python_path(self):
        dictionary, _ = self.make_resources()
        v5 = self.source / "bundles/official-v5-a3035089"
        with self.selected():
            first = language_resources.language_environment(self.source)
            second = language_resources.language_environment(v5, self.source)
        self.assertEqual(first, second)
        self.assertEqual(first, {"NLTK_DATA": str(self.profile.resources / "nltk_data"),
                                 "OPEN_JTALK_DICT_DIR": str(dictionary)})
        self.assertNotIn("PYTHONPATH", first)

    def test_missing_language_resource_is_explicit_without_legacy_fallback(self):
        dictionary, _ = self.make_resources()
        (dictionary / "matrix.bin").write_bytes(b"")
        with self.selected(), self.assertRaisesRegex(ValueError, "matrix.bin"):
            language_resources.language_environment(self.source)

    def test_task_language_verification_uses_profile_manifest(self):
        with self.selected(), patch("voicepack_backend.runtime_profile.verify_resources") as verify:
            language_resources.verify_language_resources(self.source)
        verify.assert_called_once_with(self.profile)

    def test_language_presence_does_not_rehash_resources_from_gui(self):
        self.make_resources()
        with self.selected(), patch("voicepack_backend.runtime_profile.verify_resources") as verify:
            language_resources.language_environment(self.source)
        verify.assert_not_called()

    def test_decoder_uses_explicit_ffmpeg_without_modifying_audio_commands(self):
        (self.source / "gsv_profile.json").write_text("{}", encoding="utf8")
        original = ('import os\nimport gradio as gr\n'
                    'a = dict(cmd=["ffmpeg", "-nostdin"])\n'
                    'b = dict(cmd=["ffmpeg", "-nostdin"])\n')
        result = patched_source("tools/my_utils.py", original, self.source)
        self.assertEqual(result.count('cmd=[os.environ["VOICEWT_FFMPEG"], "-nostdin"]'), 2)
        self.assertIn("gr = _VoicewtWarnings()", result)
        compile(result, "private_decoder.py", "exec")

    def test_changed_decoder_anchor_is_rejected(self):
        (self.source / "gsv_profile.json").write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "适配位置"):
            patched_source("tools/my_utils.py", "import gradio as gr\n", self.source)

    def test_non_lightweight_original_decoder_is_not_changed(self):
        original = 'import gradio as gr\na = dict(cmd=["ffmpeg", "-nostdin"])\n'
        self.assertEqual(patched_source("tools/my_utils.py", original, self.source), original)


if __name__ == "__main__":
    unittest.main()
