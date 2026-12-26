"""Real isolated WAV/index IO; model/DSP/scan fixtures are explicitly mocked."""
import copy
import tempfile
import threading
import unittest
import uuid
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import audio_tracks as tracks, audio_preparation as preparation
from voicepack_backend import compact_audio_storage as compact, land_voicepack as land, land_audio, inference
from voicepack_backend.audio_export import item_export_key
from voicepack_backend.audio_processing import pcm16_info, processing_identity, component_identity, processing_settings, settings_hash
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.project_paths import generated_root, speaker_path, processing_path, project_record
from voicepack_backend.storage import file_hash, write_json, read_json, utc_now
from voicepack_backend.project_access import project_write_scope, ProjectBusyError
from tests.test_land_voicepack import template_fixture


def wav(path, *, frames=3200, rate=16000, sample=1200):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(rate)
        stream.writeframes(sample.to_bytes(2, "little", signed=True) * frames)
    return path


def pcm(path):
    with wave.open(str(path), "rb") as stream:
        return stream.readframes(stream.getnframes())


class CompactAudioStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="compact audio 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 空格"
        self.project.mkdir()
        self.speaker, self.identity = "speaker1", "project1"
        self.descriptor = {"schema_version": 2, "layout_version": 2, "storage_profile": "compact-v1",
            "project_id": self.identity, "category": "land", "name": "隔离文件测试", "language": "zh",
            "speakers": [{"id": self.speaker, "name": "测试声音", "resource_dir": "测试声音"}]}
        write_json(self.project / "info/project.json", self.descriptor)
        validator = patch("voicepack_backend.land_lyrics.validate_land_template", side_effect=lambda row: row)
        validator.start()
        self.addCleanup(validator.stop)
        self.store = land.ensure_land_store(self.project, self.identity, template_fixture())
        self.first, self.second = self.store["order"]
        self.external = wav(self.root / "用户 外部.wav")
        self.ffmpeg = self.root / "identity-fixture.exe"
        self.ffmpeg.write_bytes(b"identity only - not an executable")
        self.settings = processing_settings({"loudness_enabled": False})

    def save_source_rate_settings(self):
        # Sealing and cropping use the project's saved delivery format.
        store = ExportSettingsStore(self.project)
        settings, revision = store.load()
        store.save(dict(settings, **self.settings), revision)

    def register(self, kind, source=None, key=None, metadata=None):
        self.store = land.register_land_source(self.project, key or self.first, source or self.external,
            kind, self.speaker, self.store["revision"], metadata=metadata)
        return land.land_audio_item(self.store["items"][key or self.first])

    def seal(self, item):
        info = pcm16_info(item["audio_path"])
        token = uuid.uuid4().hex
        cache = processing_path(self.project, "cache") / token / "preview.wav"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(Path(item["audio_path"]).read_bytes())
        transient = processing_path(self.project, "jobs") / token / "item_0001/input.wav"
        transient.parent.mkdir(parents=True, exist_ok=True)
        transient.write_bytes(cache.read_bytes())
        record = dict(copy.deepcopy(item), project_path=str(self.project), preview=True,
            source_path=item["audio_path"], source_sha256=item["sha256"], source_item=copy.deepcopy(item),
            audio_path=str(cache), export_sha256=item["sha256"], export_id=token, export_key=item_export_key(item),
            settings=self.settings, settings_hash=settings_hash(self.settings), settings_sha256=settings_hash(self.settings),
            processing_identity=processing_identity(), component=component_identity(self.ffmpeg),
            measurement={"accepted": True, "specification": tracks._spec(info), "integrated_lufs": None,
                "integrated_loudness_status": "disabled", "target_met": None, "true_peak_dbtp": None},
            ready_status="ready", preparation_id=uuid.uuid4().hex, preparation_submission_id=token,
            created_at=utc_now(), sample_rate=info["sample_rate"], channels=info["channels"], sample_width=2,
            cache_key=token, managed_temporary_storage=compact.STORAGE_MODE,
            managed_temporary_audio=[{"path": path.relative_to(self.project).as_posix(),
                "sha256": file_hash(path), "size": path.stat().st_size} for path in (cache, transient)])
        preparation._reserve(self.project, [item], self.settings, self.speaker, item["task_id"], token)
        preparation._register(self.project, record, item, token, self.settings)
        return tracks.seal_prepared_track(self.project, item, record)

    def generated(self, task="task1", source_factory=None):
        self.store = land.update_land_text(self.project, self.first, "明确测试正文", self.store["revision"])
        frozen = land.freeze_land_item(self.store, self.first, overwrite=True)
        request = {"task_id": task, "kind": "inference", "project_id": self.identity,
            "project_path": str(self.project), "speaker_id": self.speaker, "gsv_version": "v5turbo",
            "parameters": {"items": [frozen], "land_context": {"items": [copy.deepcopy(frozen)]},
                "text_lang": "all_zh"}, "inputs": {}}
        source = (source_factory or wav)(generated_root(request) / compact.generated_filename(request, frozen["index"]))
        result = {key: request[key] for key in ("task_id", "project_id", "speaker_id", "gsv_version")}
        result.update(checkpoint_protocol=1, land_context=copy.deepcopy(request["parameters"]["land_context"]),
            items=[dict(item_id=self.first, index=frozen["index"], text=frozen["text"], status="succeeded",
                audio_path=str(source), sha256=file_hash(source))])
        result = inference.validate_inference_items(request, result)
        directory = speaker_path(self.project, self.speaker, "tasks") / task
        write_json(directory / "request.json", request)
        write_json(directory / "state.json", {"task_id": task, "status": "succeeded",
            "request": request, "result_data": result})
        self.store = land.adopt_generated_result(self.project, request, result)
        return request, result, land.land_audio_item(self.store["items"][self.first])

    def test_copy_slots_share_one_asset_and_keep_independent_edits(self):
        donor_item = self.register("external")
        donor = self.seal(donor_item)
        copied_item = self.register("copy", Path(donor["audio_path"]), self.second,
            {"source_item": donor_item, "source_track": donor})
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("DSP")):
            copied = land_audio.adopt_locked_land_source(self.project, copied_item, self.settings, self.ffmpeg)
            self.assertEqual(copied["base_audio_path"], donor["base_audio_path"])
            self.assertNotEqual(copied["base_id"], donor["base_id"])
            self.assertEqual(copied_item["audio_path"], donor["base_audio_path"])
            edited = tracks.commit_track_edit(self.project, copied_item, copied, "keep", (100, 600))
            self.assertEqual(pcm(edited["audio_path"]), pcm(donor["base_audio_path"])[200:1200])
            self.assertEqual(tracks.get_track(self.project, donor_item)["edit_revision"], 0)
            tracks.validate_track_record(self.project, donor, donor_item)
            tracks.validate_track_record(self.project, edited, copied_item)
        self.assertEqual(len(list((self.project / "语音/音频资产").glob("*.wav"))), 1)
        self.assertFalse(copied_item["manifest_path"])
        self.assertEqual(file_hash(self.external), donor_item["sha256"])

    def test_edl_cache_reuses_undo_spans_and_history_is_parameters(self):
        item = self.register("external")
        track = self.seal(item)
        kept = tracks.commit_track_edit(self.project, item, track, "keep", (100, 1000))
        removed = tracks.commit_track_edit(self.project, item, kept, "remove", (100, 300))
        with patch("voicepack_backend.audio_edits.write_edit_wave", side_effect=AssertionError("cached spans rendered twice")):
            undone = tracks.commit_track_edit(self.project, item, removed, "undo")
        self.assertEqual(undone["audio_path"], kept["audio_path"])
        self.assertEqual(len(list((processing_path(self.project, "cache") / "clips").glob("*.wav"))), 2)
        self.assertTrue(all(row.get("parameter_only") and "audio_path" not in row for row in undone["edit_history"]))
        restored = tracks.commit_track_edit(self.project, item, undone, "restore")
        self.assertEqual(restored["audio_path"], track["base_audio_path"])

    def test_retired_raw_keeps_inventory_crop_restore_and_publication_without_dsp(self):
        self.save_source_rate_settings()
        request, result, item = self.generated()
        track = self.seal(item)
        original_sha = item["sha256"]
        held = tracks.retire_compact_raw_sources(self.project, task_ids=["task1"], active_task_ids=["task1"])
        self.assertEqual(len(held["deferred"]), 3)
        self.assertTrue(Path(item["audio_path"]).is_file())
        retired = tracks.retire_compact_raw_sources(self.project, task_ids=["task1"])
        self.assertEqual(len(retired["released"]), 3, retired)
        self.assertFalse(Path(item["audio_path"]).exists())
        self.assertEqual(item["sha256"], original_sha)
        self.assertEqual(inference.validate_inference_items(request, result)["items"][0]["status"], "succeeded")
        scan = {"integrated_lufs": None, "true_peak_dbtp": -10., "final": {}, "crosscheck": {}}
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing._scan", return_value=scan):
            reopened = tracks.validate_track_record(self.project, tracks.get_track(self.project, item), item)
            clipped = tracks.commit_track_edit(self.project, item, reopened, "keep", (200, 800))
            output = tracks.publish_track_items([item], self.project / "导出成品/crew",
                project_path=self.project, project_id=self.identity, speaker_id=self.speaker, task_id=item["task_id"],
                settings=self.settings, ffmpeg_path=self.ffmpeg, track_records=[clipped])
            self.assertEqual(output["stats"]["exported"], 1, output["failures"])
            self.assertEqual(pcm(output["items"][0]["audio_path"]), pcm(clipped["audio_path"]))
            restored = tracks.commit_track_edit(self.project, item, clipped, "restore")
            self.assertEqual(file_hash(restored["audio_path"]), track["base_sha256"])

    def test_import_temporary_audio_release_and_silence_are_flat_and_keep_external(self):
        original_sha = file_hash(self.external)
        item = self.register("external")
        self.assertEqual(Path(item["audio_path"]).parent, processing_path(self.project, "cache") / "raw")
        track = self.seal(item)
        protected = tracks.retire_compact_raw_sources(self.project, task_ids=[item["task_id"]],
            protected_paths=[processing_path(self.project, "cache")])
        self.assertTrue(protected["deferred"])
        self.assertTrue(Path(item["audio_path"]).exists())
        outcome = tracks.retire_compact_raw_sources(self.project, task_ids=[item["task_id"]])
        self.assertEqual(len(outcome["released"]) + len(protected["released"]), 3, outcome)
        self.assertFalse(Path(item["audio_path"]).exists())
        self.assertEqual(file_hash(self.external), original_sha)
        tracks.validate_track_record(self.project, tracks.get_track(self.project, item), item)
        prepared = preparation.get_prepared_record(self.project, item)
        self.assertEqual(Path(prepared["audio_path"]), Path(track["base_audio_path"]))
        preparation.validate_prepared_record(self.project, prepared, item, self.settings, self.ffmpeg)
        silence = wav(self.root / "用户指定静音.wav", frames=1600, sample=0)
        silent_item = self.register("silence", silence, self.second)
        silent_track = land_audio.adopt_locked_land_source(self.project, silent_item, self.settings, self.ffmpeg)
        self.assertEqual(silent_item["audio_path"], silent_track["base_audio_path"])
        self.assertEqual(Path(silent_item["audio_path"]).parent, self.project / "语音/音频资产")

    def test_unconfirmed_and_modified_temporary_files_are_not_deleted(self):
        item = self.register("external")
        track = self.seal(item)
        cache_row = track["managed_temporary_audio"][0]
        cache = self.project / cache_row["path"]
        cache.write_bytes(b"user changed content; keep it")
        outcome = tracks.retire_compact_raw_sources(self.project, task_ids=[item["task_id"]])
        self.assertTrue(cache.is_file())
        self.assertTrue(outcome["failures"])
        self.assertEqual(cache.read_bytes(), b"user changed content; keep it")

    def test_exclusive_retirement_rejects_concurrent_real_writer(self):
        request, result, item = self.generated()
        self.seal(item)
        entered, release = threading.Event(), threading.Event()
        def writer():
            with project_write_scope(self.project):
                entered.set()
                release.wait(10)
        thread = threading.Thread(target=writer)
        thread.start()
        self.assertTrue(entered.wait(5))
        try:
            with self.assertRaises(ProjectBusyError):
                tracks.retire_compact_raw_sources(self.project, task_ids=["task1"])
            self.assertTrue(Path(item["audio_path"]).is_file())
        finally:
            release.set()
            thread.join(5)

    def test_new_persisted_consumer_after_gui_snapshot_protects_directory(self):
        request, result, item = self.generated()
        self.seal(item)
        other = copy.deepcopy(request)
        other.update(task_id="later-consumer", kind="asr")
        other["inputs"] = {"audio_dir": str(Path(item["audio_path"]).parent)}
        state_path = speaker_path(self.project, self.speaker, "tasks") / "later-consumer/state.json"
        write_json(state_path, {"task_id": "later-consumer", "status": "queued", "request": other})
        outcome = tracks.retire_compact_raw_sources(self.project, task_ids=["task1"], protected_paths=[])
        self.assertTrue(Path(item["audio_path"]).is_file())
        self.assertIn(str(Path(item["audio_path"])), outcome["deferred"])
        write_json(state_path, {"task_id": "later-consumer", "status": "cancelled", "request": other})
        tracks.retire_compact_raw_sources(self.project, task_ids=["task1"])
        self.assertFalse(Path(item["audio_path"]).exists())

    def test_old_clip_cache_releases_and_undo_renders_from_parameters_without_dsp(self):
        item = self.register("external")
        track = self.seal(item)
        kept = tracks.commit_track_edit(self.project, item, track, "keep", (100, 1000))
        expected = pcm(kept["audio_path"])
        latest = tracks.commit_track_edit(self.project, item, kept, "remove", (100, 300))
        plan = tracks.plan_compact_audio_cleanup(self.project)
        self.assertTrue(plan["read_only"])
        self.assertTrue(any(not row["referenced"] and row["path"] == kept["audio_path"] for row in plan["clips"]))
        self.assertTrue(all(not row["permanent_delete_allowed"] for row in plan["assets"]))
        outcome = tracks.retire_compact_raw_sources(self.project, task_ids=[item["task_id"]])
        self.assertIn(kept["audio_path"], outcome["released"])
        self.assertFalse(Path(kept["audio_path"]).exists())
        self.assertTrue(Path(latest["audio_path"]).is_file())
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("DSP")):
            undone = tracks.commit_track_edit(self.project, item, latest, "undo")
        self.assertEqual(pcm(undone["audio_path"]), expected)
        self.assertEqual(undone["audio_path"], kept["audio_path"])

    def test_real_ffmpeg_preparation_registers_then_releases_only_new_private_audio(self):
        from voicepack_backend.tool_paths import get_tool_paths
        ffmpeg = get_tool_paths().export_ffmpeg
        if not Path(ffmpeg).is_file():
            self.skipTest("现有隔离FFmpeg未安装")
        from tests.test_audio_export_processing import wav_fixture
        request, inventory, item = self.generated(source_factory=lambda path: wav_fixture(path, rate=16000, seconds=3.2))
        prepared = preparation.prepare_audio_items([item], project_path=self.project,
            project_id=self.identity, speaker_id=self.speaker, task_id=item["task_id"],
            settings=self.settings, ffmpeg_path=ffmpeg)
        self.assertEqual(prepared["stats"]["ready"], 1, prepared["failures"])
        track = prepared["items"][0]
        self.assertGreaterEqual(len(track["managed_temporary_audio"]), 4)
        temporary = [self.project / row["path"] for row in track["managed_temporary_audio"]]
        self.assertTrue(all(path.is_file() for path in temporary))
        cancelled = tracks.retire_compact_raw_sources(self.project, task_ids=["task1"], cancelled=lambda: True)
        self.assertTrue(cancelled.get("cancelled"))
        self.assertTrue(all(path.is_file() for path in temporary))
        outcome = tracks.retire_compact_raw_sources(self.project, task_ids=["task1"])
        self.assertFalse(outcome["failures"], outcome)
        self.assertTrue(all(not path.exists() for path in temporary))
        self.assertTrue(Path(track["base_audio_path"]).is_file())
        tracks.validate_track_record(self.project, tracks.get_track(self.project, item), item)

    def test_real_ffmpeg_short_fixture_preserves_pcm_and_requires_a_base_before_retirement(self):
        from voicepack_backend.tool_paths import get_tool_paths
        ffmpeg = get_tool_paths().export_ffmpeg
        if not Path(ffmpeg).is_file():
            self.skipTest("现有隔离FFmpeg未安装")
        _, _, item = self.generated()
        outcome = tracks.retire_compact_raw_sources(self.project, task_ids=[item["task_id"]])
        self.assertFalse(outcome["released"])
        self.assertTrue(Path(item["audio_path"]).is_file())
        self.assertEqual(file_hash(item["audio_path"]), item["sha256"])
        self.assertFalse(tracks.read_track_records(self.project)["bases"])

        prepared = preparation.prepare_audio_items([item], project_path=self.project,
            project_id=self.identity, speaker_id=self.speaker, task_id=item["task_id"],
            settings=self.settings, ffmpeg_path=ffmpeg)
        self.assertEqual(prepared["stats"]["ready"], 1, prepared["failures"])
        track = tracks.get_track(self.project, item, verify_file=True)
        measurement = track["measurement"]
        self.assertTrue(measurement["accepted"])
        self.assertEqual(measurement["processing_mode"], "disabled")
        self.assertEqual(measurement["loudness_method"], "estimated")
        self.assertIs(measurement["target_met"], False)
        self.assertEqual(measurement["applied_gain_db"], 0.)
        self.assertEqual(track["clip_specification"]["frames"], 3200)
        self.assertEqual(pcm(track["audio_path"]), pcm(item["audio_path"]))

    def test_inplace_migration_then_new_generation_retirement_reopen_crop_export(self):
        from voicepack_backend.compact_migration import plan_compact, execute_compact_migration
        from voicepack_backend.tool_paths import get_tool_paths
        from tests.test_audio_export_processing import wav_fixture
        ffmpeg = get_tool_paths().export_ffmpeg
        if not Path(ffmpeg).is_file():
            self.skipTest("现有隔离FFmpeg未安装")
        legacy = copy.deepcopy(self.descriptor)
        legacy.pop("storage_profile")
        (self.project / "info/project.json").unlink()
        write_json(self.project / "project.json", legacy)
        plan = plan_compact(self.project)
        migrated = execute_compact_migration(plan)
        self.assertTrue(migrated["trial"]["ok"])
        self.assertTrue(Path(migrated["backup"]).is_dir())
        self.assertTrue((self.project / "info/project.json").is_file())
        self.store = land.load_land_store(self.project)
        self.save_source_rate_settings()
        request, inventory, item = self.generated(task="post-migration-task",
            source_factory=lambda path: wav_fixture(path, rate=16000, seconds=3.2))
        ready = preparation.prepare_audio_items([item], project_path=self.project,
            project_id=self.identity, speaker_id=self.speaker, task_id=item["task_id"],
            settings=self.settings, ffmpeg_path=ffmpeg)
        self.assertEqual(ready["stats"]["ready"], 1, ready["failures"])
        retired = tracks.retire_compact_raw_sources(self.project, task_ids=[item["task_id"]])
        self.assertFalse(retired["failures"], retired)
        self.assertFalse(Path(item["audio_path"]).exists())
        current_store = land.load_land_store(self.project)
        reopened_item = land.land_audio_item(current_store["items"][self.first])
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("DSP")):
            reopened = tracks.validate_track_record(self.project, tracks.get_track(self.project, reopened_item), reopened_item)
            clipped = tracks.commit_track_edit(self.project, reopened_item, reopened, "keep", (100, 4100))
            output = tracks.publish_track_items([reopened_item], self.project / "导出成品/crew",
                project_path=self.project, project_id=self.identity, speaker_id=self.speaker, task_id=item["task_id"],
                settings=self.settings, ffmpeg_path=ffmpeg, track_records=[clipped])
            self.assertEqual(output["stats"]["exported"], 1, output["failures"])
            self.assertEqual(file_hash(output["items"][0]["audio_path"]), clipped["export_sha256"])
        # The separate, non-generated source registry must also survive a
        # missing new raw address after the in-place relocation proof exists.
        external = wav_fixture(self.root / "迁移后 外部参考素材.wav", rate=16000, seconds=3.2)
        external_sha = file_hash(external)
        imported = self.register("external", external, self.second)
        ready = preparation.prepare_audio_items([imported], project_path=self.project,
            project_id=self.identity, speaker_id=self.speaker, task_id=imported["task_id"],
            settings=self.settings, ffmpeg_path=ffmpeg)
        self.assertEqual(ready["stats"]["ready"], 1, ready["failures"])
        outcome = tracks.retire_compact_raw_sources(self.project, task_ids=[imported["task_id"]])
        self.assertFalse(outcome["failures"], outcome)
        self.assertFalse(Path(imported["audio_path"]).exists())
        self.assertEqual(file_hash(external), external_sha)
        reloaded = land.load_land_store(self.project)
        imported = land.land_audio_item(reloaded["items"][self.second])
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("DSP")):
            reopened = tracks.validate_track_record(self.project, tracks.get_track(self.project, imported), imported)
            clipped = tracks.commit_track_edit(self.project, imported, reopened, "keep", (100, 4100))
            output = tracks.publish_track_items([imported], self.project / "导出成品/crew",
                project_path=self.project, project_id=self.identity, speaker_id=self.speaker, task_id=imported["task_id"],
                settings=self.settings, ffmpeg_path=ffmpeg, track_records=[clipped])
            self.assertEqual(output["stats"]["exported"], 1, output["failures"])
        self.assertFalse((speaker_path(self.project, self.speaker, "tasks") / imported["task_id"]).exists())

    def test_retirement_requires_exact_frozen_request_and_good_locked_asset(self):
        request, result, item = self.generated()
        track = self.seal(item)
        path = speaker_path(self.project, self.speaker, "tasks") / "task1/request.json"
        changed = copy.deepcopy(request)
        changed["parameters"]["top_k"] = 99
        write_json(path, changed)
        failed = tracks.retire_compact_raw_sources(self.project, task_ids=["task1"])
        self.assertTrue(failed["failures"])
        self.assertTrue(Path(item["audio_path"]).exists())
        write_json(path, request)
        Path(track["base_audio_path"]).write_bytes(b"tampered asset")
        failed = tracks.retire_compact_raw_sources(self.project, task_ids=["task1"])
        self.assertTrue(failed["failures"])
        self.assertTrue(Path(item["audio_path"]).exists())

    def test_wrong_flat_filename_cannot_borrow_another_tasks_cache(self):
        request, result, item = self.generated()
        altered = copy.deepcopy(result)
        wrong = wav(generated_root(request) / "speaker1__someone_else__item_0001.wav")
        altered["items"][0].update(audio_path=str(wrong), sha256=file_hash(wrong))
        checked = inference.validate_inference_items(request, altered)
        self.assertEqual(checked["items"][0]["status"], "failed")

    def test_missing_raw_without_adoption_is_a_failure_not_new_processing(self):
        request, result, item = self.generated()
        Path(item["audio_path"]).unlink()
        checked = inference.validate_inference_items(request, result)
        self.assertEqual(checked["items"][0]["status"], "failed")
        self.assertFalse(tracks.read_track_records(self.project)["bases"])


if __name__ == "__main__":
    unittest.main()
