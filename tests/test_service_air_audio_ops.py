"""Real isolated air registry/EDL IO; model/DSP/publication boundaries recorded.

The ready fixture is an explicitly registered 0.1s silence base. Its tiny
component identity file is never executed and is not FFmpeg acceptance evidence.
No task, GSV runtime, real normalization or formal publication is run here.
"""
import copy
import os
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import air_voicepack as air, audio_state
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.audio_tracks import get_track
from voicepack_backend.export_settings import ExportSettingsStore, export_directory
from voicepack_backend.gsv_task_contract import TaskKind, TaskRequest
from voicepack_backend.land_audio import adopt_locked_land_source
from voicepack_backend.project_paths import generated_root, project_record
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.storage import file_hash
from voicepack_backend.tool_paths import ToolPaths
from voicepack_service.air_audio_ops import AirAudioOps
from voicepack_service.air_ops import AirOps
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


def pcm(path, value=900, seconds=.3):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as stream:
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes(int(value).to_bytes(2, "little", signed=True) * round(seconds * 48000))
    return path


class Signal:
    def __init__(self):
        self.callbacks = []
    def connect(self, callback):
        self.callbacks.append(callback)
    def emit(self, *args):
        for callback in self.callbacks:
            callback(*args)


class CoordinatorBoundary:
    """Record submissions/cancellation; never claim that a job finished."""
    def __init__(self):
        self.preparation_changed = Signal()
        self.signals = SimpleNamespace(progress=Signal(), finished=Signal())
        self.prepares, self.publications, self.pending = [], [], {}
    def ensure_prepared(self, *args, **kwargs):
        self.prepares.append((copy.deepcopy(args), copy.deepcopy(kwargs)))
        return "prepare-" + str(len(self.prepares))
    def preparation_record(self, *_args, **_kwargs):
        return {"state": "pending"}
    def refresh_track(self, *_args):
        pass
    def start(self, args):
        identifier = "publish-" + str(len(self.publications) + 1)
        self.publications.append(copy.deepcopy(args))
        self.pending[identifier] = threading.Event()
        return identifier


class AirAudioAdapterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="air-audio-service-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        store = ProjectStore(self.root / "recent.json", settings_store=settings)
        self.projects = ProjectOps(store)
        response = self.projects.create({"workflow": "tools", "category": "air", "name": "空战 音轨",
            "parent_dir": str(self.root / "projects"), "language": "zh", "speakers": []})
        self.project, self.config = Path(response["path"]), response["config"]
        self.air_ops = AirOps(self.projects)
        self.coordinator = CoordinatorBoundary()
        self.backend = LandOps(project_ops=self.projects)
        self.backend._coordinator = self.coordinator
        self.adapter = AirAudioOps(self.air_ops, audio_backend=self.backend)
        self.events = []
        self.adapter.bind_events(lambda op, payload: self.events.append((op, payload)))
        paths = ToolPaths(self.root / "application")
        self.component = paths.export_ffmpeg
        self.component.parent.mkdir(parents=True)
        self.component.write_bytes(b"identity fixture; never executed")
        patches = (patch("voicepack_backend.tool_paths.get_tool_paths", return_value=paths),
                   patch.dict(os.environ, {"VOCALIS_PEAKS_CACHE": str(self.root / "peaks")}))
        for replacement in patches:
            replacement.start()
            self.addCleanup(replacement.stop)
        self.source = pcm(self.root / "用户 原始.wav")

    def request(self, language="zh", **extra):
        return {"project_id": self.config["project_id"], "language": language, **extra}

    def initialized(self, language="zh"):
        snapshot = self.air_ops.store_ensure(self.request(language))
        native = air.load_air_store(self.project)
        key = native["languages"][language]["order"][0]
        return snapshot, key

    def ready(self, language="zh"):
        _snapshot, key = self.initialized(language)
        native = air.load_air_store(self.project)
        row = native["languages"][language]["items"][key]
        silence = pcm(self.root / ("explicit-silence-" + language + ".wav"), value=0, seconds=.1)
        native = air.register_air_external_source(self.project, key, silence,
            self.config["speakers"][0]["id"], language=language,
            expected_text_revision=row["text_revision"],
            expected_audio_id=(row.get("current_audio") or {}).get("audio_id", ""), source_kind="silence")
        item = native["external_summary"]["item"]
        settings, _revision = ExportSettingsStore(self.project).load()
        track = adopt_locked_land_source(self.project, item, settings, self.component)
        snapshot = self.air_ops.store_get(self.request(language))
        return snapshot, key, item, track

    def generation_boundary(self, language="en"):
        """Real GSV project/store; record submission without starting models."""
        response = self.projects.create({"workflow": "gsv", "category": "air", "name": "单条 提交",
            "parent_dir": str(self.root / "projects"), "language": "zh", "speakers": ["角色"]})
        project, config = Path(response["path"]), response["config"]
        records, calls = {}, []
        manager = SimpleNamespace(get=records.get)
        train = SimpleNamespace(session={"path": project, "config": config,
            "speaker_id": config["speakers"][0]["id"]}, task_manager=manager,
            _require_session=lambda: self.fail("generation adapter reset the training session"))

        def submit(frozen_items, target, *, postprocess_settings, synthesis=None):
            task_id = "air-task-" + str(len(calls) + 1)
            frozen = copy.deepcopy(frozen_items)
            request = TaskRequest(TaskKind.INFERENCE, config["project_id"], project,
                config["speakers"][0]["id"], "v5turbo", {},
                {"items": frozen, "air_context": {"language": target, "items": frozen}},
                postprocess_settings=copy.deepcopy(postprocess_settings))
            records[task_id] = SimpleNamespace(request=request)
            calls.append((task_id, request))
            return task_id

        self.air_ops.train = train
        self.backend.flow = SimpleNamespace(train=train, air_submit=submit)
        adoption = patch("voicepack_service.land_adoption.LandAdoption", side_effect=lambda manager, **kwargs:
            SimpleNamespace(manager=manager, adopted=Signal(), **kwargs))
        factory = adoption.start()
        self.addCleanup(adoption.stop)
        payload = {"project_id": config["project_id"], "language": language}
        snapshot = self.air_ops.store_ensure(payload)
        key = snapshot["items"][0]["item_id"]
        return project, config, payload, snapshot, key, calls, factory

    def test_import_uses_air_registry_digest_and_shared_preparation_boundary(self):
        snapshot, key = self.initialized()
        original = self.source.read_bytes()
        result = self.adapter.handle("air.audio.import", self.request(item_id=key,
            path=str(self.source), expected_revision=snapshot["revision"]))
        self.assertEqual(result["state"], "preparing")
        self.assertIsInstance(result["revision"], str)
        self.assertEqual(len(result["revision"]), 64)
        self.assertNotEqual(result["revision"], snapshot["revision"])
        self.assertIs(self.adapter._coordinator, self.coordinator)
        self.assertEqual(len(self.coordinator.prepares), 1)
        self.assertEqual(self.source.read_bytes(), original)
        native = air.load_air_store(self.project)
        item = air.air_audio_item(native["languages"]["zh"]["items"][key])
        self.assertEqual(item["scope"], "air")
        self.assertFalse(project_record(self.project, "land_voicepack.json").exists())
        pending = self.adapter.audio_get(self.request(item_id=key))
        self.assertEqual(pending["audio_path"], "")
        self.assertEqual(pending["peaks"], {})

    @staticmethod
    def air_snapshot(project):
        return air.air_lyrics_path(project).read_bytes(), audio_state.read_index(project, "air")

    def test_stale_language_digest_rejects_import_without_replacing_source(self):
        snapshot, key = self.initialized()
        payload = self.request(item_id=key, path=str(self.source), expected_revision=snapshot["revision"])
        self.adapter.audio_import(payload)
        before = self.air_snapshot(self.project)
        with self.assertRaises(ProjectOpsError) as raised:
            self.adapter.audio_import(payload)
        self.assertEqual(raised.exception.code, "air_revision_stale")
        self.assertEqual(self.air_snapshot(self.project), before)
        self.assertEqual(len(self.coordinator.prepares), 1)

    def test_import_guard_follows_the_slot_and_rejects_replayed_requests(self):
        snapshot, key = self.initialized()
        partition = air.load_air_store(self.project)["languages"]["zh"]
        self.assertEqual(len(partition["order"]), 65)
        other = partition["order"][1]
        payload = self.request(item_id=key, path=str(self.source), expected_revision=snapshot["revision"],
            expected_text_revision=partition["items"][key]["text_revision"], expected_audio_id="",
            expected_track=["", 0], expected_gain_db=0)
        self.air_ops.text_set(self.request(item_id=other, expected_revision=snapshot["revision"], text="另一条"))
        accepted = self.adapter.audio_import(payload)
        self.assertTrue(accepted["item"]["audio_id"])
        with self.assertRaises(ProjectOpsError) as replay:
            self.adapter.audio_import(payload)
        self.assertEqual(replay.exception.code, "air_slot_changed")
        self.assertEqual(len(self.coordinator.prepares), 1)
        saved = air.load_air_store(self.project)["languages"]["zh"]["items"]
        self.assertEqual(saved[other]["text"], "另一条")
        self.assertEqual(saved[key]["current_audio"]["audio_id"], accepted["item"]["audio_id"])
        newer = dict(payload, expected_audio_id=accepted["item"]["audio_id"])
        air.update_air_text(self.project, key, "改本槽")
        with self.assertRaises(ProjectOpsError) as changed:
            self.adapter.audio_import(newer)
        self.assertEqual(changed.exception.code, "air_slot_changed")

    def test_registered_replacement_checks_edit_gain_and_does_not_steal_pending(self):
        snapshot, key, item, track = self.ready()
        payload = self.request(item_id=key, path=str(self.source), expected_revision=snapshot["revision"],
            expected_text_revision=item["text_revision"], expected_audio_id=item["audio_id"],
            expected_track=[track["base_id"], track["edit_revision"]], expected_gain_db=0)
        for change in ({"expected_track": [track["base_id"], 1]}, {"expected_gain_db": 3}):
            with self.assertRaises(ProjectOpsError) as stale:
                self.adapter.audio_import({**payload, **change})
            self.assertIn("增益", str(stale.exception.params))
        self.assertEqual(len(self.coordinator.prepares), 0)
        self.adapter.audio_import(payload)
        first = air.load_air_store(self.project)["languages"]["zh"]["items"][key]
        self.assertEqual(first["current_audio"]["audio_id"], item["audio_id"])
        self.assertEqual(first["pending_generated_audio"]["replace_prior_gain_db"], 0)
        with self.assertRaises(ProjectOpsError):
            self.adapter.audio_import(payload)
        self.assertEqual(air.load_air_store(self.project)["languages"]["zh"]["items"][key], first)
        self.assertEqual(len(self.coordinator.prepares), 1)

    def test_kill_create_revision_import_delete_and_bounded_reuse(self):
        snapshot, key = self.initialized()
        created = self.air_ops.create_kill_effect(self.request(expected_revision=snapshot["revision"]))
        self.assertEqual(created["revision"], self.air_ops.store_get(self.request())["revision"])
        first = created["created_item_id"]
        payload = self.request(item_id=first, path=str(self.source), expected_revision=created["revision"],
            expected_text_revision=1, expected_audio_id="", expected_track=["", 0], expected_gain_db=0)
        saved = self.adapter.audio_import(payload)["item"]
        self.assertEqual(saved["text"], "")
        self.assertTrue(saved["audio_id"])
        air.update_air_text(self.project, key, "另一条")
        with self.assertRaises(ProjectOpsError):
            self.air_ops.remove_kill_effect(payload)
        self.air_ops.remove_kill_effect(dict(payload, expected_audio_id=saved["audio_id"]))
        self.assertNotIn(first, air.load_air_store(self.project)["languages"]["zh"]["items"])
        add = self.request(path=str(self.source), expected_revision=created["revision"], add_kill_effect=True)
        selected = [self.adapter.audio_import(add)["item"]["item_id"] for _ in range(10)]
        self.assertEqual(selected, list(air.KILL_EFFECT_IDS))
        with self.assertRaises(ProjectOpsError) as full:
            self.adapter.audio_import(add)
        self.assertIn("10", str(full.exception.params))
        rows = air.load_air_store(self.project)["languages"]["zh"]["items"]
        self.assertEqual(len(rows), 75)
        self.assertEqual(rows[key]["text"], "另一条")
        self.assertNotEqual(rows[first]["current_audio"]["audio_id"], saved["audio_id"])

    def test_sqlite_audio_get_uses_only_one_language_slot_and_its_snapshot_revision(self):
        _, key, item, _ = self.ready("jp")
        self.initialized("en")
        self.assertTrue(audio_state.enabled(self.project))
        snapshots = {code: self.air_ops.store_get(self.request(code)) for code in ("jp", "en")}
        for language, snapshot in snapshots.items():
            with patch.object(audio_state, "read_index", wraps=audio_state.read_index) as reads:
                result = self.adapter.audio_get(self.request(language, item_id=key))
            queries = [call.kwargs for call in reads.call_args_list if call.args[1] == "air"]
            self.assertEqual(queries, [{"keys": {"slots": [language + ":" + key]}}])
            self.assertEqual(result["revision"], snapshot["revision"])
            self.assertEqual(result["audio_id"], item["audio_id"] if language == "jp" else "")
        self.assertEqual(snapshots["jp"]["counts"]["total"], 65)
        with self.adapter._bind(self.request("jp")):
            self.assertEqual(len(self.adapter._export_store_reader(self.project)()["order"]), 65)

    def test_ready_get_and_edit_reuse_track_base_without_dsp(self):
        from tests.test_audio_io_reuse import settled_audio
        snapshot, key, item, track = self.ready()
        base = Path(track["base_audio_path"]).read_bytes()
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
             patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("gain")):
            ready = settled_audio(lambda: self.adapter.audio_get(self.request(item_id=key)))
            self.assertEqual(ready["state"], "ready")
            self.assertEqual(Path(ready["audio_path"]).read_bytes(), base)
            edited = self.adapter.audio_edit(self.request(item_id=key, expected_revision=snapshot["revision"],
                operation="keep", selection=[0, .5]))
            edited["audio"] = settled_audio(lambda: self.adapter.audio_get(self.request(item_id=key)))
            self.assertEqual(edited["audio"]["duration_ms"], 50)
            self.assertIsInstance(edited["revision"], str)
            restored = self.adapter.audio_edit(self.request(item_id=key, expected_revision=edited["revision"],
                operation="restore"))
            restored["audio"] = settled_audio(lambda: self.adapter.audio_get(self.request(item_id=key)))
        self.assertEqual(Path(restored["audio"]["audio_path"]).read_bytes(), base)
        self.assertEqual(get_track(self.project, item, verify_file=True)["base_id"], track["base_id"])
        self.assertEqual(self.coordinator.prepares, [])

    def test_export_routing_conflicts_and_publish_submission_do_not_reprocess(self):
        _snapshot, key, item, track = self.ready()
        settings, _revision = ExportSettingsStore(self.project).load()
        destination = export_directory(self.project, self.config, settings, language="zh", air=True)
        destination.mkdir(parents=True, exist_ok=True)
        target = pcm(destination / item["filename"], value=700)
        previous = target.read_bytes()
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
             patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("gain")):
            preview = self.adapter.export_preview(self.request(item_ids=[key]))
            self.assertEqual(preview["ready"], 1)
            self.assertEqual(Path(preview["groups"][0]["destination"]), destination)
            blocked = self.adapter.export_start(self.request(item_ids=[key]))
            self.assertFalse(blocked["started"])
            self.assertEqual(self.coordinator.publications, [])
            result = self.adapter.export_start(self.request(item_ids=[key], overwrite=True))
        self.assertTrue(result["started"])
        job = self.coordinator.publications[0]
        self.assertEqual(job["operation"], "publish")
        self.assertEqual(job["track_records"][key]["base_id"], track["base_id"])
        self.assertEqual(job["expected_targets"][str(target)], file_hash(target))
        self.assertEqual(target.read_bytes(), previous, "boundary recording is not a real publication")
        self.assertEqual(self.coordinator.prepares, [])

    def test_skip_avoids_preparation_and_stale_overwrite_requires_new_confirmation(self):
        _snapshot, key, item, _track = self.ready()
        settings, _ = ExportSettingsStore(self.project).load()
        folder = export_directory(self.project, self.config, settings, language="zh", air=True)
        target = pcm(folder / item["filename"], value=700)
        request = self.request(item_ids=[key])
        with patch("voicepack_backend.audio_io.file_hash", side_effect=AssertionError("existing WAV read")), \
             patch("voicepack_service.track_delivery_preparation.await_current", side_effect=AssertionError("DSP")):
            initial = self.adapter.export_preview(request)
            conflict = self.adapter.export_start(request)
            self.assertEqual(initial["target_token"], conflict["target_token"])
            skipped = self.adapter.export_start(dict(request, skip_existing=True))
            self.assertFalse(skipped["started"])
            self.assertEqual([skipped[k] for k in ("added", "overwritten", "skipped", "failures")], [0, 0, 1, 0])
            replacement = pcm(self.root / "replacement.wav", value=950)
            replacement_bytes = replacement.read_bytes()
            os.utime(replacement, ns=(target.stat().st_atime_ns, target.stat().st_mtime_ns))
            replacement.replace(target)
            with self.assertRaises(ProjectOpsError) as changed:
                self.adapter.export_start(dict(request, overwrite=True, target_token=initial["target_token"]))
            self.assertEqual(changed.exception.code, "land_export_failed")
        self.assertEqual(self.coordinator.publications, [])
        self.assertEqual(target.read_bytes(), replacement_bytes)
        refreshed = self.adapter.export_preview(request)
        self.assertNotEqual(refreshed["target_token"], initial["target_token"])
        started = self.adapter.export_start(dict(request, overwrite=True, target_token=refreshed["target_token"]))
        self.assertTrue(started["started"])
        self.assertEqual(self.coordinator.publications[0]["expected_targets"], {str(target): file_hash(target)})

    def test_late_events_and_cancel_keep_frozen_language_and_project(self):
        _snapshot, key, item, _track = self.ready("zh")
        first = self.adapter.export_start(self.request("zh", item_ids=[key]))
        _snapshot, jp_key, _item, _track = self.ready("jp")
        second = self.adapter.export_start(self.request("jp", item_ids=[jp_key]))
        first_job, second_job = first["jobs"][0]["job_id"], second["jobs"][0]["job_id"]
        self.coordinator.signals.progress.emit(first_job, 0, 1)
        self.assertEqual(self.events[-1][0], "air.export.progress")
        self.assertEqual(self.events[-1][1]["language"], "zh")
        self.assertEqual(self.events[-1][1]["item_id"], key)
        self.assertEqual(self.events[-1][1]["project_id"], self.config["project_id"])
        self.assertEqual(self.adapter.export_cancel(self.request("jp"))["cancelled"], 1)
        self.assertFalse(self.coordinator.pending[first_job].is_set())
        self.assertTrue(self.coordinator.pending[second_job].is_set())
        self.coordinator.preparation_changed.emit(str(self.project), "unused", {"item": item, "state": "ready", "track_id": "fixture"})
        self.assertEqual(self.events[-1][0], "air.audio.changed")
        self.assertEqual(self.events[-1][1]["language"], "zh")
        self.assertEqual(self.events[-1][1]["project_path"], str(self.project))
        generated_shape = dict(item)
        generated_shape.pop("scope")  # apply_air_task_result's existing record shape
        self.coordinator.preparation_changed.emit(str(self.project), "unused", {"item": generated_shape, "state": "ready"})
        self.assertEqual(self.events[-1][0], "air.audio.changed")
        count = len(self.events)
        self.coordinator.preparation_changed.emit(str(self.project), "unused", {"item": dict(item, scope="land"), "state": "ready"})
        self.assertEqual(len(self.events), count)

    def test_read_context_mismatch_and_unsupported_actions_fail(self):
        _snapshot, key = self.initialized()
        with self.assertRaises(ProjectOpsError):
            self.adapter.audio_get({"project_id": "wrong", "language": "zh", "item_id": key})
        for op in ("air.audio.silence", "air.audio.undo", "air.allocation.apply"):
            with self.subTest(op=op), self.assertRaises(ProjectOpsError) as raised:
                self.adapter.handle(op, self.request())
            self.assertEqual(raised.exception.code, "unknown_op")

    def test_gsv_reuses_only_an_existing_matching_speaker_selection(self):
        response = self.projects.create({"workflow": "gsv", "category": "air", "name": "GSV 空战",
            "parent_dir": str(self.root / "projects"), "language": "zh", "speakers": ["角色"]})
        payload = {"project_id": response["config"]["project_id"], "language": "zh"}
        snapshot = self.air_ops.store_ensure(payload)
        key = snapshot["items"][0]["item_id"]
        with self.assertRaises(ProjectOpsError) as raised:
            self.adapter.audio_get({**payload, "item_id": key})
        self.assertEqual(raised.exception.code, "session_required")
        self.air_ops.train = SimpleNamespace(session={"path": Path(response["path"]),
            "config": response["config"], "speaker_id": response["config"]["speakers"][0]["id"]},
            _require_session=lambda: self.fail("file read opened a training session"))
        result = self.adapter.audio_get({**payload, "item_id": key})
        self.assertEqual(result["audio_path"], "")
        self.assertEqual(result["speaker_id"], response["config"]["speakers"][0]["id"])

    def test_generate_freezes_one_slot_and_rejects_stale_empty_or_unconfirmed_replace(self):
        project, _config, payload, snapshot, key, calls, factory = self.generation_boundary()
        original = self.air_snapshot(project)
        result = self.adapter.handle("air.audio.generate", {**payload, "item_id": key,
            "expected_revision": snapshot["revision"]})
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["revision"], snapshot["revision"])
        self.assertEqual(self.air_snapshot(project), original)
        task_id, request = calls[0]
        self.assertEqual(result["task_id"], task_id)
        self.assertEqual(request.parameters["air_context"]["language"], "en")
        self.assertEqual(len(request.parameters["items"]), 1)
        self.assertEqual(request.parameters["items"][0]["item_id"], key)
        settings, _ = ExportSettingsStore(project).load()
        self.assertEqual(request.postprocess_settings, settings)
        self.assertEqual(factory.call_args.kwargs["context_key"], "air_context")
        from voicepack_service.land_adoption import adopt_air_generated_result
        self.assertIs(factory.call_args.kwargs["adopter"], adopt_air_generated_result)
        imported = self.adapter.audio_import({**payload, "item_id": key, "path": str(self.source),
            "expected_revision": snapshot["revision"]})
        for revision, confirmation, code in ((snapshot["revision"], True, "air_revision_stale"),
                (imported["revision"], False, "land_audio_replace_requires_confirm"),
                (1, True, "bad_params")):
            with self.subTest(code=code), self.assertRaises(ProjectOpsError) as raised:
                self.adapter.audio_generate({**payload, "item_id": key, "expected_revision": revision,
                    "confirm_replace": confirmation})
            self.assertEqual(raised.exception.code, code)
        self.assertEqual(len(calls), 1)
        self.adapter.audio_generate({**payload, "item_id": key, "expected_revision": imported["revision"],
            "confirm_replace": True})
        self.assertEqual(len(calls), 2)
        changed = self.air_ops.text_set({**payload, "item_id": key, "text": "",
            "expected_revision": imported["revision"]})
        with self.assertRaises(ProjectOpsError) as raised:
            self.adapter.audio_generate({**payload, "item_id": key, "expected_revision": changed["revision"],
                "confirm_replace": True})
        self.assertEqual(raised.exception.code, "land_text_empty")
        self.assertEqual(len(calls), 2)

    def test_generated_adoption_uses_frozen_language_after_page_switch_and_prepares_once(self):
        project, config, payload, snapshot, key, calls, _factory = self.generation_boundary()
        result = self.adapter.audio_generate({**payload, "item_id": key,
            "expected_revision": snapshot["revision"]})
        task_id, request = calls[0]
        frozen_request = request.to_dict(task_id)
        frozen = request.parameters["items"][0]
        from voicepack_backend.compact_audio_storage import generated_filename
        raw = pcm(generated_root(frozen_request) / generated_filename(frozen_request, frozen["index"]))
        inventory = {field: frozen_request[field] for field in ("task_id", "project_id", "speaker_id", "gsv_version")}
        inventory["items"] = [{"item_id": key, "index": frozen["index"], "text": frozen["text"],
            "status": "succeeded", "audio_path": str(raw), "sha256": file_hash(raw)}]
        adopted = air.apply_air_task_result(project, frozen_request, inventory, "en")
        self.projects.open(str(self.project))  # The active page is now another tools project.
        self.adapter._audio_settings = lambda *_args: self.fail("adoption read later UI settings")
        self.adapter._generated_adopted(task_id, adopted, "")
        self.assertEqual(len(self.coordinator.prepares), 1)
        arguments, options = self.coordinator.prepares[0]
        self.assertEqual(Path(arguments[0]), project)
        self.assertEqual(arguments[2]["language"], "en")
        self.assertEqual(arguments[3], request.postprocess_settings)
        self.assertEqual(options["task_id"], result["task_id"])
        self.assertEqual(self.events[-1][0], "air.generated")
        self.assertEqual(self.events[-1][1]["project_path"], str(project))
        self.assertEqual(self.events[-1][1]["project_id"], config["project_id"])
        self.assertEqual(self.events[-1][1]["language"], "en")
        self.assertEqual(self.events[-1][1]["task_id"], task_id)
        self.assertEqual(self.events[-1][1]["preparation_errors"], [])
        duplicate = air.apply_air_task_result(project, frozen_request, inventory, "en")
        self.adapter._generated_adopted(task_id, duplicate, "")
        self.assertEqual(len(self.coordinator.prepares), 1)
        row = air.load_air_store(project)["languages"]["en"]["items"][key]
        # The preparation boundary has not committed the generated audio yet.
        self.assertEqual(row["pending_generated_audio"]["task_id"], task_id)
        self.assertIsNone(row["current_audio"])
        from voicepack_backend.audio_tracks import finish_generated_candidate
        self.assertTrue(finish_generated_candidate(project, arguments[2], commit=True))
        row = air.load_air_store(project)["languages"]["en"]["items"][key]
        self.assertEqual(row["current_audio"]["task_id"], task_id)
        air.register_air_external_source(project, key, self.source, config["speakers"][0]["id"],
            language="en", expected_text_revision=row["text_revision"],
            expected_audio_id=row["current_audio"]["audio_id"])
        self.adapter._generated_adopted(task_id, adopted, "")
        self.assertEqual(len(self.coordinator.prepares), 1, "late adoption cannot prepare a replacement source")

    def test_tools_cannot_generate_or_touch_model_services(self):
        snapshot, key = self.initialized()
        self.backend.flow = SimpleNamespace(train=object(), air_submit=lambda *_args, **_kwargs:
            self.fail("tools reached a model service"))
        with self.assertRaises(ProjectOpsError) as raised:
            self.adapter.audio_generate(self.request(item_id=key, expected_revision=snapshot["revision"]))
        self.assertEqual(raised.exception.code, "bad_params")
        self.assertEqual(raised.exception.params, {"field": "workflow"})


if __name__ == "__main__":
    unittest.main()
