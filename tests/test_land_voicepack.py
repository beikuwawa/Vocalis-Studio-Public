"""Small file/transaction tests. WAV fixtures are not real GSV/DSP evidence."""
import copy
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import land_voicepack as land
from voicepack_backend.project_paths import audio_path, project_record
from voicepack_backend.storage import file_hash, read_json, write_json


def template_fixture():
    return {"schema_version": 1, "template_id": "unit-land", "version": 1,
        "source_sha256": "1" * 64, "groups": [{"group_id": "crew_gunner", "name": "单元测试组"}],
        "families": [], "items": [{"item_id": key * 64, "group_id": "crew_gunner",
            "section": "crew", "stem": "fixture_" + key, "filename": "fixture_" + key + ".wav",
            "description": "仅测试字段", "text": "", "family_id": ""} for key in ("a", "b")]}


def pcm(path, seconds=.2, value=1200, rate=8000):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(int(value).to_bytes(2, "little", signed=True) * round(seconds * rate))
    return path


class LandVoicepackTests(unittest.TestCase):
    def setUp(self):
        # Tiny fixtures test store/transactions. Real v13 validation is separately
        # exercised below; production never has a fixture-specific escape.
        validator = patch("voicepack_backend.land_lyrics.validate_land_template", side_effect=lambda value: value)
        validator.start()
        self.addCleanup(validator.stop)
        temporary = tempfile.TemporaryDirectory(prefix="land 单元 空格 ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.project = self.directory / "陆战 项目"
        self.project.mkdir()
        self.pid, self.speaker = "project1", "speaker1"
        write_json(self.project / "project.json", {"schema_version": 1, "layout_version": 1,
            "category": "land", "name": "单元测试", "language": "zh", "project_id": self.pid,
            "speakers": [{"id": self.speaker, "name": "单元说话人"}]})
        self.key, self.second = "a" * 64, "b" * 64
        self.template = template_fixture()
        self.external = pcm(self.directory / "外部 原音频.wav")

    def ensure(self):
        return land.ensure_land_store(self.project, self.pid, self.template)

    def text(self, store, value="实际测试正文"):
        return land.update_land_text(self.project, self.key, value, store["revision"])

    def register(self, store, path=None, kind="external", metadata=None, key=None):
        return land.register_land_source(self.project, key or self.key, path or self.external,
            kind, self.speaker, store["revision"], metadata=metadata)

    def generation(self, store, task="task1"):
        frozen = land.freeze_land_item(store, self.key, overwrite=True)
        request = {"task_id": task, "kind": "inference", "project_id": self.pid,
            "project_path": str(self.project), "speaker_id": self.speaker, "gsv_version": "v5turbo",
            "parameters": {"items": [frozen], "land_context": {"items": [copy.deepcopy(frozen)]},
                "text_lang": "all_zh"}, "inputs": {}}
        audio = pcm(audio_path(self.project, self.speaker, "zh", "generated") / task / "raw.wav")
        inventory = {key: request[key] for key in ("task_id", "project_id", "speaker_id", "gsv_version")}
        inventory.update(checkpoint_protocol=1, land_context=copy.deepcopy(request["parameters"]["land_context"]),
            items=[{"item_id": self.key, "index": frozen["index"],
            "text": frozen["text"], "status": "succeeded", "audio_path": str(audio), "sha256": file_hash(audio)}])
        return request, inventory

    def test_uninitialized_load_is_read_only_and_does_not_create_languages(self):
        store = land.load_land_store(self.project)
        self.assertFalse(store["initialized"])
        self.assertEqual(store["revision"], 0)
        self.assertNotIn("languages", store)
        self.assertFalse(project_record(self.project, land.STORE_NAME).exists())

    def test_initialization_is_idempotent_and_preserves_intentionally_empty_text(self):
        store = self.ensure()
        self.assertEqual(store["order"], [self.key, self.second])
        self.assertEqual(store["items"][self.key]["text"], "")
        self.assertIsNone(land.freeze_land_item(store, self.key))
        edited = self.text(store)
        cleared = self.text(edited, "")
        with patch("voicepack_backend.land_lyrics.load_default_land_template", side_effect=AssertionError("must not reload")):
            again = land.ensure_land_store(self.project, self.pid)
        self.assertEqual(again["revision"], cleared["revision"])
        self.assertEqual(again["items"][self.key]["text_revision"], 3)
        self.assertEqual(again["items"][self.key]["text"], "")

    def test_initialization_missing_marker_preserves_existing_items(self):
        store = self.text(self.ensure(), "用户改过")
        path = project_record(self.project, land.STORE_NAME)
        saved = read_json(path)
        saved.pop("initialized")
        write_json(path, saved)
        actual = land.ensure_land_store(self.project, self.pid, self.template)
        self.assertEqual(actual["items"][self.key]["text"], "用户改过")
        self.assertEqual(actual["revision"], store["revision"])

    def test_partial_corrupt_partition_is_not_reset(self):
        self.ensure()
        path = project_record(self.project, land.STORE_NAME)
        value = read_json(path)
        value["items"].pop(self.second)
        write_json(path, value)
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "缺项"):
            self.ensure()
        self.assertEqual(path.read_bytes(), before)

    def test_matching_order_and_item_deletion_is_still_partial_corruption(self):
        self.ensure()
        path = project_record(self.project, land.STORE_NAME)
        value = read_json(path)
        value["items"].pop(self.second)
        value["order"].remove(self.second)
        write_json(path, value)
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "身份"):
            self.ensure()
        self.assertEqual(path.read_bytes(), before)

    def test_unsupported_template_and_wrong_project_never_commit(self):
        bad = copy.deepcopy(self.template)
        bad["items"].append(copy.deepcopy(bad["items"][0]))
        with self.assertRaisesRegex(ValueError, "重复"):
            land.ensure_land_store(self.project, self.pid, bad)
        with self.assertRaisesRegex(ValueError, "ID"):
            land.ensure_land_store(self.project, "other", self.template)
        self.assertFalse(project_record(self.project, land.STORE_NAME).exists())

    def test_text_revision_cas_empty_and_bad_characters(self):
        store = self.ensure()
        updated = self.text(store, "新正文")
        with self.assertRaisesRegex(ValueError, "修订"):
            self.text(store, "旧回调")
        with self.assertRaisesRegex(ValueError, "无效"):
            self.text(updated, "bad\x00text")
        self.assertEqual(land.load_land_store(self.project)["items"][self.key]["text"], "新正文")
        self.assertEqual(land.freeze_land_item(updated, self.key)["text_revision"], 2)

    def test_whole_table_adoption_one_revision_preserves_audio_and_blank(self):
        store = self.register(self.text(self.ensure(), "原文字"))
        before_audio = copy.deepcopy(store["items"][self.key]["current_audio"])
        parsed = copy.deepcopy(self.template)
        parsed["items"][0]["text"] = "整表确认采用"
        adopted = land.adopt_land_texts(self.project, parsed, store["revision"])
        self.assertEqual(adopted["revision"], store["revision"] + 1)
        self.assertEqual(adopted["text_import_summary"]["changed"], [self.key])
        self.assertEqual(adopted["items"][self.key]["current_audio"], before_audio)
        self.assertEqual(adopted["items"][self.key]["history"], store["items"][self.key]["history"])
        self.assertEqual(adopted["sources"], store["sources"])
        self.assertEqual(adopted["items"][self.key]["status"], "stale")
        self.assertEqual(adopted["items"][self.second]["text"], "")
        self.assertFalse(adopted["items"][self.second]["ready"])

    def test_whole_table_reorder_matches_stable_ids_not_rows(self):
        store = self.ensure()
        parsed = copy.deepcopy(self.template)
        parsed["items"].reverse()
        parsed["items"][0]["text"] = "第二个稳定槽位"
        adopted = land.adopt_land_texts(self.project, parsed, store["revision"])
        self.assertEqual(adopted["order"], store["order"])
        self.assertEqual(adopted["items"][self.second]["text"], "第二个稳定槽位")
        self.assertEqual(adopted["items"][self.key]["text"], "")

    def test_whole_table_stale_revision_or_changed_mapping_not_adopted(self):
        store = self.ensure()
        edited = self.text(store)
        with self.assertRaisesRegex(ValueError, "修订"):
            land.adopt_land_texts(self.project, self.template, store["revision"])
        bad = copy.deepcopy(self.template)
        bad["items"][0]["filename"] = "different.wav"
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        with self.assertRaisesRegex(ValueError, "不一致"):
            land.adopt_land_texts(self.project, bad, edited["revision"])
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)

    def test_whole_table_write_failure_keeps_previous_record(self):
        store = self.ensure()
        parsed = copy.deepcopy(self.template)
        parsed["items"][0]["text"] = "不得假保存"
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        with patch("voicepack_backend.land_voicepack.write_json", side_effect=OSError("table write denied")):
            with self.assertRaisesRegex(OSError, "denied"):
                land.adopt_land_texts(self.project, parsed, store["revision"])
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)

    def test_remember_lyrics_path_internal_relative_external_absolute(self):
        store = self.ensure()
        internal = self.project / "台词" / "用户保存的台词表" / "保存表.xlsx"
        internal.parent.mkdir(parents=True)
        internal.write_bytes(b"path-only fixture, not workbook validation")
        saved = land.remember_land_lyrics_path(self.project, internal, store["revision"])
        self.assertEqual(saved["lyrics_path"], "台词/用户保存的台词表/保存表.xlsx")
        external = self.directory / "用户另存为.xlsx"
        external.write_bytes(b"path-only fixture")
        saved = land.remember_land_lyrics_path(self.project, external, saved["revision"])
        self.assertEqual(saved["lyrics_path"], str(external.resolve()))
        self.assertEqual(land.load_land_store(self.project)["lyrics_path"], str(external.resolve()))

    def test_remember_path_protection_cas_and_write_failure_keep_saved_file(self):
        store = self.ensure()
        original = self.directory / "用户原表.xlsx"
        original.write_bytes(b"original bytes")
        descriptor = read_json(self.project / "project.json")
        descriptor["lyrics"] = {"source_path": str(original)}
        write_json(self.project / "project.json", descriptor)
        with self.assertRaisesRegex(ValueError, "原始"):
            land.remember_land_lyrics_path(self.project, original, store["revision"])
        protected = self.project / "模型" / "不得写入.xlsx"
        protected.parent.mkdir()
        protected.write_bytes(b"protected bytes")
        with self.assertRaisesRegex(ValueError, "组件|资源"):
            land.remember_land_lyrics_path(self.project, protected, store["revision"])
        target = self.directory / "真实已写出的目标.xlsx"
        target.write_bytes(b"saved bytes")
        self.text(store)
        with self.assertRaisesRegex(ValueError, "文件已保存.*未更新"):
            land.remember_land_lyrics_path(self.project, target, store["revision"])
        latest = land.load_land_store(self.project)
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        with patch("voicepack_backend.land_voicepack.write_json", side_effect=OSError("metadata write denied")):
            with self.assertRaisesRegex(OSError, "文件已保存.*记录写入失败"):
                land.remember_land_lyrics_path(self.project, target, latest["revision"])
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)
        self.assertEqual(target.read_bytes(), b"saved bytes")
        self.assertEqual(original.read_bytes(), b"original bytes")

    def test_generated_result_is_independently_verified_and_idempotent(self):
        request, inventory = self.generation(self.text(self.ensure()))
        adopted = land.adopt_generated_result(self.project, request, inventory)
        self.assertEqual(adopted["apply_summary"]["adopted"], [self.key])
        row = adopted["items"][self.key]
        self.assertEqual(row["status"], "completed")
        self.assertEqual(row["current_audio"]["source_kind"], "generated")
        self.assertIsNone(land.freeze_land_item(adopted, self.key))
        self.assertEqual(land.freeze_land_item(adopted, self.key, True)["prior_audio_id"], row["current_audio"]["audio_id"])
        again = land.adopt_generated_result(self.project, request, inventory)
        self.assertEqual(again["revision"], adopted["revision"])
        self.assertEqual(len(again["items"][self.key]["history"]), 1)
        item = land.land_audio_item(row)
        self.assertEqual(item["scope"], "land")
        self.assertEqual(item["land_slot_id"], self.key)
        self.assertTrue(land.check_land_current_source(self.project, item, item["audio_path"], item["sha256"]))

    def test_generated_late_callback_keeps_history_not_new_current(self):
        initial = self.text(self.ensure())
        request, inventory = self.generation(initial)
        self.text(initial, "后续编辑")
        adopted = land.adopt_generated_result(self.project, request, inventory)
        self.assertEqual(adopted["apply_summary"]["conflicts"], [self.key])
        row = adopted["items"][self.key]
        self.assertIsNone(row["current_audio"])
        self.assertEqual(len(row["history"]), 1)
        self.assertEqual(row["text"], "后续编辑")

    def test_generated_sha_failure_does_not_replace_existing_audio(self):
        previous = self.register(self.text(self.ensure()))
        request, inventory = self.generation(previous)
        inventory["items"][0]["sha256"] = "0" * 64
        current = land.adopt_generated_result(self.project, request, inventory)
        self.assertEqual(current["apply_summary"]["failed"], [self.key])
        self.assertEqual(current["items"][self.key]["current_audio"], previous["items"][self.key]["current_audio"])

    def test_generated_forged_owner_or_context_is_rejected(self):
        store = self.text(self.ensure())
        request, inventory = self.generation(store)
        inventory["speaker_id"] = "different"
        with self.assertRaisesRegex(ValueError, "归属"):
            land.adopt_generated_result(self.project, request, inventory)
        inventory["speaker_id"] = self.speaker
        request["parameters"]["land_context"]["items"][0]["text"] = "另一正文"
        with self.assertRaisesRegex(ValueError, "冻结"):
            land.adopt_generated_result(self.project, request, inventory)
        self.assertEqual(land.load_land_store(self.project)["revision"], store["revision"])

    def test_external_copy_manifest_is_real_and_no_taskrecord_is_created(self):
        source_bytes = self.external.read_bytes()
        store = self.register(self.ensure())
        row = store["items"][self.key]
        item = land.land_audio_item(row)
        self.assertNotEqual(Path(item["audio_path"]), self.external)
        self.assertEqual(Path(item["audio_path"]).read_bytes(), source_bytes)
        self.assertEqual(self.external.read_bytes(), source_bytes)
        source_id = item["source_id"]
        record = land.validate_land_source(self.project, item, item["audio_path"], self.pid, self.speaker, source_id)
        self.assertEqual(record, read_json(self.project / record["manifest_path"]))
        self.assertEqual(record["source_kind"], "external")
        self.assertFalse((self.project / "speakers" / self.speaker / "tasks" / source_id / "state.json").exists())
        raw = read_json(project_record(self.project, land.STORE_NAME))
        self.assertFalse(Path(raw["items"][self.key]["current_audio"]["audio_path"]).is_absolute())

    def test_source_wrong_owner_path_or_kind_is_not_accepted(self):
        store = self.register(self.ensure())
        item = land.land_audio_item(store["items"][self.key])
        for changed in (dict(item, source_kind="generated"), dict(item, source_id="different"), dict(item, speaker_id="other")):
            with self.assertRaises(ValueError):
                land.validate_land_source(self.project, changed, item["audio_path"], self.pid, self.speaker, changed["source_id"])
        with self.assertRaises(ValueError):
            land.validate_land_source(self.project, item, self.external, self.pid, self.speaker, item["source_id"])

    def test_source_manifest_or_private_bytes_changed_is_not_repaired(self):
        store = self.register(self.ensure())
        item = land.land_audio_item(store["items"][self.key])
        record = store["sources"][item["source_id"]]
        manifest = self.project / record["manifest_path"]
        tampered = read_json(manifest)
        tampered["text"] = "伪造"
        write_json(manifest, tampered)
        with self.assertRaisesRegex(ValueError, "已改变"):
            land.validate_land_source(self.project, item, item["audio_path"], self.pid, self.speaker, item["source_id"])
        write_json(manifest, record)
        pcm(item["audio_path"], value=999)
        with self.assertRaisesRegex(ValueError, "已改变"):
            land.validate_land_source(self.project, item, item["audio_path"], self.pid, self.speaker, item["source_id"])

    def test_silence_exactly_point_one_seconds_and_explicit_kind_only(self):
        silent = pcm(self.directory / "静音.wav", seconds=.1, value=0)
        store = self.ensure()
        with self.assertRaisesRegex(ValueError, "静音"):
            self.register(store, silent, "external")
        ready = self.register(store, silent, "silence")
        item = land.land_audio_item(ready["items"][self.key])
        record = land.validate_land_source(self.project, item, item["audio_path"], self.pid, self.speaker, item["source_id"])
        self.assertEqual(record["specification"]["signal_status"], "intentional_silence")
        with self.assertRaisesRegex(ValueError, "0.1"):
            self.register(ready, pcm(self.directory / "长静音.wav", seconds=.11, value=0), "silence")
        with self.assertRaisesRegex(ValueError, "严格为零"):
            self.register(ready, pcm(self.directory / "非零.wav", seconds=.1, value=1), "silence")

    def test_broken_external_and_unknown_source_kind_leave_store_unchanged(self):
        store = self.ensure()
        broken = self.directory / "损坏.wav"
        broken.write_bytes(b"not a wave")
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        with self.assertRaises((ValueError, wave.Error, EOFError)):
            self.register(store, broken)
        with self.assertRaisesRegex(ValueError, "来源类型"):
            self.register(store, kind="generated")
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)

    def test_copy_requires_and_validates_ready_track_provenance_without_dsp(self):
        store = self.ensure()
        with self.assertRaisesRegex(ValueError, "证明"):
            self.register(store, kind="copy")
        track = {"audio_path": str(self.external), "export_sha256": file_hash(self.external),
            "project_id": self.pid, "speaker_id": self.speaker, "track_id": "track1", "base_id": "base1",
            "base_sha256": "a" * 64,
            "edit_revision": 2, "settings": {"max_true_peak_dbtp": -1}, "measurement": {"true_peak_dbtp": -1.2}}
        metadata = {"source_item": {"item_id": self.second}, "source_track": track}
        with patch("voicepack_backend.audio_tracks.validate_track_record", return_value=track) as validate, \
                patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP prohibited")):
            copied = self.register(store, kind="copy", metadata=metadata)
        validate.assert_called_once_with(self.project.resolve(), track, metadata["source_item"])
        origin = copied["items"][self.key]["current_audio"]["copy_origin"]
        self.assertEqual(origin["track_id"], "track1")
        self.assertEqual(origin["base_sha256"], track["base_sha256"])
        self.assertEqual(origin["measurement"], track["measurement"])
        self.assertEqual(origin["edit_revision"], 2)

    def test_copy_failure_and_store_write_failure_do_not_replace_previous(self):
        store = self.register(self.ensure())
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        with patch("voicepack_backend.land_voicepack.shutil.copyfileobj", side_effect=OSError("copy denied")):
            with self.assertRaisesRegex(OSError, "denied"):
                self.register(store)
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)
        original_write = land.write_json
        def fail_store(path, payload):
            if Path(path).name == land.STORE_NAME:
                raise OSError("store denied")
            return original_write(path, payload)
        with patch("voicepack_backend.land_voicepack.write_json", side_effect=fail_store):
            with self.assertRaisesRegex(OSError, "store denied"):
                self.register(store)
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)
        current = land.land_audio_item(store["items"][self.key])
        self.assertTrue(Path(current["audio_path"]).is_file())

    def test_explicit_revision_race_during_copy_does_not_publish_pointer(self):
        store = self.ensure()
        original_copy = land.shutil.copyfileobj
        def concurrent_copy(source, target, length):
            original_copy(source, target, length)
            self.text(store, "复制期间用户编辑")
        with patch("voicepack_backend.land_voicepack.shutil.copyfileobj", side_effect=concurrent_copy):
            with self.assertRaisesRegex(ValueError, "修订"):
                self.register(store)
        latest = land.load_land_store(self.project)
        self.assertEqual(latest["items"][self.key]["text"], "复制期间用户编辑")
        self.assertIsNone(latest["items"][self.key]["current_audio"])
        self.assertEqual(latest["sources"], {})

    def test_old_audio_and_text_revision_reject_stale_use(self):
        first = self.register(self.text(self.ensure()))
        old_item = land.land_audio_item(first["items"][self.key])
        second = self.register(first)
        with self.assertRaisesRegex(ValueError, "修订"):
            land.check_land_current_source(self.project, old_item)
        new_item = land.land_audio_item(second["items"][self.key])
        edited = self.text(second, "后续文字")
        with self.assertRaisesRegex(ValueError, "修订"):
            land.check_land_current_source(self.project, new_item)
        forged = dict(new_item, text="后续文字", text_revision=edited["items"][self.key]["text_revision"])
        with self.assertRaisesRegex(ValueError, "修订"):
            land.check_land_current_source(self.project, forged)

    def test_pointer_undo_keeps_sources_history_and_files(self):
        first = self.register(self.ensure())
        old_item = land.land_audio_item(first["items"][self.key])
        second = self.register(first)
        new_item = land.land_audio_item(second["items"][self.key])
        undone = land.undo_current_audio(self.project, second["revision"])
        self.assertEqual(undone["items"][self.key]["current_audio"]["audio_id"], old_item["audio_id"])
        self.assertEqual(len(undone["items"][self.key]["history"]), 2)
        self.assertEqual(len(undone["sources"]), 2)
        self.assertTrue(Path(old_item["audio_path"]).exists())
        self.assertTrue(Path(new_item["audio_path"]).exists())
        with self.assertRaisesRegex(ValueError, "修订"):
            land.undo_current_audio(self.project, second["revision"])
        reset = land.undo_current_audio(self.project, undone["revision"])
        self.assertIsNone(reset["items"][self.key]["current_audio"])
        self.assertEqual(len(reset["sources"]), 2)

    def test_batch_sources_commit_once_and_undo_both_pointers_together(self):
        store = self.ensure()
        specs = [{"slot_id": key, "source_path": str(self.external), "kind": "external", "speaker_id": self.speaker}
            for key in (self.key, self.second)]
        saved = land.register_land_sources(self.project, specs, store["revision"])
        self.assertEqual(saved["revision"], store["revision"] + 1)
        self.assertEqual(len(saved["undo"]), 1)
        self.assertEqual(len(saved["undo"][0]["items"]), 2)
        self.assertTrue(all(saved["items"][key]["current_audio"] for key in (self.key, self.second)))
        undone = land.undo_current_audio(self.project, saved["revision"])
        self.assertTrue(all(undone["items"][key]["current_audio"] is None for key in (self.key, self.second)))
        self.assertEqual(len(undone["sources"]), 2)

    def test_batch_source_failure_never_partially_adopts_first_slot(self):
        store = self.ensure()
        broken = self.directory / "broken.wav"
        broken.write_bytes(b"broken")
        specs = [{"slot_id": self.key, "source_path": str(self.external), "kind": "external", "speaker_id": self.speaker},
            {"slot_id": self.second, "source_path": str(broken), "kind": "external", "speaker_id": self.speaker}]
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        with self.assertRaises((ValueError, wave.Error, EOFError)):
            land.register_land_sources(self.project, specs, store["revision"])
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)
        latest = land.load_land_store(self.project)
        self.assertEqual(latest["sources"], {})
        self.assertIsNone(latest["items"][self.key]["current_audio"])
        with self.assertRaisesRegex(ValueError, "重复"):
            land.register_land_sources(self.project, [specs[0], specs[0]], store["revision"])

    def test_batch_manifest_failure_never_commits_partial_pointer_set(self):
        store = self.ensure()
        specs = [{"slot_id": key, "source_path": str(self.external), "kind": "external", "speaker_id": self.speaker}
            for key in (self.key, self.second)]
        original_write = land.write_json
        manifests = []
        def fail_second_manifest(path, value):
            if Path(path).name == "source.json":
                manifests.append(path)
                if len(manifests) == 2:
                    raise OSError("second manifest failed")
            return original_write(path, value)
        with patch("voicepack_backend.land_voicepack.write_json", side_effect=fail_second_manifest):
            with self.assertRaisesRegex(OSError, "second manifest"):
                land.register_land_sources(self.project, specs, store["revision"])
        latest = land.load_land_store(self.project)
        self.assertEqual(latest["revision"], store["revision"])
        self.assertEqual(latest["sources"], {})
        self.assertTrue(all(latest["items"][key]["current_audio"] is None for key in (self.key, self.second)))

    def test_pre_cancelled_source_transaction_has_no_pointer_or_private_copy(self):
        store = self.ensure()
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        with self.assertRaisesRegex(InterruptedError, "已取消.*原槽位保留"):
            land.register_land_source(self.project, self.key, self.external, "external", self.speaker,
                store["revision"], cancelled=lambda: True)
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)
        self.assertFalse(audio_path(self.project, self.speaker, "zh", "generated").exists())

    def test_cancel_on_second_file_does_not_commit_completed_first_file(self):
        store = self.ensure()
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        specs = [{"slot_id": key, "source_path": str(self.external), "kind": "external", "speaker_id": self.speaker}
            for key in (self.key, self.second)]
        original_stage = land._stage_source
        cancelled = [False]
        entered = []
        def stage(root, specification, check, **kwargs):
            entered.append(specification["slot_id"])
            if specification["slot_id"] == self.second:
                cancelled[0] = True
            return original_stage(root, specification, check, **kwargs)
        with patch("voicepack_backend.land_voicepack._stage_source", side_effect=stage):
            with self.assertRaisesRegex(InterruptedError, "已取消"):
                land.register_land_sources(self.project, specs, store["revision"], cancelled=lambda: cancelled[0])
        self.assertEqual(entered, [self.key, self.second])
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)
        self.assertEqual(land.load_land_store(self.project)["sources"], {})

    def test_cancel_after_manifests_before_cas_write_keeps_whole_store_bytes(self):
        store = self.ensure()
        before = project_record(self.project, land.STORE_NAME).read_bytes()
        specs = [{"slot_id": key, "source_path": str(self.external), "kind": "external", "speaker_id": self.speaker}
            for key in (self.key, self.second)]
        write = land.write_json
        manifests = []
        cancelled = [False]
        def write_then_cancel(path, value):
            result = write(path, value)
            if Path(path).name == "source.json":
                manifests.append(path)
                if len(manifests) == 2:
                    cancelled[0] = True
            return result
        with patch("voicepack_backend.land_voicepack.write_json", side_effect=write_then_cancel):
            with self.assertRaisesRegex(InterruptedError, "已取消"):
                land.register_land_sources(self.project, specs, store["revision"], cancelled=lambda: cancelled[0])
        self.assertEqual(len(manifests), 2)
        self.assertEqual(project_record(self.project, land.STORE_NAME).read_bytes(), before)
        self.assertTrue(all(land.load_land_store(self.project)["items"][key]["current_audio"] is None
            for key in (self.key, self.second)))

    def test_silence_clip_info_does_not_require_original_registration_length(self):
        path = pcm(self.directory / "已剪静音.wav", seconds=.05, value=0)
        self.assertEqual(land.intentional_silence_info(path)["frames"], 400)
        with self.assertRaisesRegex(ValueError, "0.1"):
            land.intentional_silence_info(path, expected_duration=.1)

    def test_init_save_failure_preserves_absence_and_migration_blocks_writes(self):
        with patch("voicepack_backend.land_voicepack.write_json", side_effect=OSError("write denied")):
            with self.assertRaisesRegex(OSError, "denied"):
                self.ensure()
        self.assertFalse(project_record(self.project, land.STORE_NAME).exists())
        from voicepack_backend.project_access import migration_barrier
        with migration_barrier(self.project, "unit-migration"):
            with self.assertRaisesRegex(ValueError, "迁移"):
                self.ensure()


class RealLandTemplateStoreTests(unittest.TestCase):
    def test_real_default_v13_groups_and_slots_initialize_without_default_dialogue(self):
        with tempfile.TemporaryDirectory(prefix="真实模板 陆战 ") as temporary:
            root = Path(temporary)
            write_json(root / "project.json", {"schema_version": 2, "layout_version": 2,
                "category": "land", "name": "模板单元验证", "project_id": "realtemplate",
                "speakers": [{"id": "speaker", "name": "声音"}]})
            actual = land.ensure_land_store(root, "realtemplate")
            self.assertEqual(len(actual["groups"]), 9)
            self.assertEqual(len(actual["items"]), 1103)
            self.assertTrue(all(not row["text"] for row in actual["items"].values()))
            self.assertNotIn("languages", actual)
            self.assertIn("crew:chief_m", {group["group_id"] for group in actual["groups"]})
            self.assertEqual(land.load_land_store(root)["revision"], 1)
            self.assertFalse((root / "台词" / "zh").exists())


if __name__ == "__main__":
    unittest.main()
