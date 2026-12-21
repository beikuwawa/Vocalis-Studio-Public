"""Central tool layout and strictly scoped portable-path migration."""

import os
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.tool_paths import (LEGACY_GSV_ROOT, ToolPaths, get_tool_paths,
                                         managed_relative, override_tool_paths,
                                         portable_model_paths, resolve_models,
                                         resolve_tool_reference)
from voicepack_backend.storage import object_hash, read_json


class ToolPathsTests(unittest.TestCase):
    def test_builtin_layout_ignores_environment_override(self):
        with patch.dict(os.environ, {"VOICEWT_GSV_ROOT": "Z:/external tool"}):
            paths = get_tool_paths()
            self.assertEqual(paths.app_root, Path(__file__).resolve().parent.parent)
            self.assertEqual(paths.tool_dir, paths.app_root / "tool")
            self.assertEqual(paths.gsv_root, paths.tool_dir / "gsv")
            self.assertEqual(paths.runtime_python, paths.gsv_root / "runtime/python.exe")
            self.assertEqual(paths.ffmpeg, paths.gsv_root / "runtime/ffmpeg.exe")
            self.assertEqual(paths.models_root, paths.gsv_root / "tools/asr/models")

    def test_no_machine_path_is_compiled_into_the_legacy_root(self):
        """The shipped source must not carry one machine's tool layout.

        LEGACY_GSV_ROOT is filled from VOICEWT_LEGACY_GSV_ROOT. With that unset it has to be the
        documented system-derived placeholder, because a real developer path here leaks one
        machine's disk layout into the public surface; a deployment that needs the old builtin
        location sets the variable instead. Absolute on purpose: callers join onto it and
        managed_relative only rewrites absolute references. Guards the rule that deployment.py's
        removed DEFAULT_SOURCE broke.
        """
        override = os.environ.get("VOICEWT_LEGACY_GSV_ROOT", "").strip()
        if override:
            self.assertEqual(Path(LEGACY_GSV_ROOT), Path(override))
        else:
            # A shipped default must be the documented derived placeholder, never a real
            # machine's directory. deployment.py's removed DEFAULT_SOURCE broke this rule.
            self.assertEqual(Path(LEGACY_GSV_ROOT),
                             Path(Path.home().anchor or "/") / "__voicewt_legacy_gsv_root_unset__")

    def test_frozen_default_uses_executable_directory(self):
        executable = Path(__file__).resolve().parent / "打包应用" / "voicewt.exe"
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(executable)):
            self.assertEqual(ToolPaths().app_root, executable.parent)

    def test_explicit_nested_test_injection_restores_previous_root(self):
        original = get_tool_paths().app_root
        first = original / "测试应用 一"
        second = original / "测试应用 二"
        with override_tool_paths(first):
            self.assertEqual(get_tool_paths().app_root, first)
            with override_tool_paths(ToolPaths(second)):
                self.assertEqual(get_tool_paths().app_root, second)
            self.assertEqual(get_tool_paths().app_root, first)
        self.assertEqual(get_tool_paths().app_root, original)

    def test_only_known_legacy_or_builtin_model_paths_become_portable(self):
        paths = ToolPaths(Path(__file__).resolve().parent / "应用 空格")
        relative = "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2Pro.pth"
        self.assertEqual(managed_relative(str(LEGACY_GSV_ROOT / relative), paths), relative)
        self.assertEqual(managed_relative(str(LEGACY_GSV_ROOT / relative).upper(), paths), relative.upper())
        self.assertEqual(managed_relative(str(paths.gsv_root / relative), paths), relative)
        self.assertEqual(managed_relative(str(paths.gsv_root), paths), ".")
        for value in ("E:/我的模型/model.bin", str(LEGACY_GSV_ROOT) + "_custom/model.bin",
                      "GPT_SoVITS/custom model.pth", "", "../外部自选模型/model.bin"):
            self.assertEqual(managed_relative(value, paths), value)
        outside = str(LEGACY_GSV_ROOT / ".." / "outside.pth")
        self.assertEqual(managed_relative(outside, paths), outside)

    def test_execution_resolves_portable_models_without_touching_audio_or_annotations(self):
        paths = ToolPaths(Path(__file__).resolve().parent / "应用 空格")
        original = {"pretrained_g": str(LEGACY_GSV_ROOT / "GPT_SoVITS/pretrained_models/model.pth"),
                    "pretrained_d": "", "bert_path": "GPT_SoVITS/pretrained_models/bert",
                    "pretrained_gpt": "E:/自选/gpt.ckpt",
                    "audio_dir": str(LEGACY_GSV_ROOT / "output/user audio"),
                    "list_path": str(LEGACY_GSV_ROOT / "output/user.list"), "epochs": 8}
        portable = portable_model_paths(original, paths)
        self.assertEqual(portable["pretrained_g"], "GPT_SoVITS/pretrained_models/model.pth")
        self.assertEqual(original["pretrained_g"], str(LEGACY_GSV_ROOT / "GPT_SoVITS/pretrained_models/model.pth"))
        execution = resolve_models(portable, paths)
        self.assertEqual(execution["pretrained_g"], str(paths.gsv_root / "GPT_SoVITS/pretrained_models/model.pth"))
        self.assertEqual(execution["bert_path"], str(paths.gsv_root / "GPT_SoVITS/pretrained_models/bert"))
        for key in ("audio_dir", "list_path", "pretrained_gpt", "pretrained_d", "epochs"):
            self.assertEqual(execution[key], original[key])
        self.assertEqual(resolve_tool_reference(str(LEGACY_GSV_ROOT / "tools/asr/models"), paths), str(paths.models_root))

    def test_moved_app_classifies_only_manifest_proven_previous_builtin_root_and_caches_metadata(self):
        with tempfile.TemporaryDirectory(prefix="tool_path_moved_") as directory:
            root = Path(directory)
            previous = ToolPaths(root / "旧应用")
            current = ToolPaths(root / "搬动后的应用")
            current.tool_dir.mkdir(parents=True)
            from voicepack_backend import tool_paths
            baseline = Path(tool_paths.__file__).with_name("source_baseline.json")
            manifest = {"schema_version": 1, "component": "gsv", "source_root": str(LEGACY_GSV_ROOT),
                        "target_root": str(previous.gsv_root),
                        "source_fingerprint": object_hash(read_json(baseline)["files"]),
                        "files": {"model.pth": {"size": 10, "sha256": "a" * 64}}}
            path = current.tool_dir / "component_manifest.json"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            original = path.read_bytes()
            with patch("voicepack_backend.tool_paths.read_json", wraps=tool_paths.read_json) as read:
                self.assertEqual(managed_relative(str(previous.gsv_root / "model.pth"), current), "model.pth")
                self.assertEqual(resolve_tool_reference(str(previous.gsv_root / "model.pth"), current),
                                 str(current.gsv_root / "model.pth"))
                self.assertEqual(read.call_count, 1)  # Manifest once; immutable identities load through source_baselines.
            custom = str(root / "自定义" / "tool" / "gsv" / "model.pth")
            self.assertEqual(managed_relative(custom, current), custom)
            self.assertEqual(path.read_bytes(), original)
            manifest["source_fingerprint"] = "unverified"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            self.assertEqual(managed_relative(str(previous.gsv_root / "model.pth"), current),
                             str(previous.gsv_root / "model.pth"))

    def test_unknown_previous_app_root_has_no_implicit_fallback(self):
        paths = ToolPaths(Path(__file__).resolve().parent / "新应用 无迁移清单")
        old = str(paths.app_root.parent / "未知旧应用" / "tool" / "gsv" / "model.bin")
        self.assertEqual(managed_relative(old, paths), old)
        self.assertEqual(resolve_tool_reference(old, paths), old)


if __name__ == "__main__":
    unittest.main()
