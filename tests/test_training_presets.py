"""Lightweight global-default checks; no device probe, model or training."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.app_settings import AppSettingsConflict, AppSettingsError, AppSettingsStore
from voicepack_backend.training_presets import (PRESET_VERSIONS, TrainingPresetError,
    normalize_training_presets, preset_parameter_definitions, program_training_defaults,
    recommended_batch)
from voicepack_ui.training_drafts import (TrainingDraftStore, default_profile,
    default_v5_profile, new_document, new_training_profile)


class TrainingPresetsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / "中文 空格"
        self.store = AppSettingsStore(self.root / "user_data")

    def save(self, overrides):
        current = self.store.load()
        return self.store.save_training_presets(overrides, expected_revision=current["revision"])

    def test_ranges_defaults_and_only_supported_training_versions(self):
        self.assertEqual(PRESET_VERSIONS, ("v2ProPlus", "v4", "v5dev", "v5turbo"))
        for version in PRESET_VERSIONS:
            with self.subTest(version=version):
                definitions = preset_parameter_definitions(version)
                old = default_v5_profile(version) if version.startswith("v5") else default_profile(version)
                self.assertEqual(program_training_defaults(version),
                                 {key: old[key] for key in definitions})
                self.assertEqual(definitions["sovits_epochs"]["maximum"],
                                 25 if version == "v2ProPlus" else 16)
                self.assertEqual(definitions["batch_gpt"]["maximum"], 40)
        for version in ("v1", "v2", "v2Pro", "v3", "unknown"):
            with self.assertRaises(TrainingPresetError):
                normalize_training_presets({version: {"gpt_epochs": 15}})

    def test_persistence_preserves_profile_general_language_and_future_fields(self):
        first = self.store.load()
        profile = first["profile"]
        profile["name"] = "测试名称"
        first = self.store.save(profile, expected_revision=first["revision"])
        first = self.store.save_general({"project_parent": str(self.root / "未来项目")},
                                       ui_language="ja", expected_revision=first["revision"])
        first["compatible_extension"] = {"keep": True}
        self.store.path.write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")
        self.store.load()
        saved = self.save({"v4": {"gpt_epochs": 20, "batch_gpt": 3}})
        reopened = AppSettingsStore(self.store.directory).load()
        self.assertEqual(reopened, saved)
        for key in ("profile", "general", "ui_language", "compatible_extension"):
            self.assertEqual(saved[key], first[key])
        self.assertEqual(self.store.training_preset("v4", saved)["gpt_epochs"], 20)
        self.assertIsNone(self.store.training_preset("v5dev", saved)["batch_gpt"])

    def test_reset_is_per_group_and_keeps_other_overrides(self):
        saved = self.save({"v4": {"gpt_epochs": 20}, "v5dev": {"gpt_epochs": 25}})
        edited = copy.deepcopy(saved["training_presets"])
        edited["v4"] = {}
        saved = self.store.save_training_presets(edited, expected_revision=saved["revision"])
        self.assertEqual(self.store.training_preset("v4", saved)["gpt_epochs"], 15)
        self.assertEqual(self.store.training_preset("v5dev", saved)["gpt_epochs"], 25)

    def test_invalid_override_does_not_write_or_ignore_parameters(self):
        self.save({"v4": {"gpt_epochs": 20}})
        before = self.store.path.read_bytes()
        for values in ({"gpt_epochs": True}, {"batch_gpt": 0}, {"batch_gpt": 41},
                       {"sovits_epochs": 17}, {"gpt_epochs": 1}, {"gpt_save_every": 51},
                       {"invented_parameter": 1}, {"gpt_epochs": None}):
            with self.subTest(values=values), self.assertRaises(AppSettingsError):
                self.save({"v4": values})
            self.assertEqual(self.store.path.read_bytes(), before)

    def test_concurrent_save_rejected_without_overwriting_newer_document(self):
        current = self.store.load()
        other = AppSettingsStore(self.store.directory)
        other.load()
        saved = other.save_training_presets({"v4": {"gpt_epochs": 25}},
                                             expected_revision=current["revision"])
        with self.assertRaises(AppSettingsConflict):
            self.store.save_training_presets({"v4": {"gpt_epochs": 20}},
                                             expected_revision=current["revision"])
        self.assertEqual(AppSettingsStore(self.store.directory).load(), saved)

    def test_failed_atomic_save_retains_previous_settings_and_caller_input(self):
        current = self.save({"v4": {"gpt_epochs": 20}})
        before = self.store.path.read_bytes()
        edited = {"v4": {"gpt_epochs": 25}}
        with patch("voicepack_backend.app_settings.write_json", side_effect=OSError("fixture denied")):
            with self.assertRaisesRegex(AppSettingsError, "fixture denied"):
                self.store.save_training_presets(edited, expected_revision=current["revision"])
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(edited, {"v4": {"gpt_epochs": 25}})

    def test_new_profile_reads_preset_once_and_program_defaults_stay_pure(self):
        self.save({version: {"gpt_epochs": 21, "batch_sovits": 2} for version in PRESET_VERSIONS})
        for version in PRESET_VERSIONS:
            profile = new_training_profile(version, settings_store=self.store)
            self.assertEqual(profile["gpt_epochs"], 21)
            self.assertEqual(profile["batch_sovits"], 2)
        self.assertEqual(default_profile("v4")["gpt_epochs"], 15)
        self.assertEqual(default_v5_profile("v5turbo")["gpt_epochs"], 15)
        explicit = {**new_training_profile("v4", settings_store=self.store), "gpt_epochs": 30}
        self.assertEqual(explicit["gpt_epochs"], 30)

    def test_saved_draft_load_never_applies_global_overrides_or_rewrites_file(self):
        config = {"name": "训练测试", "language": "jp", "project_id": "project-123",
                  "speakers": [{"id": "speaker-123", "name": "甲"}]}
        self.save({"v4": {"gpt_epochs": 25}})
        project = self.root / "项目"
        project.mkdir(parents=True)
        # Empty/missing fields in an existing profile are historical program
        # defaults, not permission to inject a new global preset.
        draft = new_document(config)
        draft["speakers"]["speaker-123"]["profiles"]["v4"] = {"sovits_epochs": 3}
        store = TrainingDraftStore(project, config)
        store.save(draft)
        before = store.path.read_bytes()
        loaded = store.load()
        self.assertEqual(loaded["speakers"]["speaker-123"]["profiles"]["v4"], {"sovits_epochs": 3})
        self.assertEqual(store.path.read_bytes(), before)

    def test_workspace_profile_creation_freezes_global_but_existing_empty_profile_does_not(self):
        from voicepack_ui.training_workspace import TrainingWorkspace
        config = {"speakers": [{"id": "speaker-123", "name": "甲"}]}
        document = new_document(config)
        fake = SimpleNamespace(document=document, _speaker_id="speaker-123",
            v5_document={"speakers": {"speaker-123": {"profiles": {}}}})
        fake._speaker_data = lambda: document["speakers"]["speaker-123"]
        def create(version):
            return new_training_profile(version, settings_store=self.store)
        self.save({"v4": {"gpt_epochs": 21}, "v5dev": {"gpt_epochs": 23}})
        with patch("voicepack_ui.training_workspace.new_training_profile", side_effect=create):
            self.assertEqual(TrainingWorkspace._profile(fake, "v4")["gpt_epochs"], 21)
            self.assertEqual(TrainingWorkspace._profile(fake, "v5dev")["gpt_epochs"], 23)
            self.save({"v4": {"gpt_epochs": 30}, "v5dev": {"gpt_epochs": 31}})
            self.assertEqual(TrainingWorkspace._profile(fake, "v4")["gpt_epochs"], 21)
            self.assertEqual(TrainingWorkspace._profile(fake, "v5dev")["gpt_epochs"], 23)
            fake._speaker_data()["profiles"]["v2ProPlus"] = {}
            self.assertEqual(TrainingWorkspace._profile(fake, "v2ProPlus")["gpt_epochs"], 15)

    def test_auto_batch_uses_current_policy_without_device_discovery(self):
        self.assertIsNone(recommended_batch("v4", "gpt"))
        self.assertEqual(recommended_batch("v4", "gpt", {"resolved_device": {"mode": "cpu"}}), 1)
        runtime = {"resolved_device": {"mode": "cuda", "total_bytes": 24 * 1024 ** 3}}
        self.assertEqual(recommended_batch("v4", "gpt", runtime), 6)
        self.assertEqual(recommended_batch("v5turbo", "sovits", runtime), 3)

    def test_new_preset_values_reach_real_config_builder_and_frozen_request_is_unchanged(self):
        from voicepack_backend.configuration import build_training_config
        self.save({version: {"gpt_epochs": 21, "gpt_save_every": 3, "batch_gpt": 2,
                             "sovits_epochs": 4, "sovits_save_every": 2, "batch_sovits": 1}
                   for version in PRESET_VERSIONS})
        resolved = {"dataset_dir": str(self.root / "dataset"), "model_dir": str(self.root / "models"),
                    "pretrained_g": "g", "pretrained_d": "d", "pretrained_gpt": "gpt",
                    "gpu_sovits": "0"}
        for version in PRESET_VERSIONS:
            parameters = new_training_profile(version, settings_store=self.store)
            request = {"gsv_version": version, "parameters": parameters, "speaker_id": "speaker-123"}
            frozen = copy.deepcopy(request)
            for kind in ("gpt_train", "sovits_train"):
                request["kind"] = kind
                config = build_training_config(request, resolved, {}, {"train": {}, "data": {}, "model": {}})
                expected = (21, 3, 2) if kind == "gpt_train" else (4, 2, 1)
                save_key = "save_every_n_epoch" if kind == "gpt_train" else "save_every_epoch"
                self.assertEqual((config["train"]["epochs"], config["train"][save_key],
                                  config["train"]["batch_size"]), expected)
            self.assertEqual(request["parameters"], frozen["parameters"])
        previous = copy.deepcopy(request)
        self.save({"v5turbo": {"gpt_epochs": 30}})
        self.assertEqual(request, previous, "A changed global preset must not rewrite a frozen request")


if __name__ == "__main__":
    unittest.main()
