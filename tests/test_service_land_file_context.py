"""Land service wiring without models/GUI.

Registry, WAV, track and project IO are real isolated files. Inference submission
and postprocessing scheduling are recorded at their boundary; they are not real
GSV/DSP verification. The tiny component fixture is identity-only, never run.
"""
import copy
import os
import tempfile
import unittest
import wave
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend import land_voicepack as land
from voicepack_backend.audio_processing import processing_settings
from voicepack_backend.audio_tracks import get_track
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.gsv_task_contract import TaskKind, TaskRequest
from voicepack_backend.land_audio import adopt_locked_land_source
from voicepack_backend.project_paths import generated_root, project_descriptor_path
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_service.flow_ops import FlowOps
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


def pcm(path, *, duration=.2, value=1200, rate=8000):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        stream.writeframes(int(value).to_bytes(2, "little", signed=True) * round(duration * rate))
    return path


class NoTraining:
    def _require_session(self):
        raise AssertionError("tools file actions entered a training session")

    @property
    def task_manager(self):
        raise AssertionError("tools file actions created a model task manager")


class RecordingLandOps(LandOps):
    """Keep real file operations, record only the asynchronous DSP boundary."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.scheduled = []

    def _start_prepare(self, project, item, settings, kind=""):
        self.scheduled.append((Path(project), copy.deepcopy(item), copy.deepcopy(settings), kind))
        return "recorded-job-" + str(len(self.scheduled))


class RecordingManager:
    def __init__(self):
        self.records, self.submitted = {}, []

    def get(self, task_id):
        return self.records.get(task_id)

    def submit(self, request):
        self.submitted.append(request)
        return "recorded-task"


class RequestBoundaryFlow(FlowOps):
    def __init__(self, train, request, draft):
        super().__init__(train)
        self.request, self.draft, self.payload = request, draft, None

    def _synthesis_store(self):
        return SimpleNamespace(load=lambda _language: (copy.deepcopy(self.draft), 1)), "v4", "en", False

    def _infer_request(self, payload):
        self.payload = copy.deepcopy(payload)
        return self.request


class LandFileContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="land-service-context-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.project_store = ProjectStore(self.root / "recent.json", settings_store=settings)
        self.projects = ProjectOps(self.project_store)
        response = self.projects.create({"workflow": "tools", "category": "land", "name": "工具 陆战",
            "parent_dir": str(self.root / "projects"), "language": "en", "speakers": []})
        self.project, self.config = Path(response["path"]), response["config"]
        self.ops = RecordingLandOps(NoTraining(), project_ops=self.projects)
        self.source = pcm(self.root / "原始 WAV.wav")
        self.events = []
        self.ops.bind_events(lambda op, payload: self.events.append((op, payload)))
        environment = patch.dict(os.environ, {"VOCALIS_PEAKS_CACHE": str(self.root / "peaks")})
        environment.start()
        self.addCleanup(environment.stop)

    def initialize(self):
        self.ops.store_ensure({})
        store = land.load_land_store(self.project)
        return store, store["order"][0]

    def imported(self):
        store, key = self.initialize()
        before = self.source.read_bytes()
        result = self.ops.audio_import({"item_id": key, "path": str(self.source),
                                        "expected_revision": store["revision"]})
        self.assertEqual(self.source.read_bytes(), before)
        return land.load_land_store(self.project), key, result

    def gsv_project(self, name="GSV 陆战"):
        response = self.projects.create({"workflow": "gsv", "category": "land", "name": name,
            "parent_dir": str(self.root / "projects"), "language": "jp", "speakers": ["用户角色"],
            "lyrics_mode": "later"})
        project, config = Path(response["path"]), response["config"]
        manager = RecordingManager()
        session = {"path": project, "config": config, "speaker_id": config["speakers"][0]["id"],
                   "document": {"project_id": config["project_id"]}}
        train = SimpleNamespace(_require_session=lambda: session, _active_version=lambda: "v5turbo",
                                task_manager=manager, project_ops=self.projects, _emit=lambda *_args: None)
        return project, config, train, session, manager

    def generated_fixture(self):
        project, config, train, session, manager = self.gsv_project()
        store = land.ensure_land_store(project, config["project_id"])
        key = store["order"][0]
        store = land.update_land_text(project, key, "模型边界测试", store["revision"])
        frozen = land.freeze_land_item(store, key, overwrite=True)
        settings, _revision = ExportSettingsStore(project).load()
        request = TaskRequest(TaskKind.INFERENCE, config["project_id"], project,
            session["speaker_id"], "v5turbo", {}, {"text_lang": "all_zh", "items": [frozen],
                "land_context": {"items": [copy.deepcopy(frozen)], "language": "zh"}},
            postprocess_settings=copy.deepcopy(settings))
        task_id = "fixture-task"
        frozen_request = request.to_dict(task_id)
        from voicepack_backend.compact_audio_storage import generated_filename
        raw = pcm(generated_root(frozen_request) / generated_filename(frozen_request, frozen["index"]))
        inventory = {field: frozen_request[field] for field in ("task_id", "project_id", "speaker_id", "gsv_version")}
        inventory.update(checkpoint_protocol=1, land_context=copy.deepcopy(request.parameters["land_context"]),
            items=[{"item_id": key, "index": frozen["index"], "text": frozen["text"], "status": "succeeded",
                    "audio_path": str(raw), "sha256": file_hash(raw)}])
        adopted = land.adopt_generated_result(project, frozen_request, inventory)
        manager.records[task_id] = SimpleNamespace(request=request)
        ops = RecordingLandOps(train, project_ops=self.projects)
        ops._adoption = SimpleNamespace(manager=manager)
        events = []
        ops.bind_events(lambda op, payload: events.append((op, payload)))
        return project, adopted, key, task_id, request, inventory, ops, events

    def test_audio_commit_does_not_publish_unprojected_lyrics(self):
        project, _, train, *_ = self.gsv_project()
        ops = RecordingLandOps(train, project_ops=self.projects)
        events = []
        ops.bind_events(lambda op, payload: events.append((op, payload)))
        page = ops.store_ensure({})
        key = page["items"][0]["item_id"]
        saved = ops.text_set({"item_id": key, "text": "Sector three", "expected_revision": page["revision"]})
        self.assertEqual(saved["item"]["text"], "Sector three")
        result = ops.audio_import({"item_id": key, "path": str(self.source),
                                   "expected_revision": saved["revision"]})
        raw = land.load_land_store_raw(project, slot_keys=(key,))["items"][key]
        self.assertEqual(raw["text"], "")
        audio = land.land_audio_item(raw)
        # Simulate a ready callback for this slot via the targeted update path.
        audio["source_kind"] = "generated"
        ops._preparation_changed(project, key, {"item": audio, "state": "ready", "track_id": "test"})
        ready = next(event for op, event in events if op == "land.audio.changed")
        self.assertTrue(ready["item"]["confirmed"])
        for patch in (result["item"], ready["item"]):
            self.assertEqual(patch["audio_id"], audio["audio_id"])
            self.assertEqual(patch["family_id"], raw["family_id"])
            self.assertTrue(patch["has_audio"])
            self.assertFalse({"text", "text_revision", "ready", "status", "note",
                              "source_speaker_id", "source_speaker_name"}.intersection(patch))
        current = ops.store_get({})["items"][0]
        self.assertEqual(current["text"], "Sector three")
        self.assertEqual(current["text_revision"], saved["item"]["text_revision"])

    def test_tools_initialization_and_import_use_descriptor_owner_without_training(self):
        store, key, result = self.imported()
        self.assertEqual(len(store["order"]), 1103)
        self.assertEqual(result["state"], "preparing")
        current = store["items"][key]["current_audio"]
        self.assertEqual(current["speaker_id"], self.config["speakers"][0]["id"])
        self.assertEqual(current["target_language"], "en")
        self.assertEqual(len(self.ops.scheduled), 1)
        self.assertEqual(self.ops.scheduled[0][1]["sha256"], current["sha256"])
        self.assertFalse(list(self.project.rglob("training_workspace*.json")))

    def test_tools_rejects_generation_before_touching_model_services(self):
        self.ops.flow = SimpleNamespace(land_submit=lambda *_args, **_kwargs:
            self.fail("tools generation reached FlowOps"))
        with self.assertRaises(ProjectOpsError) as raised:
            self.ops.audio_generate({"item_id": "unused", "expected_revision": 0})
        self.assertEqual(raised.exception.code, "bad_params")
        self.assertEqual(raised.exception.params, {"field": "workflow"})

    def test_explicit_tools_context_needs_no_training_object(self):
        ops = LandOps(context={"path": self.project, "config": self.config})
        self.assertEqual(ops._session_speaker(), self.config["speakers"][0]["id"])
        self.assertEqual(ops._project_path(), self.project)

    def test_tools_wrong_identity_or_owner_is_not_repaired_or_fallback(self):
        config = copy.deepcopy(self.config)
        config["project_id"] = "another-project"
        with self.assertRaises(ProjectOpsError):
            LandOps(NoTraining(), context={"path": self.project, "config": config})._require_session()
        descriptor = project_descriptor_path(self.project)
        changed = read_json(descriptor)
        changed["speakers"][0]["role"] = "not-tool-owner"
        write_json(descriptor, changed)
        before = descriptor.read_bytes()
        with self.assertRaises(ProjectOpsError):
            self.ops._require_session()
        self.assertEqual(descriptor.read_bytes(), before)

    def test_gsv_session_must_match_current_opened_project(self):
        project, _config, train, session, _manager = self.gsv_project()
        ops = LandOps(train, project_ops=self.projects)
        self.assertIs(ops._require_session(), session)
        # The explicit context is from a different opened project, not a second
        # training session or a fake speaker fallback.
        self.projects.open(str(self.project))
        # Tools intentionally use their own descriptor owner despite old train.
        self.assertEqual(ops._project_path(), self.project)
        self.projects.open(str(project))
        session["path"] = self.project
        with self.assertRaises(ProjectOpsError) as raised:
            ops._require_session()
        self.assertEqual(raised.exception.code, "project_invalid")

    def test_pending_or_manual_audio_never_populates_normal_player(self):
        _store, key, _result = self.imported()
        for state in ("pending", "needs_manual", "error"):
            self.ops._coordinator = SimpleNamespace(preparation_record=lambda *_args, **_kwargs:
                {"state": state, "error": "fixture diagnostic"})
            with self.subTest(state=state):
                projection = self.ops.audio_get({"item_id": key})
                self.assertEqual(projection["state"], state)
                self.assertEqual(projection["audio_path"], "")
                self.assertEqual(projection["peaks"], {})
                self.assertTrue(Path(projection["source_path"]).is_file())
        self.assertEqual(len(self.ops.scheduled), 1, "reading pending/manual state must not reprocess")

    def test_ready_base_corruption_reports_error_without_raw_source_fallback(self):
        from tests.test_audio_io_reuse import settled_audio
        store, key = self.initialize()
        silent = pcm(self.root / "intentional .1s.wav", duration=.1, value=0, rate=48000)
        store = land.register_land_source(self.project, key, silent, "silence",
            self.config["speakers"][0]["id"], store["revision"])
        item = land.land_audio_item(store["items"][key])
        component = self.root / "identity-only-component.exe"
        component.write_bytes(b"unit fixture; not FFmpeg; never executed")
        settings, _revision = ExportSettingsStore(self.project).load()
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("unexpected DSP")), \
             patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("unexpected gain")):
            track = adopt_locked_land_source(self.project, item, settings, component)
            self.assertIsNotNone(get_track(self.project, item, verify_file=True))
            self.assertEqual(settled_audio(lambda: self.ops.audio_get({"item_id": key}))["state"], "ready")
            base = Path(track["base_audio_path"])
            base.write_bytes(b"externally modified test base")
            projection = settled_audio(lambda: self.ops.audio_get({"item_id": key}))
        self.assertEqual(projection["state"], "error")
        self.assertIn("已改变", projection["detail"])
        self.assertEqual(projection["audio_path"], "")
        self.assertEqual(projection["peaks"], {})
        self.assertEqual(silent.read_bytes()[0:4], b"RIFF")
        self.assertEqual(self.ops.scheduled, [])

    def test_generated_adoption_schedules_frozen_settings_and_duplicate_adoption_is_empty(self):
        project, adopted, key, task_id, request, inventory, ops, events = self.generated_fixture()
        # Changing the currently saved settings cannot change this generation.
        frozen = copy.deepcopy(request.postprocess_settings)
        ops._audio_settings = lambda _project: self.fail("callback read current settings")
        ops._generated_adopted(task_id, adopted, "")
        self.assertEqual(len(ops.scheduled), 1)
        self.assertEqual(ops.scheduled[0][0], project)
        self.assertEqual(ops.scheduled[0][2], frozen)
        self.assertEqual(ops.scheduled[0][1]["task_id"], task_id)
        again = land.adopt_generated_result(project, request.to_dict(task_id), inventory)
        self.assertEqual(again["apply_summary"]["adopted"], [])
        ops._generated_adopted(task_id, again, "")
        self.assertEqual(len(ops.scheduled), 1)
        self.assertFalse(events[0][1]["preparation_errors"])

    def test_late_generated_callback_does_not_prepare_replaced_source(self):
        project, adopted, key, task_id, _request, _inventory, ops, _events = self.generated_fixture()
        land.register_land_source(project, key, self.source, "external",
            adopted["items"][key]["current_audio"]["speaker_id"], adopted["revision"])
        ops._generated_adopted(task_id, adopted, "")
        self.assertEqual(ops.scheduled, [])

    def test_missing_frozen_settings_does_not_use_new_settings_or_fail_generation(self):
        _project, adopted, _key, task_id, request, _inventory, ops, events = self.generated_fixture()
        ops._adoption.manager.records[task_id].request = replace(request, postprocess_settings={})
        ops._generated_adopted(task_id, adopted, "")
        self.assertEqual(ops.scheduled, [])
        self.assertEqual(events[-1][1]["detail"], "")
        self.assertTrue(events[-1][1]["preparation_errors"])

    def test_submit_freezes_top_level_settings_and_keeps_reference_language_independent(self):
        project, config, train, session, manager = self.gsv_project()
        base = TaskRequest(TaskKind.INFERENCE, config["project_id"], project, session["speaker_id"],
                           "v4", {}, {})
        draft = {"ref_audio_path": str(self.source), "prompt_text": "中文参考文本",
                 "prompt_lang": "all_zh", "text_lang": "all_en"}
        flow = RequestBoundaryFlow(train, base, draft)
        settings = processing_settings({})
        self.assertEqual(flow.land_submit([{"item_id": "fixture", "text": "English"}],
                                         postprocess_settings=settings), "recorded-task")
        submitted = manager.submitted[0]
        self.assertEqual(flow.payload["text_lang"], "en")
        self.assertEqual(flow.payload["prompt_lang"], "all_zh")
        self.assertEqual(submitted.postprocess_settings, settings)
        self.assertNotIn("postprocess_settings", submitted.parameters)
        settings["target_lufs"] = -22
        self.assertNotEqual(submitted.postprocess_settings["target_lufs"], -22)

    def test_v5_english_draft_defaults_and_land_metadata_use_real_codes(self):
        _project, _config, train, session, _manager = self.gsv_project()
        session["config"]["language"] = "en"
        flow = FlowOps(train)
        store, _version, language, _v5 = flow._synthesis_store()
        self.assertEqual(language, "en")
        settings, _revision = store.load(language)
        self.assertEqual(settings["profiles"]["v5turbo"]["text_lang"], "en")
        ops = LandOps(train)
        for language, code in (("en", "en"), ("jp", "all_ja"), ("ja", "all_ja"), ("fr", "fr")):
            session["config"]["language"] = language
            self.assertEqual(ops._target_language(), code)


if __name__ == "__main__":
    unittest.main()
