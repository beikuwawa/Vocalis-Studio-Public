"""Backend contract checks; synthetic inputs never serve as real training data."""

from __future__ import annotations

import copy
import ast
import io
import json
import math
import os
import struct
import sys
import tempfile
import unittest
import uuid
import wave
import shutil
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from voicepack_backend.configuration import (
    build_training_config, config_template, effective_batch, training_entry,
)
from voicepack_backend.preflight import dataset_model_identity, inspect_request, read_samples, sample_signature
from voicepack_backend.overlay import patched_source
from voicepack_backend.storage import dataset_root, file_hash, model_root
from voicepack_backend.validation import validate_dataset, validate_fresh_exports
from voicepack_backend.worker import Worker, gpt_epoch_progress
from voicepack_backend.verify_training_data import validate as validate_training_data
from voicepack_backend import verify_weights
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui.training_drafts import default_profile


class BackendFixture(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="voicewt_backend_test_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # The fixture contains only minimal fake bundle assets. Source anchoring
        # is tested separately against the real audited bundle below.
        source_check = patch("voicepack_backend.overlay.verify_source", return_value=({}, "fixture_fingerprint"))
        source_check.start()
        self.addCleanup(source_check.stop)
        self.gsv = self.root / "gsv bundle"
        self.project = self.root / "project"
        self.project.mkdir()
        self.audio = self.root / "audio"
        self.audio.mkdir()
        self.annotation = self.root / "annotations.list"
        self.speaker = "test_speaker"
        (self.project / "project.json").write_text(json.dumps({
            "language": "jp", "speakers": [{"id": self.speaker}],
        }), encoding="utf-8")
        self._write("webui.py", b"# test bundle placeholder\n")
        self._write("runtime/python.exe", b"test-only runtime placeholder")
        self._write("runtime/ffmpeg.exe", b"test-only ffmpeg placeholder")
        for script in (
            "1-get-text.py", "2-get-hubert-wav32k.py", "2-get-sv.py", "3-get-semantic.py"
        ):
            self._write("GPT_SoVITS/prepare_datasets/" + script, b"# test script placeholder\n")
        for script in ("s2_train.py", "s2_train_v3_lora.py", "s1_train.py"):
            self._write("GPT_SoVITS/" + script, b"# test script placeholder\n")
        for version in ("v4", "v2ProPlus"):
            profile = default_profile(version)
            for key in ("pretrained_g", "pretrained_d", "pretrained_gpt"):
                if profile[key]:
                    self._write(profile[key], b"test-only model placeholder")
            for key in ("bert_path", "ssl_path"):
                for filename in ("config.json", "pytorch_model.bin", "tokenizer.json", "vocab.txt"):
                    self._write(profile[key] + "/" + filename, b"{}")
        self._write("GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt", b"test-only model")
        # Retained Chinese2 frontends require G2PW assets even in decode=False
        # path checks. These tiny files are declared fixtures, never loaded.
        for filename in ("g2pW.onnx", "config.py", "POLYPHONIC_CHARS.txt", "MONOPHONIC_CHARS.txt",
                         "bopomofo_to_pinyin_wo_tune_dict.json", "char_bopomofo_dict.json"):
            self._write("GPT_SoVITS/text/G2PWModel/" + filename, b"test-only G2PW path fixture")
        for filename in ("s2.json", "s2v2ProPlus.json"):
            self._write("GPT_SoVITS/configs/" + filename,
                        json.dumps({"train": {}, "data": {}, "model": {}}).encode("utf-8"))
        for filename in ("s1longer-v2.yaml",):
            self._write("GPT_SoVITS/configs/" + filename, b"train: {}\n")
        for profile in (default_profile("v2ProPlus"),):
            self._write(profile["ssl_path"] + "/preprocessor_config.json", b"{}")
        self.wav("a.wav")
        self.annotation.write_text("a.wav|测试|JP|テストです。\n", encoding="utf-8")

    def _write(self, relative: str, contents: bytes) -> Path:
        path = self.gsv / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    def wav(self, name: str, *, silent: bool = False, rate: int = 32000) -> Path:
        """Short synthetic tone for decode/preflight tests, with no training claim."""
        path = self.audio / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(rate)
            values = (0 if silent else int(4000 * math.sin(2 * math.pi * 220 * index / rate))
                      for index in range(rate // 2))
            output.writeframes(b"".join(struct.pack("<h", value) for value in values))
        return path

    def request(self, version: str = "v2ProPlus", kind: str = "dataset_1a") -> dict:
        profile = default_profile(version)
        profile.update({"experiment_name": "backend_test", "batch_sovits": 1, "batch_gpt": 1})
        return {
            "schema_version": 1,
            "protocol_version": 1,
            "task_id": uuid.uuid4().hex,
            "kind": kind,
            "project_id": "test_project",
            "project_path": str(self.project),
            "speaker_id": self.speaker,
            "gsv_version": version,
            "inputs": {"gsv_root": str(self.gsv), "audio_dir": str(self.audio),
                       "list_path": str(self.annotation)},
            "parameters": profile,
            "dataset_id": "",
            "resume_from": None,
        }

    def dataset(self, request: dict, stages: tuple[str, ...] = ("1a", "1b", "1c")) -> Path:
        request["dataset_id"] = "verified_dataset"
        directory = dataset_root(request, request["dataset_id"])
        directory.mkdir(parents=True, exist_ok=True)
        samples = read_samples(str(self.annotation), str(self.audio), request["gsv_version"])
        manifest = {
            "schema_version": 1, "project_id": request["project_id"],
            "speaker_id": request["speaker_id"], "gsv_version": request["gsv_version"],
            "dataset_id": request["dataset_id"], "input_signature": sample_signature(samples),
            "samples": samples,
            "model_identity": dataset_model_identity(request),
            "stages": {stage: {"validated": True} for stage in stages},
        }
        (directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        if "1a" in stages:
            (directory / "2-name2text.txt").write_text("\n".join(
                sample["name"] + "\tk a\t[1, 1]\ttext" for sample in samples) + "\n", encoding="utf-8")
            for sample in samples:
                if sample["language"] == "zh":
                    target = directory / "3-bert" / (sample["name"] + ".pt")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"test-only feature")
        if "1b" in stages:
            for sample in samples:
                target = directory / "4-cnhubert" / (sample["name"] + ".pt")
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"test-only feature")
                wav = directory / "5-wav32k" / sample["name"]
                wav.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(sample["path"], wav)
                if "Pro" in request["gsv_version"]:
                    target = directory / "7-sv_cn" / (sample["name"] + ".pt")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"test-only feature")
        if "1c" in stages:
            (directory / "6-name2semantic.tsv").write_text("item_name\tsemantic_audio\n" + "\n".join(
                sample["name"] + "\t1 2 3" for sample in samples) + "\n", encoding="utf-8")
        return directory

    def rejected(self, request: dict) -> dict:
        report = inspect_request(request, decode=False)
        self.assertFalse(report["ok"], report)
        self.assertTrue(report["errors"], report)
        return report


class InputPreflightTests(BackendFixture):
    def test_gpt_can_start_from_text_and_semantics_before_sovits(self) -> None:
        for version in ("v2ProPlus", "v4"):
            with self.subTest(version=version):
                request = self.request(version, "gpt_train")
                self.dataset(request, stages=("1a", "1c"))
                report = inspect_request(request)
                self.assertTrue(report["ok"], report["errors"])
                self.assertFalse(model_root(request).exists())
                request["kind"] = "sovits_train"
                report = inspect_request(request)
                self.assertFalse(report["ok"])
                self.assertTrue(any("1b" in text for text in report["errors"]))

    def test_training_uses_formatted_data_without_original_audio(self) -> None:
        for version in ("v2ProPlus", "v4"):
            with self.subTest(version=version):
                self.wav("a.wav")
                request = self.request(version, "sovits_train")
                self.dataset(request)
                (self.audio / "a.wav").unlink()
                self.assertTrue(inspect_request(request)["ok"])
                request["kind"] = "gpt_train"
                request["parameters"].update(bert_path="missing_bert", ssl_path="missing_ssl",
                                              pretrained_g="missing_g", pretrained_d="missing_d")
                self.assertTrue(inspect_request(request)["ok"])
                self.annotation.write_text("a.wav|测试|JP|変更した台詞。\n", encoding="utf-8")
                self.assertFalse(inspect_request(request)["ok"])
                self.annotation.write_text("a.wav|测试|JP|テストです。\n", encoding="utf-8")

    def test_valid_request_resolves_without_mutating_inputs(self) -> None:
        request = self.request()
        before = copy.deepcopy(request)
        files_before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
        report = inspect_request(request)
        self.assertTrue(report["ok"], report["errors"])
        self.assertEqual(request, before)
        self.assertEqual(report["samples"][0]["language"], "ja")
        self.assertEqual(report["samples"][0]["path"], str((self.audio / "a.wav").resolve()))
        self.assertEqual(report["resolved"]["dataset_dir"], str(dataset_root(request, request["task_id"])))
        self.assertEqual(report["resolved"]["model_dir"], str(model_root(request)))
        self.assertEqual(sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*")), files_before)

    def test_absolute_paths_bom_and_japanese_aliases_are_supported(self) -> None:
        for language in ("jp", "JP", "ja", "JA"):
            with self.subTest(language=language):
                self.annotation.write_text(f"{self.audio / 'a.wav'}|测试|{language}|テストです。\n", encoding="utf-8-sig")
                request = self.request()
                request["inputs"]["audio_dir"] = ""
                report = inspect_request(request)
                self.assertTrue(report["ok"], report["errors"])
                self.assertEqual(report["samples"][0]["language"], "ja")

    def test_legacy_project_languages_are_read_without_rewriting_project(self) -> None:
        config_path = self.project / "project.json"
        for old_value, list_language in (("中文", "ZH"), ("English", "EN"), ("日本語", "JP")):
            with self.subTest(old_value=old_value):
                config_path.write_text(json.dumps({"language": old_value,
                                                   "speakers": [{"id": self.speaker}]}, ensure_ascii=False),
                                       encoding="utf-8")
                before = config_path.read_bytes()
                self.annotation.write_text(f"a.wav|测试|{list_language}|test text\n", encoding="utf-8")
                report = inspect_request(self.request())
                self.assertTrue(report["ok"], report["errors"])
                self.assertEqual(config_path.read_bytes(), before)
        self.annotation.write_text("a.wav|测试|日本語|test text\n", encoding="utf-8")
        self.rejected(self.request())

    def test_missing_and_empty_annotation_are_rejected(self) -> None:
        self.annotation.unlink()
        self.rejected(self.request())
        for contents in ("", "\n\n", "  \n"):
            with self.subTest(contents=contents):
                self.annotation.write_text(contents, encoding="utf-8")
                self.rejected(self.request())

    def test_malformed_and_blank_columns_are_rejected(self) -> None:
        for row in (
            "a.wav|测试|JP", "a.wav|测试|JP|text|extra", "a.wav||JP|text",
            "a.wav|测试||text", "a.wav|测试|JP|", "a.wav|测试|JP|   ",
            "|测试|JP|text",
        ):
            with self.subTest(row=row):
                self.annotation.write_text(row + "\n", encoding="utf-8")
                self.rejected(self.request())

    def test_missing_audio_and_invalid_utf8_are_rejected(self) -> None:
        self.annotation.write_text("missing.wav|测试|JP|text\n", encoding="utf-8")
        self.rejected(self.request())
        self.annotation.write_bytes(b"\xff\xfeinvalid")
        self.rejected(self.request())

    def test_duplicate_windows_basename_is_rejected(self) -> None:
        for rows in (
            "a.wav|测试|JP|one\na.wav|测试|JP|two\n",
            "folder/a.wav|测试|JP|one\nother/A.wav|测试|JP|two\n",
        ):
            with self.subTest(rows=rows):
                self.annotation.write_text(rows, encoding="utf-8")
                self.rejected(self.request())

    def test_unknown_language_and_v1_korean_are_rejected(self) -> None:
        self.annotation.write_text("a.wav|测试|xx|text\n", encoding="utf-8")
        self.rejected(self.request())
        for language in ("ko", "yue"):
            with self.subTest(language=language):
                self.annotation.write_text(f"a.wav|测试|{language}|text\n", encoding="utf-8")
                # Historical dataset parsing retains its original language
                # semantics even though creating another v1 job is prohibited.
                with self.assertRaisesRegex(ValueError, "语种不适用"):
                    read_samples(str(self.annotation), str(self.audio), "v1")
                self.rejected(self.request("v1"))

    def test_relative_audio_without_directory_is_rejected(self) -> None:
        request = self.request()
        request["inputs"]["audio_dir"] = ""
        self.rejected(request)

    def test_unsupported_version_is_rejected(self) -> None:
        for version in ("v1", "v2", "v2Pro", "v3"):
            request = self.request()
            request["gsv_version"] = version
            self.rejected(request)

    def test_missing_models_name_the_missing_path(self) -> None:
        request = self.request()
        profile = request["parameters"]
        missing = self.gsv / profile["bert_path"] / "vocab.txt"
        missing.unlink()
        (missing.parent / "tokenizer.json").unlink()
        report = self.rejected(request)
        self.assertIn(str(missing.parent), "\n".join(report["errors"]))
        self.assertIn("tokenizer.json", "\n".join(report["errors"]))
        request = self.request("v2ProPlus", "dataset_1b")
        missing = self.gsv / "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt"
        missing.unlink()
        report = self.rejected(request)
        self.assertIn(str(missing), "\n".join(report["errors"]))

    def test_non_lora_requires_d_model_and_v4_does_not(self) -> None:
        for version in ("v2ProPlus", "v4"):
            with self.subTest(version=version):
                request = self.request(version, "sovits_train")
                self.dataset(request)
                request["parameters"]["pretrained_d"] = "missing-d.pth"
                report = inspect_request(request)
                if version == "v4":
                    self.assertTrue(report["ok"], report["errors"])
                else:
                    self.assertFalse(report["ok"])
                    self.assertIn("missing-d.pth", "\n".join(report["errors"]))

    def test_dataset_manifest_must_match_inputs_version_and_stages(self) -> None:
        request = self.request(kind="sovits_train")
        directory = self.dataset(request)
        self.assertTrue(inspect_request(request)["ok"])
        manifest_path = directory / "manifest.json"
        original = json.loads(manifest_path.read_text(encoding="utf-8"))
        for change in (
            {"input_signature": "stale"}, {"speaker_id": "someone_else"},
            {"project_id": "other_project"}, {"gsv_version": "v2"},
            {"stages": {"1a": {"validated": True}, "1b": {"validated": True}}},
        ):
            with self.subTest(change=change):
                manifest_path.write_text(json.dumps(dict(original, **change)), encoding="utf-8")
                self.rejected(request)
        manifest_path.write_text(json.dumps(original), encoding="utf-8")
        self.annotation.write_text("a.wav|测试|JP|変更したテキスト\n", encoding="utf-8")
        self.rejected(request)

    def test_invalid_numeric_parameters_and_gpu_syntax_are_rejected(self) -> None:
        request = self.request("v4", "sovits_train")
        self.dataset(request)
        for key, value in (("sovits_epochs", 0), ("sovits_epochs", True), ("sovits_save_every", 17),
                           ("batch_sovits", -1), ("batch_sovits", "2"), ("lora_rank", 12),
                           ("gpu_sovits", "0,1"), ("gpu_sovits", "0-0")):
            with self.subTest(key=key, value=value):
                changed = copy.deepcopy(request)
                changed["parameters"][key] = value
                report = self.rejected(changed)
                self.assertNotIn("尚无", "\n".join(report["errors"]))

    def test_changed_formatting_model_invalidates_dataset_reuse(self) -> None:
        request = self.request(kind="sovits_train")
        self.dataset(request)
        self.assertTrue(inspect_request(request)["ok"])
        model = self.gsv / request["parameters"]["pretrained_g"]
        model.write_bytes(b"different model contents and size")
        self.rejected(request)

    def test_fresh_1a_1b_and_all_do_not_choose_an_existing_matching_dataset(self) -> None:
        previous = self.request()
        directory = self.dataset(previous)
        for kind in ("dataset_1a", "dataset_1b", "dataset_all"):
            with self.subTest(kind=kind):
                request = self.request(kind=kind)
                report = inspect_request(request)
                self.assertTrue(report["ok"], report["errors"])
                self.assertEqual(report["resolved"]["dataset_id"], request["task_id"])
                self.assertNotEqual(report["resolved"]["dataset_dir"], str(directory))

    def test_1c_and_training_require_an_explicit_selected_dataset(self) -> None:
        previous = self.request()
        self.dataset(previous)
        for kind in ("dataset_1c", "sovits_train", "gpt_train"):
            with self.subTest(kind=kind):
                report = self.rejected(self.request(kind=kind))
                self.assertIn("数据集", "\n".join(report["errors"]))

    def test_experiment_name_obeys_windows_names_and_accepts_chinese_spaces(self) -> None:
        for value in ("", None, ".", "..", "bad/name", "CON.txt", "tail.", "tail "):
            with self.subTest(value=value):
                request = self.request()
                request["parameters"]["experiment_name"] = value
                self.rejected(request)
        request = self.request()
        request["parameters"]["experiment_name"] = "中文 实验 1"
        report = inspect_request(request)
        self.assertTrue(report["ok"], report["errors"])


class ConfigurationTests(BackendFixture):
    def resolved(self) -> dict:
        return {
            "dataset_dir": str(self.project / "speakers/test_speaker/dataset/gsv/v2ProPlus/data_run"),
            "model_dir": str(self.project / "speakers/test_speaker/models/v2ProPlus/train_run"),
            "pretrained_g": str(self.gsv / "g.pth"),
            "pretrained_d": str(self.gsv / "d.pth"),
            "pretrained_gpt": str(self.gsv / "gpt.ckpt"),
            "gpu_sovits": "0-2", "gpu_gpt": "1-2",
        }

    def test_all_four_retained_versions_use_bundle_training_routes(self) -> None:
        expected = {
            "v4": ("s2_train_v3_lora.py", "s2.json", "s1longer-v2.yaml"),
            "v2ProPlus": ("s2_train.py", "s2v2ProPlus.json", "s1longer-v2.yaml"),
            "v5dev": ("s2_train_v3_lora.py", "s2.json", "s1longer-v2.yaml"),
            "v5turbo": ("s2_train_v3_lora.py", "s2.json", "s1longer-v2.yaml"),
        }
        for version, (sovits, s2, s1) in expected.items():
            with self.subTest(version=version):
                self.assertEqual(training_entry(version, "sovits_train"), "GPT_SoVITS/" + sovits)
                self.assertEqual(training_entry(version, "gpt_train"), "GPT_SoVITS/s1_train.py")
                self.assertEqual(config_template(version, "sovits_train"), "GPT_SoVITS/configs/" + s2)
                self.assertEqual(config_template(version, "gpt_train"), "GPT_SoVITS/configs/" + s1)

    def test_sovits_parameters_and_output_are_project_scoped(self) -> None:
        request = self.request(kind="sovits_train")
        request["parameters"].update({
            "batch_sovits": 3, "sovits_epochs": 7, "sovits_save_every": 20,
            "text_low_lr_rate": .5, "sovits_save_latest": False,
            "sovits_save_weights": False,
        })
        resolved = self.resolved()
        template = {"train": {"fp16_run": True}, "data": {}, "model": {}}
        before = copy.deepcopy(template)
        config = build_training_config(request, resolved, {"is_half": True}, template)
        self.assertEqual(template, before)
        train = config["train"]
        self.assertEqual((train["batch_size"], train["epochs"], train["save_every_epoch"]), (3, 7, 20))
        self.assertEqual(train["text_low_lr_rate"], .5)
        self.assertFalse(train["if_save_latest"])
        self.assertFalse(train["if_save_every_weights"])
        self.assertEqual(train["gpu_numbers"], "0-2")
        self.assertEqual(train["pretrained_s2G"], resolved["pretrained_g"])
        self.assertEqual(train["pretrained_s2D"], resolved["pretrained_d"])
        self.assertEqual(config["data"]["exp_dir"], resolved["dataset_dir"])
        self.assertEqual(config["s2_ckpt_dir"], str(Path(resolved["model_dir"]) / "checkpoints"))
        self.assertEqual(config["save_weight_dir"], str(Path(resolved["model_dir"]) / "exports"))
        self.assertEqual((config["model"]["version"], config["version"]), ("v2ProPlus", "v2ProPlus"))

    def test_v4_maps_lora_and_keeps_selected_version(self) -> None:
        request = self.request("v4", "sovits_train")
        request["parameters"]["lora_rank"] = 64
        resolved = self.resolved()
        resolved["pretrained_d"] = ""
        config = build_training_config(request, resolved, {"is_half": True},
                                       {"train": {}, "data": {}, "model": {}})
        self.assertEqual(config["train"]["lora_rank"], 64)
        self.assertEqual(config["train"]["pretrained_s2D"], "")
        self.assertEqual((config["model"]["version"], config["version"]), ("v4", "v4"))

    def test_gpt_parameters_paths_and_dpo_are_preserved(self) -> None:
        request = self.request("v2ProPlus", "gpt_train")
        request["parameters"].update({"batch_gpt": 4, "gpt_epochs": 3, "gpt_save_every": 10,
                                      "gpt_save_latest": False, "gpt_save_weights": False, "gpt_dpo": True})
        resolved = self.resolved()
        config = build_training_config(request, resolved, {"is_half": True}, {"train": {"precision": "16-mixed"}})
        train = config["train"]
        self.assertEqual((train["batch_size"], train["epochs"], train["save_every_n_epoch"]), (4, 3, 10))
        self.assertTrue(train["if_dpo"])
        self.assertFalse(train["if_save_latest"])
        self.assertFalse(train["if_save_every_weights"])
        self.assertEqual(config["pretrained_s1"], resolved["pretrained_gpt"])
        self.assertEqual(config["train_phoneme_path"], str(Path(resolved["dataset_dir"]) / "2-name2text.txt"))
        self.assertEqual(config["train_semantic_path"], str(Path(resolved["dataset_dir"]) / "6-name2semantic.tsv"))
        self.assertEqual(train["half_weights_save_dir"], str(Path(resolved["model_dir"]) / "exports"))
        self.assertEqual(config["output_dir"], str(Path(resolved["model_dir"]) / "checkpoints"))

    def test_auto_batch_scales_with_selected_total_vram_for_all_versions(self) -> None:
        params = {"batch_sovits": None, "batch_gpt": None}
        for version in ("v2ProPlus", "v4", "v5dev", "v5turbo"):
            for memory, expected in ((8, (1, 2)), (16, (2, 4)), (32, (4, 8)),
                                     (12, (1, 3)), (7, (1, 1)), (3, (1, 1))):
                for half in (True, False):
                    with self.subTest(version=version, memory=memory, half=half):
                        runtime = {"is_half": half, "resolved_device": {
                            "mode": "cuda", "total_bytes": memory * 1024 ** 3}}
                        self.assertEqual(tuple(effective_batch(params, key, runtime, version)
                            for key in ("batch_sovits", "batch_gpt")), expected)

    def test_auto_batch_uses_selected_card_and_ignores_free_vram(self) -> None:
        params = {"batch_sovits": None, "batch_gpt": None}
        for free in (0, 2 * 1024 ** 3, 30 * 1024 ** 3):
            with self.subTest(free=free):
                runtime = {"gpu_memory_gib": [8, 64], "ram_gib": 256,
                           "resolved_device": {"mode": "cuda", "physical_index": 2,
                               "total_bytes": 32 * 1024 ** 3, "free_bytes": free}}
                self.assertEqual(effective_batch(params, "batch_sovits", runtime, "v4"), 4)
                self.assertEqual(effective_batch(params, "batch_gpt", runtime, "v4"), 8)

    def test_auto_batch_small_capacity_tolerance_and_real_5090_total(self) -> None:
        gib, mib = 1024 ** 3, 1024 ** 2
        cases = [(34162016256, (4, 8)), (12 * gib, (1, 3))]
        for tier in (8, 16, 24, 32):
            cases.extend(((tier * gib, (tier // 8, tier // 4)),
                          (tier * gib - 256 * mib, (tier // 8, tier // 4)),
                          (tier * gib - 256 * mib - 1,
                           (max(1, tier // 8 - 1), max(1, tier // 4 - 1)))))
        for total, expected in cases:
            with self.subTest(total_bytes=total):
                runtime = {"resolved_device": {"mode": "cuda", "total_bytes": total}}
                before = copy.deepcopy(runtime)
                self.assertEqual(tuple(effective_batch({}, key, runtime, "v4")
                    for key in ("batch_sovits", "batch_gpt")), expected)
                self.assertEqual(runtime, before)


    def test_auto_batch_legacy_visible_card_fallback_does_not_sum_cards(self) -> None:
        runtime = {"is_half": False, "gpu_memory_gib": [32, 12], "ram_gib": 64}
        self.assertEqual(effective_batch({}, "batch_sovits", runtime, "v2ProPlus"), 1)
        self.assertEqual(effective_batch({}, "batch_gpt", runtime, "v4"), 3)

    def test_auto_batch_cpu_and_unknown_vram_use_one(self) -> None:
        for runtime in ({}, {"is_half": False, "gpu_memory_gib": [], "ram_gib": 256},
                        {"resolved_device": {"mode": "cuda", "total_bytes": 0}},
                        {"resolved_device": {"mode": "cpu", "total_bytes": 32 * 1024 ** 3},
                         "gpu_memory_gib": [32], "ram_gib": 256}):
            for key in ("batch_sovits", "batch_gpt"):
                with self.subTest(runtime=runtime, key=key):
                    self.assertEqual(effective_batch({}, key, runtime, "v4"), 1)

    def test_manual_batch_is_independent_of_device_version_and_precision(self) -> None:
        for version in ("v2ProPlus", "v4", "v5dev", "v5turbo"):
            for half in (True, False):
                for mode in ("cpu", "cuda"):
                    for precision in ("16-mixed", "bf16-mixed", "32", "32-true"):
                        with self.subTest(version=version, half=half, mode=mode, precision=precision):
                            params = {"batch_sovits": 7, "batch_gpt": 9, "gpt_precision": precision}
                            runtime = {"is_half": half, "resolved_device": {
                                "mode": mode, "total_bytes": 8 * 1024 ** 3}}
                            before = copy.deepcopy((params, runtime))
                            self.assertEqual(effective_batch(params, "batch_sovits", runtime, version), 7)
                            self.assertEqual(effective_batch(params, "batch_gpt", runtime, version), 9)
                            self.assertEqual((params, runtime), before)

    def test_explicit_gpt_precision_preserves_batch_and_epoch_target(self) -> None:
        request = self.request("v4", "gpt_train")
        request["parameters"].update(batch_gpt=4, gpt_epochs=20, gpt_precision="32")
        config = build_training_config(request, self.resolved(), {"is_half": True},
                                       {"train": {"precision": "16-mixed"}})
        self.assertEqual((config["train"]["precision"], config["train"]["batch_size"],
                          config["train"]["epochs"]), ("32", 4, 20))
        request["parameters"]["gpt_precision"] = "unsupported"
        with self.assertRaisesRegex(ValueError, "GPT精度不支持"):
            build_training_config(request, self.resolved(), {"is_half": True}, {"train": {}})

    def test_full_precision_overrides_training_precision(self) -> None:
        for kind in ("sovits_train", "gpt_train"):
            with self.subTest(kind=kind):
                request = self.request(kind=kind)
                request["parameters"].update(batch_sovits=8, batch_gpt=8)
                config = build_training_config(request, self.resolved(), {"is_half": False},
                                               {"train": {"fp16_run": True, "precision": "16-mixed"},
                                                "data": {}, "model": {}})
                self.assertEqual(config["train"]["batch_size"], 8)
                if kind == "sovits_train":
                    self.assertFalse(config["train"]["fp16_run"])
                else:
                    self.assertEqual(config["train"]["precision"], "32")


class ArtifactValidationTests(BackendFixture):
    def setUp(self) -> None:
        super().setUp()
        self.wav("b.wav")
        self.annotation.write_text("a.wav|测试|JP|テスト一。\nb.wav|测试|JP|テスト二。\n", encoding="utf-8")
        self.samples = read_samples(str(self.annotation), str(self.audio), "v2ProPlus")
        self.output = self.root / "dataset_artifacts"
        self.output.mkdir()

    def artifact(self, relative: str, contents: bytes = b"test-only feature") -> Path:
        path = self.output / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(contents)
        return path

    def text_table(self) -> Path:
        return self.artifact("2-name2text.txt", b"a.wav\tk a\t[1, 1]\ttext one\nb.wav\tk a\t[1, 1]\ttext two\n")

    def feature_files(self, version: str = "v2ProPlus") -> None:
        for sample in self.samples:
            self.artifact("4-cnhubert/" + sample["name"] + ".pt")
            target = self.output / "5-wav32k" / sample["name"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.audio / sample["name"], target)
            if "Pro" in version:
                self.artifact("7-sv_cn/" + sample["name"] + ".pt")

    def semantic_table(self) -> Path:
        return self.artifact("6-name2semantic.tsv", b"item_name\tsemantic_audio\na.wav\t1 2 3\nb.wav\t4 5 6\n")

    def test_1a_requires_exact_samples_and_not_only_matching_row_count(self) -> None:
        table = self.text_table()
        self.assertEqual(validate_dataset("1a", self.output, self.samples, "v2ProPlus"), [str(table)])
        for contents in (
            b"a.wav\tk a\t[1,1]\tone\n",  # One requested sample is missing.
            b"a.wav\tk a\t[1,1]\tone\na.wav\tk a\t[1,1]\ttwo\n",  # Duplicate sample.
            b"a.wav\tk a\t[1,1]\tone\nc.wav\tk a\t[1,1]\ttwo\n",  # Equal row count, wrong names.
            b"a.wav\t\t[1,1]\tone\nb.wav\tk a\t[1,1]\ttwo\n",
        ):
            with self.subTest(contents=contents):
                table.write_bytes(contents)
                with self.assertRaises(ValueError):
                    validate_dataset("1a", self.output, self.samples, "v2ProPlus")

    def test_1a_requires_bert_only_for_chinese_samples(self) -> None:
        self.text_table()
        samples = copy.deepcopy(self.samples)
        samples[0]["language"] = "zh"
        with self.assertRaises(ValueError):
            validate_dataset("1a", self.output, samples, "v2ProPlus")
        bert = self.artifact("3-bert/a.wav.pt")
        self.assertIn(str(bert), validate_dataset("1a", self.output, samples, "v2ProPlus"))

    def test_1b_checks_every_wav_ssl_and_pro_embedding(self) -> None:
        self.feature_files()
        artifacts = validate_dataset("1b", self.output, self.samples, "v2ProPlus")
        self.assertEqual(len(artifacts), 6)
        missing = self.output / "7-sv_cn/b.wav.pt"
        missing.unlink()
        with self.assertRaisesRegex(ValueError, "Pro"):
            validate_dataset("1b", self.output, self.samples, "v2ProPlus")
        # v2's successful check does not require Pro embeddings.
        self.assertEqual(len(validate_dataset("1b", self.output, self.samples, "v2")), 4)
        (self.output / "4-cnhubert/a.wav.pt").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "4-cnhubert"):
            validate_dataset("1b", self.output, self.samples, "v2")

    def test_1b_rejects_wrong_sample_rate_and_invalid_wav(self) -> None:
        self.feature_files("v2")
        target = self.output / "5-wav32k/a.wav"
        with wave.open(str(target), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(16000)
            output.writeframes(b"\x01\x00" * 100)
        with self.assertRaises(ValueError):
            validate_dataset("1b", self.output, self.samples, "v2")
        target.write_bytes(b"invalid wav")
        with self.assertRaises((ValueError, wave.Error, EOFError)):
            validate_dataset("1b", self.output, self.samples, "v2")

    def test_extra_feature_files_do_not_pass_with_complete_expected_files(self) -> None:
        self.text_table()
        self.feature_files()
        for stage, relative, contents in (
            ("1a", "3-bert/unrelated.wav.pt", b"extra feature"),
            ("1b", "4-cnhubert/unrelated.wav.pt", b"extra feature"),
            ("1b", "5-wav32k/unrelated.wav", b"extra wav"),
            ("1b", "7-sv_cn/unrelated.wav.pt", b"extra feature"),
        ):
            with self.subTest(relative=relative):
                extra = self.artifact(relative, contents)
                with self.assertRaises(ValueError):
                    validate_dataset(stage, self.output, self.samples, "v2ProPlus")
                extra.unlink()

    def test_1c_requires_header_exact_samples_and_valid_tokens(self) -> None:
        table = self.semantic_table()
        self.assertEqual(validate_dataset("1c", self.output, self.samples, "v2"), [str(table)])
        for contents in (
            b"a.wav\t1 2\nb.wav\t3 4\n",  # Missing header.
            b"item_name\tsemantic_audio\na.wav\t1 2\na.wav\t3 4\n",  # Duplicate.
            b"item_name\tsemantic_audio\na.wav\t1 2\nc.wav\t3 4\n",  # Wrong equal-size set.
            b"item_name\tsemantic_audio\na.wav\t\nb.wav\t3 4\n",
            b"item_name\tsemantic_audio\na.wav\t-1\nb.wav\t3 4\n",
            b"item_name\tsemantic_audio\na.wav\t1024\nb.wav\t3 4\n",
            b"item_name\tsemantic_audio\na.wav\tx\nb.wav\t3 4\n",
        ):
            with self.subTest(contents=contents):
                table.write_bytes(contents)
                with self.assertRaises(ValueError):
                    validate_dataset("1c", self.output, self.samples, "v2")

    def test_all_requires_each_stage(self) -> None:
        self.text_table()
        self.feature_files()
        semantic = self.semantic_table()
        self.assertEqual(len(validate_dataset("all", self.output, self.samples, "v2ProPlus")), 8)
        semantic.unlink()
        with self.assertRaises(ValueError):
            validate_dataset("all", self.output, self.samples, "v2ProPlus")

    def test_exports_must_be_new_nonempty_and_have_checkpoints(self) -> None:
        for kind, suffix in (("sovits_train", ".pth"), ("gpt_train", ".ckpt")):
            with self.subTest(kind=kind):
                model = self.root / kind
                exports = model / "exports"
                checkpoints = model / "checkpoints"
                exports.mkdir(parents=True)
                checkpoints.mkdir()
                with self.assertRaises(ValueError):
                    validate_fresh_exports(model, kind, after_timestamp=2000)
                exported = exports / ("final" + suffix)
                checkpoint = checkpoints / ("final" + suffix)
                for path in (exported, checkpoint):
                    path.write_bytes(b"test-only placeholder")
                    os.utime(path, (1000, 1000))
                with self.assertRaises(ValueError):
                    validate_fresh_exports(model, kind, after_timestamp=2000)
                os.utime(exported, (3000, 3000))
                with self.assertRaises(ValueError):
                    validate_fresh_exports(model, kind, after_timestamp=2000)
                os.utime(checkpoint, (3000, 3000))
                self.assertEqual(validate_fresh_exports(model, kind, after_timestamp=2000),
                                 ([str(exported)], [str(checkpoint)]))
                exported.write_bytes(b"")
                with self.assertRaises(ValueError):
                    validate_fresh_exports(model, kind, after_timestamp=2000)


class ShardMergeTests(BackendFixture):
    """Exercise the real merge path with child execution replaced by a fixture."""

    def setUp(self) -> None:
        super().setUp()
        self.wav("b.wav")
        self.annotation.write_text("a.wav|测试|JP|テスト一。\nb.wav|测试|JP|テスト二。\n", encoding="utf-8")
        self.samples = read_samples(str(self.annotation), str(self.audio), "v2ProPlus")
        for sample in self.samples:
            sample["sha256"] = file_hash(sample["path"])
        self.output = self.project / "dataset_artifacts"
        self.output.mkdir()
        self.worker_dir = self.project / "worker_task"
        self.worker_dir.mkdir()
        self.resolved = {
            "dataset_dir": str(self.output), "gpu_1a": "0-1", "gpu_1c": "0-1",
            "bert_path": "fixture_bert", "ssl_path": "fixture_ssl", "pretrained_g": "fixture_g",
            "template": str(self.gsv / "GPT_SoVITS/configs/s2v2ProPlus.json"),
            "model_dir": str(self.project / "mock_models"), "gpu_sovits": "0", "pretrained_d": "",
            "sv_path": "fixture_sv", "runtime_python": "not_executed",
        }

    def stage(self, name: str, shards: dict[int, str]) -> dict:
        prefix, suffix = ("2-name2text-", ".txt") if name == "1a" else ("6-name2semantic-", ".tsv")
        task_dir = self.worker_dir / uuid.uuid4().hex
        task_dir.mkdir()
        request_path = task_dir / "request.json"
        request_path.write_text(json.dumps(self.request(kind="dataset_" + name)), encoding="utf-8")
        worker = Worker(request_path)
        if name == "1c":
            for sample in self.samples:
                for relative in ("4-cnhubert", "7-sv_cn"):
                    target = self.output / relative / (sample["name"] + ".pt")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"test-only feature")
                wav = self.output / "5-wav32k" / sample["name"]
                wav.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(sample["path"], wav)

        def produce_only_fixture_shards(*unused, **kwargs):
            directory = Path(unused[2]["opt_dir"])
            for part, text in shards.items():
                (directory / f"{prefix}{part}{suffix}").write_text(text, encoding="utf-8")

        def static_artifacts(stage, directory, samples, version, tensors=False):
            return validate_dataset(stage, directory, samples, version, tensors=False)

        manifest = {"dataset_id": "merge_fixture", "stages": {}}
        with patch.object(worker, "run_children", side_effect=produce_only_fixture_shards), \
                patch.object(worker, "emit"), \
                patch("voicepack_backend.worker.validate_dataset", side_effect=static_artifacts):
            worker.dataset_stage(name, self.resolved, self.samples, self.root / "overlay",
                                 {}, {"is_half": False}, manifest)
        return manifest

    def test_two_1a_shards_merge_only_when_sample_set_is_complete(self) -> None:
        for shards in (
            {0: "a.wav\tk a\t[1,1]\tone\n"},  # Missing actual partition 1.
            {0: "a.wav\tk a\t[1,1]\tone\n", 1: "a.wav\tk a\t[1,1]\ttwo\n"},
            {0: "a.wav\tk a\t[1,1]\tone\n", 1: "unrelated.wav\tk a\t[1,1]\ttwo\n"},
        ):
            with self.subTest(shards=shards), self.assertRaises(ValueError):
                self.stage("1a", shards)
        manifest = self.stage("1a", {0: "a.wav\tk a\t[1,1]\tone\n", 1: "b.wav\tk a\t[1,1]\ttwo\n"})
        self.assertTrue(manifest["stages"]["1a"]["validated"])
        self.assertEqual(set(line.split("\t")[0] for line in
                             (self.output / "2-name2text.txt").read_text().splitlines()), {"a.wav", "b.wav"})

    def test_two_1c_shards_have_one_header_and_current_samples(self) -> None:
        manifest = self.stage("1c", {0: "a.wav\t1 2 3\n", 1: "b.wav\t4 5 6\n"})
        text = (self.output / "6-name2semantic.tsv").read_text()
        self.assertEqual(text.count("item_name\tsemantic_audio"), 1)
        self.assertTrue(manifest["stages"]["1c"]["validated"])
        with self.assertRaises(ValueError):
            self.stage("1c", {0: "a.wav\t1 2 3\n", 1: "a.wav\t4 5 6\n"})


class TrainingLoaderPreflightTests(unittest.TestCase):
    """Loader/sampler dispatch using explicit substitutes, without training."""

    def check(self, version: str, kind: str, accepted: list[str], effective_count: int, *,
              sampler_length: int | None = None, sampler_buckets: list[list[int]] | None = None,
              batch_size: int = 1, dpo: bool = False, devices: int = 1) -> tuple[dict, list]:
        calls = []
        self.sampler_calls = []
        sampler_calls = self.sampler_calls

        class FakeDataset:
            def __init__(self, *args, **kwargs):
                calls.append((args, kwargs))
                self.audiopaths_sid_text = [(accepted[index % len(accepted)], "phones")
                                           for index in range(effective_count)] if accepted else []

            def __len__(self):
                return effective_count

            def __get_item_names__(self):
                return accepted

        class FakeSampler:
            def __init__(self, dataset, *args, **kwargs):
                sampler_calls.append((args, kwargs))
                self.buckets = (sampler_buckets if sampler_buckets is not None else
                                [list(range(len(dataset.audiopaths_sid_text)))])

            def __len__(self):
                if sampler_length is not None:
                    return sampler_length
                divisor = devices if kind == "gpt_train" else devices * batch_size
                return math.ceil(effective_count / divisor)

        audio_module = ModuleType("module.data_utils")
        audio_module.TextAudioSpeakerLoader = FakeDataset
        audio_module.TextAudioSpeakerLoaderV4 = FakeDataset
        audio_module.DistributedBucketSampler = FakeSampler
        gpt_module = ModuleType("AR.data.dataset")
        gpt_module.Text2SemanticDataset = FakeDataset
        gpt_sampler_module = ModuleType("AR.data.bucket_sampler")
        gpt_sampler_module.DistributedBucketSampler = FakeSampler
        utils = ModuleType("utils")
        utils.HParams = lambda **data: SimpleNamespace(
            data=SimpleNamespace(**data["data"]), model=SimpleNamespace(**data["model"]),
            train=SimpleNamespace(**data["train"]))
        spec = {"request": {"kind": kind, "gsv_version": version}, "overlay": "/test_only_overlay",
                "num_devices": devices,
                "config": {"data": {"max_sec": 54, "pad_val": 1024}, "model": {"version": version},
                           "train": {"batch_size": batch_size, "if_dpo": dpo},
                           "train_phoneme_path": "text.txt", "train_semantic_path": "semantic.tsv"},
                "samples": [{"name": "a.wav"}, {"name": "b.wav"}]}
        with patch.dict(sys.modules, {"module.data_utils": audio_module, "AR.data.dataset": gpt_module,
                                      "AR.data.bucket_sampler": gpt_sampler_module,
                                      "utils": utils}), patch.object(sys, "path", list(sys.path)), \
                patch.dict(os.environ):
            result = validate_training_data(spec)
        return result, calls

    def test_sovits_uses_the_selected_versions_real_loader_branch(self) -> None:
        for version in ("v4", "v2ProPlus", "v5dev", "v5turbo"):
            with self.subTest(version=version):
                result, calls = self.check(version, "sovits_train", ["a.wav"], 100)
                if version in ("v4", "v5dev", "v5turbo"):
                    self.assertTrue(result["loader"].endswith("TextAudioSpeakerLoaderV4"))
                    self.assertEqual(calls[0][1], {})
                else:
                    self.assertTrue(result["loader"].endswith("TextAudioSpeakerLoader"))
                    self.assertEqual(calls[0][1], {"version": version})
                self.assertEqual(result["accepted_unique_count"], 1)
                self.assertEqual(result["effective_training_count"], 100)
                self.assertEqual(result["loader_item_count"], 100)
                self.assertEqual(result["rejected_samples"], ["b.wav"])
                args, kwargs = self.sampler_calls[0]
                self.assertEqual(args[0], 1)
                self.assertEqual(args[1][0], 32)
                self.assertEqual(args[1][-1], 1000 if version in ("v4", "v5dev", "v5turbo") else 1900)
                self.assertEqual(kwargs, {"num_replicas": 1, "rank": 0, "shuffle": True})

    def test_gpt_preserves_actual_filtering_and_small_dataset_repetition(self) -> None:
        result, calls = self.check("v2ProPlus", "gpt_train", ["a.wav", "a.wav"], 100)
        self.assertEqual(calls[0], (("text.txt", "semantic.tsv"), {"max_sec": 54, "pad_val": 1024}))
        self.assertEqual((result["input_sample_count"], result["accepted_unique_count"],
                          result["effective_training_count"]), (2, 1, 100))
        self.assertEqual(result["accepted_samples"], ["a.wav"])
        self.assertEqual(result["rejected_samples"], ["b.wav"])

    def test_sovits_requires_nonempty_sampler_and_reports_only_bucket_items(self) -> None:
        with self.assertRaisesRegex(ValueError, "没有可训练批次"):
            self.check("v4", "sovits_train", ["a.wav", "b.wav"], 100, sampler_length=0)
        result, _ = self.check("v2ProPlus", "sovits_train", ["a.wav", "b.wav"], 100,
                               sampler_buckets=[[0, 2, 4]], sampler_length=1, batch_size=3)
        self.assertEqual((result["loader_item_count"], result["effective_training_count"],
                          result["accepted_unique_count"]), (100, 3, 1))
        self.assertEqual(result["accepted_samples"], ["a.wav"])
        self.assertEqual(result["rejected_samples"], ["b.wav"])
        self.assertEqual((result["effective_batch_size"], result["batches_per_device_per_epoch"],
                          result["num_devices"]), (3, 1, 1))

    def test_gpt_requires_five_batches_per_device_and_applies_dpo_and_clamp(self) -> None:
        with self.assertRaisesRegex(ValueError, "每张GPU每轮只有4批"):
            self.check("v2ProPlus", "gpt_train", ["a.wav", "b.wav"], 4)
        result, _ = self.check("v2ProPlus", "gpt_train", ["a.wav", "b.wav"], 5)
        self.assertEqual((result["effective_batch_size"], result["batches_per_device_per_epoch"]), (1, 5))

        result, _ = self.check("v2ProPlus", "gpt_train", ["a.wav", "b.wav"], 40,
                               batch_size=8, dpo=True, devices=2)
        self.assertEqual(self.sampler_calls[0], ((), {"num_replicas": 2, "rank": 0, "batch_size": 4}))
        self.assertEqual((result["effective_batch_size"], result["batches_per_device_per_epoch"],
                          result["num_devices"]), (4, 5, 2))

        result, _ = self.check("v2ProPlus", "gpt_train", ["a.wav", "b.wav"], 21, batch_size=100)
        self.assertEqual(result["effective_batch_size"], 5)
        self.assertEqual(result["batches_per_device_per_epoch"], 5)

    def test_empty_too_small_or_foreign_sample_sets_are_rejected(self) -> None:
        for accepted, count in (([], 0), (["a.wav"], 1), (["unrelated.wav"], 100)):
            with self.subTest(accepted=accepted, count=count), self.assertRaises(ValueError):
                self.check("v2ProPlus", "gpt_train", accepted, count)


class BaseArchitectureGateTests(unittest.TestCase):
    def check(self, version: str, missing: list[str], unexpected: list[str]) -> dict:
        class FakeModel:
            def __init__(self, *args, **kwargs):
                pass

            def load_state_dict(self, values, strict=False):
                return SimpleNamespace(missing_keys=missing, unexpected_keys=unexpected)

        torch_module = ModuleType("torch")
        torch_module.set_num_threads = lambda count: None
        torch_module.is_tensor = lambda value: False  # This architecture fixture uses scalar keys only.
        models = ModuleType("module.models")
        models.SynthesizerTrn = models.SynthesizerTrnV3 = models.MultiPeriodDiscriminator = FakeModel
        checkpoints = ModuleType("process_ckpt")
        checkpoints.load_sovits_new = lambda path: {"weight": {"example": 1}}
        utils = ModuleType("utils")
        utils.HParams = lambda **config: SimpleNamespace(
            data=SimpleNamespace(filter_length=2048, hop_length=640, n_speakers=300),
            train=SimpleNamespace(segment_size=20480), model={"version": version})
        with patch.dict(sys.modules, {"torch": torch_module, "module.models": models,
                                      "process_ckpt": checkpoints, "utils": utils}), \
                patch.object(sys, "path", list(sys.path)):
            return verify_weights.verify_base({"kind": "sovits_train", "gsv_version": version}, {},
                                               {"g": "test-only-g.pth"}, Path("test-only-overlay"))

    def test_only_ordinary_g_can_omit_posterior_encoder_keys(self) -> None:
        result = self.check("v2ProPlus", ["enc_q.example"], [])
        self.assertTrue(result["architecture_checked"])
        self.assertEqual(result["records"][0]["allowed_missing"], ["enc_q.example"])
        for version, missing, unexpected in (
            ("v2ProPlus", ["enc_p.example"], []), ("v2ProPlus", [], ["unrelated"]),
            ("v4", ["enc_q.example"], []), ("v4", ["cfm.example"], []),
        ):
            with self.subTest(version=version, missing=missing, unexpected=unexpected), self.assertRaises(ValueError):
                self.check(version, missing, unexpected)

    def test_cli_base_mode_writes_architecture_result_without_export_mode(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            specification = root / "spec.json"
            output = root / "result.json"
            specification.write_text(json.dumps({"mode": "base", "request": {"inputs": {"gsv_root": str(root)}}, "config": {},
                                                  "paths": {"g": "test-only-g"}, "overlay": "test-only-overlay",
                                                  "output": str(output)}), encoding="utf-8")
            with patch.object(sys, "argv", ["verify_weights.py", "--spec", str(specification)]), \
                    patch.object(verify_weights, "verify_base", return_value={"validated": True,
                                                                                "architecture_checked": True}) as base, \
                    patch.object(verify_weights, "verify") as exports, patch("builtins.print"):
                verify_weights.main()
            base.assert_called_once()
            exports.assert_not_called()
            self.assertTrue(json.loads(output.read_text())["architecture_checked"])


class WorkerProgressTests(unittest.TestCase):
    def test_lightning_zero_based_epoch_progress_and_unknown_lines(self) -> None:
        epoch, fraction = gpt_epoch_progress("Epoch 0: 42%| training", 4)
        self.assertEqual(epoch, 1)
        self.assertAlmostEqual(fraction, .105)
        self.assertEqual(gpt_epoch_progress("Epoch 1: 50%", 4), (2, .375))
        self.assertEqual(gpt_epoch_progress("Epoch 3: 100%", 4), (4, 1.0))
        for line, total in (("unknown", 4), ("Epoch 4: 25%", 4), ("Epoch 1: 101%", 4),
                            ("Epoch 0: 50%", 0), ("Epoch 0: .%", 4)):
            with self.subTest(line=line, total=total):
                self.assertIsNone(gpt_epoch_progress(line, total))


class WorkerPipeTests(unittest.TestCase):
    """Exercise inherited-pipe handling without starting any real processes."""

    def run_fixture(self, exit_code: int, readers_alive: bool) -> tuple[list, SimpleNamespace]:
        logs = []
        process = SimpleNamespace(stdout=io.StringIO("first line\nlast line\n"),
                                  stderr=io.StringIO("last stderr\n"),
                                  poll=lambda: exit_code, wait=lambda **kwargs: exit_code)

        class FakeReader:
            def __init__(self, target, args, daemon):
                self.target, self.args = target, args

            def start(self):
                if not readers_alive:
                    self.target(*self.args)

            def is_alive(self):
                return readers_alive

        worker = SimpleNamespace(task_dir=Path("test-only-task"), child_processes=[],
                                 log_path=Path("test-only-task/worker.log"),
                                 request={"kind": "dataset_1a"}, last_checkpoints=[],
                                 check_cancel=lambda: None, checkpoint_data=lambda: {},
                                 log=lambda line, stream: logs.append((stream, line)))
        with patch("voicepack_backend.worker.subprocess.Popen", return_value=process), \
                patch("voicepack_backend.worker.threading.Thread", FakeReader), \
                patch("voicepack_backend.worker.time.monotonic", side_effect=[100., 101.01]):
            try:
                Worker.run_children(worker, [(["test-only-script.py"], {})], "not-executed", {})
            finally:
                self.assertEqual(worker.child_processes, [])
                process.stdout.close()
                process.stderr.close()
        return logs, worker

    def test_nonzero_exit_with_inherited_live_pipe_fails_after_grace_period(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "日志管道仍由子孙进程占用"):
            self.run_fixture(7, readers_alive=True)

    def test_successful_exit_drains_the_final_stdout_and_stderr_lines(self) -> None:
        logs, _ = self.run_fixture(0, readers_alive=False)
        self.assertEqual(logs, [("stdout", "first line"), ("stdout", "last line"),
                                ("stderr", "last stderr")])


class SourceOverlayTests(unittest.TestCase):
    def test_sovits_last_epoch_saves_when_interval_exceeds_epochs(self) -> None:
        for script, original_path in (
            ("s2_train.py", '"%s/logs_s2_%s" % (hps.data.exp_dir, hps.model.version)'),
            ("s2_train_v3_lora.py", '"%s/logs_s2_%s_lora_%s" % (hps.data.exp_dir, hps.model.version, hps.train.lora_rank)'),
        ):
            with self.subTest(script=script):
                source = (
                    "logger = utils.get_logger(hps.data.exp_dir)\n"
                    f"save_root = {original_path}\n"
                    "if epoch % hps.train.save_every_epoch == 0 and rank == 0:\n"
                    "    checkpoint()\n"
                    "    if rank == 0 and hps.train.if_save_every_weights == True:\n"
                    "        export()\n"
                )
                adapted = patched_source("GPT_SoVITS/" + script, source, Path("gsv"))
                namespace = {
                    "utils": SimpleNamespace(get_logger=lambda path: path),
                    "hps": SimpleNamespace(data=SimpleNamespace(exp_dir="dataset"),
                                           model=SimpleNamespace(version="v4"),
                                           s2_ckpt_dir="model/checkpoints",
                                           train=SimpleNamespace(save_every_epoch=10, epochs=3,
                                                                 if_save_every_weights=False, lora_rank=32)),
                    "rank": 0,
                }
                checkpoints, exports = [], []
                namespace.update(checkpoint=lambda: checkpoints.append(namespace["epoch"]),
                                 export=lambda: exports.append(namespace["epoch"]))
                for epoch in range(1, 4):
                    namespace["epoch"] = epoch
                    exec(compile(adapted, script, "exec"), namespace)
                self.assertEqual(checkpoints, [3])
                self.assertEqual(exports, [3])
                self.assertEqual(namespace["save_root"], "model/checkpoints")
                self.assertEqual(namespace["logger"], "model/checkpoints")
                self.assertIn("hps.data.exp_dir", source)  # The source passed by callers stays intact.

    def test_gpt_last_epoch_exports_when_intermediate_exports_disabled(self) -> None:
        source = (
            "if self._every_n_epochs >= 1 and (trainer.current_epoch + 1) % self._every_n_epochs == 0:\n"
            "    checkpoint()\n"
            "    if self.if_save_every_weights == True:\n"
            "        export()\n"
        )
        adapted = patched_source("GPT_SoVITS/s1_train.py", source, Path("gsv"))
        namespace = {
            "self": SimpleNamespace(_every_n_epochs=10, if_save_every_weights=False,
                                     config={"train": {"epochs": 3}}),
            "trainer": SimpleNamespace(current_epoch=0),
        }
        checkpoints, exports = [], []
        namespace.update(checkpoint=lambda: checkpoints.append(namespace["trainer"].current_epoch + 1),
                         export=lambda: exports.append(namespace["trainer"].current_epoch + 1))
        for epoch in range(3):
            namespace["trainer"].current_epoch = epoch
            exec(compile(adapted, "s1_train.py", "exec"), namespace)
        self.assertEqual(checkpoints, [3])
        self.assertEqual(exports, [3])

    def test_changed_adapter_anchor_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "适配位置"):
            patched_source("GPT_SoVITS/s2_train.py", "# unrelated source\n", Path("gsv"))

    def test_installed_bundle_overlay_is_syntactically_valid_and_read_only(self) -> None:
        gsv = get_tool_paths().gsv_root
        if not gsv.is_dir():
            self.skipTest("The fixed local GSV bundle is not installed on this test machine")
        for relative in ("GPT_SoVITS/s2_train.py", "GPT_SoVITS/s2_train_v3_lora.py",
                         "GPT_SoVITS/s1_train.py", "GPT_SoVITS/text/chinese2.py",
                         "GPT_SoVITS/text/g2pw/onnx_api.py"):
            with self.subTest(relative=relative):
                path = gsv / relative
                original = path.read_bytes()
                adapted = patched_source(relative, original.decode("utf-8-sig"), gsv)
                ast.parse(adapted, filename=relative)
                self.assertEqual(path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
