"""Real isolated QCore monitor + exact-route WAV adoption; no GUI/model/DSP.

The component fixture is never executed. Directory adoption must not run DSP.
Explicit imports use a PCM fixture at the processing boundary.
"""
import copy
import os
import tempfile
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication, QEvent, QThreadPool

from voicepack_backend import air_voicepack as air, audio_state, land_voicepack as land
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.audio_tracks import get_track
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.product_context import export_paths
from voicepack_backend.project_paths import project_record
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.tool_paths import override_tool_paths
from voicepack_service.air_audio_ops import AirAudioOps
from voicepack_service.air_ops import AirOps
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


def pcm(path, value=1500):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as stream:
        # Match the delivery format so adoption never needs an external resampler.
        stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        stream.writeframes(value.to_bytes(2, "little", signed=True) * 9600)
    return path


class CompletedCurrentTrackServiceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="completion-service-")
        self.root = Path(self.temporary.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.projects = ProjectOps(ProjectStore(self.root / "recent.json", settings_store=settings))
        self.owners, self.events = [], []
        self.stack = []
        component = self.root / "app/tool/ffmpeg/ffmpeg.exe"
        component.parent.mkdir(parents=True)
        component.write_bytes(b"identity fixture, never executed")
        self.tools = override_tool_paths(self.root / "app")
        self.tools.__enter__()
        for replacement in (patch.dict(os.environ, {"VOCALIS_PEAKS_CACHE": str(self.root / "peaks")}),
                patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")),
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("gain")),
                patch("voicepack_backend.manual_audio_processing._scan", side_effect=AssertionError("measurement"))):
            replacement.start()
            self.stack.append(replacement)

    def tearDown(self):
        for owner in self.owners:
            owner._completion_stop()
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        for owner in self.owners:
            if owner._completion_monitor is not None:
                owner._completion_monitor.deleteLater()
            if owner._completion_signals is not None:
                owner._completion_signals.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for replacement in reversed(self.stack):
            replacement.stop()
        self.tools.__exit__(None, None, None)
        self.temporary.cleanup()

    def wait(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            self.app.processEvents()
            if predicate():
                return
            time.sleep(.005)
        self.fail("completion deadline; events=" + repr([
            (op, value.get("state"), value.get("detail")) for op, value in self.events[-4:]]))

    def context(self, category="land", workflow="tools", language="zh"):
        name = category + workflow + language + str(len(self.owners))
        created = self.projects.create({"workflow": workflow, "category": category, "name": name,
            "parent_dir": str(self.root / "projects"), "language": language,
            "lyrics_mode": "later" if category == "land" and workflow == "gsv" else "",
            "speakers": ["speaker"] if workflow == "gsv" else []})
        project, config = Path(created["path"]), created["config"]
        train = None
        if workflow == "gsv":
            session = {"path": project, "config": config, "speaker_id": config["speakers"][0]["id"]}
            train = SimpleNamespace(session=session, _require_session=lambda: session,
                task_manager=SimpleNamespace(has_active=lambda _project: False))
        backend = LandOps(train, project_ops=self.projects)
        self.owners.append(backend)
        if category == "air":
            authority = AirOps(self.projects, train)
            ops = AirAudioOps(authority, audio_backend=backend)
            snapshot = authority.store_ensure({"project_id": config["project_id"], "language": language})
            store = air.load_air_store(project)
            partition = store["languages"][language]
        else:
            ops = backend
            snapshot = ops.store_ensure({})
            store = partition = land.load_land_store(project)
        ops.bind_events(lambda op, payload: self.events.append((op, copy.deepcopy(payload))))
        key = partition["order"][0]
        row = dict(partition["items"][key], item_id=key)
        settings, _revision = ExportSettingsStore(project).load()
        target = export_paths(project, settings, [row], config)[key]
        payload = {"project_id": config["project_id"], "language": language,
            "context_generation": len(self.owners), "item_id": key, "expected_revision": snapshot["revision"],
            "blocked": False}
        return ops, backend, project, config, key, target, payload

    def watch(self, ops, payload):
        started = ops.completion_start(payload)
        return {**payload, "watch_id": started["watch_id"]}

    def last(self, watch, state):
        return next((value for _op, value in reversed(self.events)
            if value.get("watch_id") == watch and value.get("state") == state), None)

    def test_legacy_contexts_use_exact_complete_order_and_adopt_selected_file_without_dsp(self):
        ops, owner, project, config, key, target, payload = self.context("land", "gsv")
        original = pcm(target).read_bytes()
        selected = self.watch(ops, payload)
        ops.completion_select(selected)
        self.wait(lambda: self.last(selected["watch_id"], "ready"))
        event = self.last(selected["watch_id"], "ready")
        self.assertEqual(event["total"], 1103)
        self.assertEqual([r["item_id"] for r in owner._completion_loaded["rows"]],
                         land.load_land_store(project)["order"])
        self.assertEqual(event["completed_ids"], [key])
        self.assertEqual(event["project_id"], config["project_id"])
        self.assertEqual(event["speaker_id"], config["speakers"][0]["id"])
        # "ready" adoption commits a track. Peaks are projected by
        # the existing asynchronous worker on first waveform request.
        self.wait(lambda: ops.audio_get(payload)["state"] == "ready")
        projection = ops.audio_get(payload)
        self.assertEqual(projection["state"], "ready")
        self.assertEqual(projection["project_id"], config["project_id"])
        self.assertEqual(projection["project_path"], str(project))
        self.assertEqual(projection["speaker_id"], config["speakers"][0]["id"])
        self.assertEqual(projection["category"], "land")
        self.assertEqual(Path(projection["audio_path"]).read_bytes(), original)
        self.assertEqual(target.read_bytes(), original)
        native = land.load_land_store(project)["items"][key]
        item = land.land_audio_item(native)
        track = get_track(project, item, verify_file=True)
        self.assertEqual(track["measurement"]["processing_mode"], "existing_export")
        self.assertEqual(projection["preparation_id"], track["preparation_id"])
        self.assertEqual(projection["source_sha256"], item["sha256"])
        self.assertIsNone(track["measurement"]["target_met"])
        self.assertTrue(any(op == "land.audio.changed" and value["item_id"] == key for op, value in self.events))
        ops.completion_stop(selected)
        self.assertFalse(owner._completion_monitor.file_watcher.files())
        self.assertFalse(owner._completion_monitor.directory_watcher.directories())

    def test_blocked_selection_unknown_scope_and_single_failed_fingerprint_retry(self):
        ops, owner, project, _config, key, target, payload = self.context("land", "gsv")
        pcm(target)
        selected = self.watch(ops, dict(payload, blocked=True))
        ops.completion_select(dict(selected, blocked=True))
        self.wait(lambda: self.last(selected["watch_id"], "blocked"))
        self.assertIsNone(land.load_land_store(project)["items"][key]["current_audio"])
        with self.assertRaises(ProjectOpsError):
            ops.completion_select({**selected, "watch_id": "other"})
        with self.assertRaises(ProjectOpsError):
            ops.completion_select({**selected, "blocked": None})
        store = land.load_land_store(project)
        changed = land.update_land_text(project, key, "updated", store["revision"])
        with patch.object(owner, "_completion_submit", wraps=owner._completion_submit) as submitted:
            ops.completion_select(dict(selected, blocked=False))
            self.wait(lambda: self.last(selected["watch_id"], "error"))
            self.assertEqual(sum(call.args[0] == "adopt" for call in submitted.call_args_list), 1)
            owner._completion_monitor.refresh()
            self.wait(lambda: not owner._completion_snapshot.get("checking"))
            self.assertEqual(sum(call.args[0] == "adopt" for call in submitted.call_args_list), 1)
            before = len([value for _op, value in self.events if value.get("state") == "error"])
            unrelated = ("other-item", ("unrelated-observation", (1, 2, 3, 4, 5)))
            owner._completion_failed.add(unrelated)
            ops.completion_select(dict(selected, blocked=False, retry=True))
            self.wait(lambda: len([value for _op, value in self.events if value.get("state") == "error"]) > before)
            self.assertEqual(sum(call.args[0] == "adopt" for call in submitted.call_args_list), 2)
            self.assertIn(unrelated, owner._completion_failed)
            ops.completion_select(dict(selected, blocked=False, expected_revision=changed["revision"]))
            self.app.processEvents()
            self.assertEqual(sum(call.args[0] == "adopt" for call in submitted.call_args_list), 2,
                "a refreshed revision is not an explicit retry")
            ops.completion_select(dict(selected, blocked=False, expected_revision=changed["revision"], retry=True))
            self.wait(lambda: self.last(selected["watch_id"], "ready"))

    def test_explicit_import_observation_wins_over_unchanged_existing_file(self):
        for category in ("land", "air"):
            ops, owner, project, _config, key, target, payload = self.context(category)
            pcm(target)
            selected = self.watch(ops, payload)
            ops.completion_select(dict(selected, blocked=True))
            self.wait(lambda: self.last(selected["watch_id"], "observed")
                      and key in owner._completion_public()["directory_revisions"])
            observed = owner._completion_public()["directory_revisions"][key]
            source = pcm(self.root / (category + "manual.wav"), value=2400)
            with patch.object(ops, "_start_prepare", return_value="boundary-only") as prepare:
                imported = ops.audio_import({**payload, "path": str(source)})
            self.assertEqual(prepare.call_count, 1, "ordinary preparation is recorded, not executed")
            result = ops.completion_select(dict(selected, blocked=False, expected_revision=imported["revision"]))
            self.assertEqual(result["state"], "observed")
            self.assertEqual(result["directory_revisions"][key], observed)
            row = air.load_air_store(project)["languages"]["zh"]["items"][key] if category == "air" else land.load_land_store(project)["items"][key]
            self.assertEqual(row["current_audio"]["audio_id"], imported["item"]["audio_id"])
            self.assertIn("completion_observed", row["current_audio"]["metadata"])
            self.assertNotIn("completed_export", row["current_audio"]["metadata"])
            ops.completion_stop(selected)

    def test_air_directory_and_current_draft_are_separate_until_explicit_export(self):
        from voicepack_backend.air_distribution import audit_air_distribution
        from voicepack_backend.audio_preparation import prepare_audio_items
        from voicepack_backend.audio_processing import pcm16_info
        from voicepack_backend.audio_tracks import publish_track_items
        from voicepack_backend.storage import file_hash

        ops, owner, project, config, key, target, payload = self.context("air", "gsv")
        pcm(target, 1000)
        selected = self.watch(ops, payload)
        ops.completion_select(selected)
        self.wait(lambda: key in owner._completion_public()["directory_revisions"])
        self.wait(lambda: ops.audio_get(payload)["audio_path"] == str(target))

        def row():
            return air.load_air_store(project, language="zh", slot_ids=(key,))["languages"]["zh"]["items"][key]

        self.assertFalse(row().get("current_audio"))
        self.assertFalse(project_record(project, "audio_tracks.json").exists())
        initial_history = copy.deepcopy(row()["history"])
        source1 = pcm(self.root / "drop-1.wav", 1700)
        source2 = pcm(self.root / "drop-2.wav", 2400)
        before = target.read_bytes()

        def pcm_result(source, *args, processing_policy, **kwargs):
            info = pcm16_info(source)
            return dict(info, path=str(source), sha256=file_hash(source),
                        measurement={"accepted": True, "processing_identity": processing_policy,
                                     "specification": info, "target_met": None})

        def import_draft(source):
            previous = row()["current_audio"]
            revision = ops.audio_get(payload)["revision"]
            with patch.object(ops, "_start_prepare", return_value="isolated-preparation") as prepare:
                response = ops.audio_import(dict(payload, path=str(source), expected_revision=revision))
            prepare.assert_called_once()
            _, item, settings = prepare.call_args.args
            self.assertEqual(response["state"], "preparing")
            if previous:
                self.assertEqual(response["item"]["audio_id"], previous["audio_id"])
                self.assertEqual(row()["current_audio"]["audio_id"], previous["audio_id"])
                self.assertEqual(row()["pending_generated_audio"]["audio_id"], item["audio_id"])
                self.assertNotEqual(item["audio_id"], previous["audio_id"])
                self.assertEqual(item["text"], previous["text"])
            # Run the actual preparation/commit after inspecting the queued state.
            with patch("voicepack_backend.audio_processing.process_audio", side_effect=pcm_result):
                prepared = prepare_audio_items([item], project_path=project, project_id=config["project_id"],
                    speaker_id=item["speaker_id"], task_id=item["task_id"], settings=settings)
            self.assertEqual(prepared["stats"]["ready"], 1, prepared["failures"])
            saved = row()
            self.assertFalse(saved.get("pending_generated_audio"))
            self.assertEqual(saved["current_audio"]["audio_id"], item["audio_id"])
            self.assertTrue(saved["current_audio"]["metadata"]["production_draft"])
            self.assertEqual(saved["history"], initial_history)
            self.wait(lambda: ops.audio_get(payload)["state"] == "ready")
            view = ops.audio_get(payload)
            self.assertEqual(view["audio_source"], "track")
            self.assertEqual(Path(view["source_path"]).read_bytes(), source.read_bytes())
            return air.air_audio_item(saved)

        first = import_draft(source1)
        second = import_draft(source2)
        self.assertNotEqual(first["audio_id"], second["audio_id"])
        self.assertEqual(target.read_bytes(), before)

        # A malformed exact file and a valid unrelated file are not a publication.
        target.write_bytes(b"incomplete WAV")
        pcm(target.parent / "unrelated.wav", 3000)
        self.wait(lambda: key not in owner._completion_public()["directory_revisions"])
        self.assertEqual(row()["current_audio"]["audio_id"], second["audio_id"])
        target.unlink()
        self.app.processEvents()
        self.assertEqual(ops.audio_get(payload)["source_path"], second["audio_path"])

        # The audit sees the new file; observing it cannot discard a sealed draft.
        external = pcm(target, 3200).read_bytes()
        self.wait(lambda: key in owner._completion_public()["directory_revisions"])
        audit = audit_air_distribution(project, directory_authority=True)
        self.assertEqual(audit["items"][0]["sha256"], file_hash(target))
        self.assertEqual(row()["current_audio"]["audio_id"], second["audio_id"])
        self.assertEqual(ops.audio_get(payload)["source_path"], second["audio_path"])

        item = import_draft(pcm(self.root / "drop-d.wav", 3400))
        self.assertEqual(target.read_bytes(), external)
        track = get_track(project, item, verify_file=True)
        settings, _ = ExportSettingsStore(project).load()
        old_stamp = owner._completion_public()["directory_revisions"][key]
        result = publish_track_items([item], target.parent, project_path=project,
            project_id=config["project_id"], speaker_id=item["speaker_id"], task_id=item["task_id"],
            settings=settings, track_records=[track], direct_track_export=True,
            replace_existing=True, expected_targets={str(target): file_hash(target)})
        self.assertEqual(result["stats"]["exported"], 1, result["failures"])
        self.assertEqual(target.read_bytes(), Path(track["delivery_path"]).read_bytes())
        self.wait(lambda: key in owner._completion_public()["directory_revisions"]
                  and owner._completion_public()["directory_revisions"][key] != old_stamp)
        self.wait(lambda: owner._completion_audio_states.get(key, {}).get("audio_status") == "exported")
        # Own publication keeps the editable clip. Changed external bytes get a
        # read-only preview. Removing them restores the latest clip.
        self.wait(lambda: ops.audio_get(payload)["state"] == "ready")
        self.assertEqual(ops.audio_get(payload)["audio_source"], "track")
        self.assertEqual(ops.audio_get(payload)["audio_path"], track["audio_path"])
        self.assertEqual(row()["current_audio"]["audio_id"], item["audio_id"])

        pcm(target, 3500)
        self.wait(lambda: (preview := ops.audio_get(payload))["audio_source"] == "directory_preview"
                  and preview["audio_path"] == str(target))
        self.assertEqual(row()["current_audio"]["audio_id"], item["audio_id"])
        target.unlink()
        self.wait(lambda: key not in owner._completion_public()["directory_revisions"])
        self.wait(lambda: ops.audio_get(payload)["state"] == "ready")
        self.assertEqual(ops.audio_get(payload)["audio_path"], track["audio_path"])
        self.assertEqual(row()["current_audio"]["audio_id"], item["audio_id"])
        self.assertEqual(row()["history"], initial_history)
        ops.completion_stop(selected)

    def test_generated_candidate_only_replaces_current_on_commit(self):
        from voicepack_backend.audio_tracks import finish_generated_candidate
        from voicepack_backend.storage import file_hash

        ops, _, project, _, key, target, payload = self.context("air", "gsv")
        before = pcm(target).read_bytes()
        with patch.object(ops, "_start_prepare", return_value="isolated-preparation"):
            ops.audio_import(dict(payload, path=str(pcm(self.root / "first.wav", 1700))))
        slot = air.load_air_store(project)["languages"]["zh"]["items"][key]
        previous = slot["current_audio"]
        history = copy.deepcopy(slot["history"])
        generated = pcm(project / "fixture-generated.wav", 2800)
        pending = dict(previous, audio_id="generated_draft_unique", task_id="generated_fixture",
                       replace_current_only=True, replace_prior_audio_id=previous["audio_id"],
                       path=str(generated), audio_path=str(generated), sha256=file_hash(generated), metadata={})
        for commit in (False, True):
            store = air.load_air_store(project)
            store["languages"]["zh"]["items"][key]["pending_generated_audio"] = pending
            air.save_air_store(project, store)
            self.assertTrue(finish_generated_candidate(project, pending, commit=commit))
            saved = air.load_air_store(project)["languages"]["zh"]["items"][key]
            expected = pending if commit else previous
            self.assertEqual(saved["current_audio"]["audio_id"], expected["audio_id"])
            self.assertEqual(saved["current_audio"]["text"], previous["text"])
            self.assertEqual(saved["current_audio"]["audio_path"], expected["audio_path"])
            self.assertFalse(saved.get("pending_generated_audio"))
            self.assertEqual(saved["history"], history)
            self.assertEqual(target.read_bytes(), before)

    def test_exact_directory_preview_is_ready_while_private_adoption_is_blocked(self):
        for category in ("air", "land"):
            for workflow in ("gsv", "tools"):
                with self.subTest(category=category, workflow=workflow):
                    self.check_directory_preview(category, workflow)

    def check_directory_preview(self, category, workflow):
        ops, owner, project, config, key, target, payload = self.context(category, workflow)
        if category == "land":
            payload["directory_preview_only"] = True

        def partition():
            if category == "air":
                return air.load_air_store(project)["languages"]["zh"]
            return land.load_land_store(project)

        store = partition()
        other = store["order"][1]
        settings, _ = ExportSettingsStore(project).load()
        other_path = export_paths(project, settings, [dict(store["items"][other], item_id=other)], config)[other]
        watch = self.watch(ops, dict(payload, blocked=True))
        ops.completion_select(dict(watch, blocked=True))
        self.wait(lambda: self.last(watch["watch_id"], "observed") is not None)
        self.assertFalse(owner._completion_public()["directory_revisions"])
        original = pcm(target, 1500).read_bytes()
        pcm(other_path, 2300)
        pcm(other_path.parent / "not_mapped.wav", 2400)
        views = {}
        def detected(item_id, expected):
            result = ops.audio_get(dict(payload, item_id=item_id))
            views[item_id] = result
            return result["state"] == "ready" and result["audio_path"] == str(expected)
        self.wait(lambda: detected(key, target) and detected(other, other_path))
        self.assertTrue(all(views[k]["track"]["directory_preview"] for k in views))
        self.assertTrue(all(Path(views[k]["peaks"]["path"]).is_file() for k in views))
        self.assertEqual(set(owner._completion_public()["directory_revisions"]), {key, other})
        event = ops.completion_select(dict(watch, blocked=False))
        self.assertEqual(event["state"], "observed")
        self.assertEqual(event["total"], 65 if category == "air" else len(store["order"]))
        self.assertEqual([r["item_id"] for r in owner._completion_loaded["rows"]], store["order"])
        self.assertCountEqual(event["completed_ids"], [key, other])
        self.assertEqual(event["project_id"], config["project_id"])
        self.assertEqual(event["speaker_id"], config["speakers"][0]["id"])
        projection = views[key]
        self.assertEqual(projection["project_id"], config["project_id"])
        self.assertEqual(projection["project_path"], str(project))
        self.assertEqual(projection["speaker_id"], config["speakers"][0]["id"])
        self.assertEqual(projection["category"], category)
        self.assertEqual(Path(projection["audio_path"]).read_bytes(), original)
        self.assertEqual(target.read_bytes(), original)
        self.assertEqual(projection["audio_source"], "directory_preview")
        observed = partition()
        self.assertFalse(any(observed["items"][i].get("current_audio") for i in (key, other)))
        old = views[key]["playback_sha256"]
        pcm(target, 3500)
        self.wait(lambda: detected(key, target) and views[key]["playback_sha256"] != old)
        target.unlink()
        self.wait(lambda: key not in owner._completion_public()["directory_revisions"])
        removed = ops.audio_get(dict(payload, item_id=key))
        self.assertFalse(removed["audio_path"])
        self.assertFalse(removed["peaks"])
        self.assertTrue(detected(other, other_path))
        final = partition()
        self.assertFalse(any(final["items"][i].get("current_audio") for i in (key, other)))
        ops.completion_stop(watch)
        self.assertFalse(owner._completion_monitor.file_watcher.files())
        self.assertFalse(owner._completion_monitor.directory_watcher.directories())

    def test_old_watch_can_stop_after_project_switch_and_late_load_does_not_apply(self):
        ops, owner, _project, _config, _key, _target, payload = self.context()
        selected = self.watch(ops, payload)
        other, other_owner, _project, _config, _key, _target, _payload = self.context("air", "tools", "en")
        self.assertTrue(ops.completion_stop(selected)["stopped"])
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        self.assertIsNone(owner._completion_loaded)
        self.assertEqual(owner._completion_watch, "")
        self.assertEqual(other_owner._completion_watch, "")

    def test_watcher_replacement_and_deletion_updates_current_origin_without_raw_fallback(self):
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                self.check_watcher_replacement(legacy)

    def check_watcher_replacement(self, legacy):
        from voicepack_backend import audio_state_migration
        ops, owner, project, _config, key, target, payload = self.context("land", "gsv")
        if legacy:
            audio_state_migration.rollback(project)
        pcm(target)
        selected = self.watch(ops, payload)
        ops.completion_select(selected)
        self.wait(lambda: self.last(selected["watch_id"], "ready"))
        first = land.load_land_store(project)["items"][key]["current_audio"]["audio_id"]
        pcm(target, value=2600)
        self.wait(lambda: land.load_land_store(project)["items"][key]["current_audio"]["audio_id"] != first)
        self.wait(lambda: not owner._completion_jobs)
        self.wait(lambda: ops.audio_get(payload)["state"] == "ready")
        target.unlink()
        self.wait(lambda: self.last(selected["watch_id"], "unavailable"))
        missing = ops.audio_get(payload)
        self.assertEqual(missing["state"], "error")
        self.assertEqual(missing["audio_path"], "")
        self.assertEqual(audio_state.enabled(project), not legacy)
        self.assertEqual(project_record(project, "audio_tracks.json").is_file(), legacy)
        item = land.land_audio_item(land.load_land_store(project)["items"][key])
        self.assertIsNotNone(get_track(project, item, verify_file=True))
        ops.completion_stop(selected)

    def test_directory_replacement_waits_for_active_edit_then_replaces_committed_base(self):
        ops, owner, project, _config, key, target, payload = self.context("land", "gsv")
        selected = self.watch(ops, payload)
        ops.completion_select(dict(selected, blocked=True))
        self.wait(lambda: owner._completion_monitor is not None)
        pcm(target)
        with patch.object(owner._completion_monitor, "refresh", wraps=owner._completion_monitor.refresh) as rescan:
            ops.completion_select(dict(selected, rescan=True, blocked=True))
            rescan.assert_called_once_with()
        self.wait(lambda: self.last(selected["watch_id"], "blocked"))
        self.assertIsNone(land.load_land_store(project)["items"][key]["current_audio"])
        ops.completion_select(selected)
        self.wait(lambda: self.last(selected["watch_id"], "ready"))
        selected["expected_revision"] = land.load_land_store(project)["revision"]
        edited = ops.audio_edit(dict(selected, operation="keep", selection=[.2, .8]))
        self.assertTrue(edited["can_undo"])
        item = land.land_audio_item(land.load_land_store(project)["items"][key])
        before = get_track(project, item, verify_file=True)
        from voicepack_backend.product_context import wav_header
        current_row = lambda: land.load_land_store(project)["items"][key]
        original_id = current_row()["current_audio"]["audio_id"]
        original_history = copy.deepcopy(current_row().get("audio_history", []))
        # A blocked frontend selection models actual unsaved text/trim/activity.
        ops.completion_select(dict(selected, blocked=True))
        pcm(target, value=2100)
        ops.completion_select(dict(selected, blocked=True, rescan=True))
        self.wait(lambda: (not owner._completion_snapshot.get("checking")
                  and tuple(owner._completion_snapshot["completed"][key]["fingerprint"]) == wav_header(target)))
        self.assertEqual(current_row()["current_audio"]["audio_id"], original_id)
        self.assertEqual(get_track(project, item, verify_file=True)["base_id"], before["base_id"])
        ops.completion_select(dict(selected, blocked=False))
        self.wait(lambda: current_row()["current_audio"]["audio_id"] != original_id and not owner._completion_jobs)
        self.wait(lambda: ops.audio_get(payload)["state"] == "ready")
        current = land.land_audio_item(current_row())
        after = get_track(project, current, verify_file=True)
        self.assertNotEqual(after["base_id"], before["base_id"])
        self.assertEqual(after["edit_revision"], 0)
        self.assertEqual(Path(ops.audio_get(payload)["audio_path"]).read_bytes(), target.read_bytes())
        self.assertEqual(current_row().get("audio_history", []), original_history)
        self.assertEqual(owner._completion_watch, selected["watch_id"])

    def test_manual_refresh_reloads_failed_mapping_once_in_existing_watch(self):
        ops, owner, _project, _config, _key, target, payload = self.context("land", "gsv")
        pcm(target)
        with patch("voicepack_service.land_ops._completion_work", side_effect=OSError("fixture mapping unavailable")):
            selected = self.watch(ops, payload)
            self.wait(lambda: self.last(selected["watch_id"], "error"))
        with patch.object(owner, "_completion_submit", wraps=owner._completion_submit) as submit:
            ops.completion_select(dict(selected, rescan=True))
            self.wait(lambda: self.last(selected["watch_id"], "ready"))
            self.assertEqual([call.args[0] for call in submit.call_args_list], ["load", "adopt"])
        self.assertEqual(owner._completion_watch, selected["watch_id"])

    def test_pending_projection_contains_frozen_source_owner_and_known_preparation(self):
        ops, _owner, project, config, key, _target, payload = self.context()
        empty = ops.audio_get(payload)
        self.assertEqual(empty["speaker_id"], config["speakers"][0]["id"])
        self.assertEqual(empty["project_id"], config["project_id"])
        source = pcm(self.root / "pending-source.wav")
        with patch.object(ops, "_start_prepare", return_value="not-executed"):
            imported = ops.audio_import({**payload, "path": str(source)})
        row = land.load_land_store(project)["items"][key]
        ops._coordinator = SimpleNamespace(preparation_record=lambda *_args, **_kwargs:
            {"state": "needs_manual", "preparation_id": "known-fixture-preparation"})
        pending = ops.audio_get(payload)
        self.assertEqual(pending["state"], "needs_manual")
        self.assertEqual(pending["speaker_id"], row["current_audio"]["speaker_id"])
        self.assertEqual(pending["audio_id"], imported["item"]["audio_id"])
        self.assertEqual(pending["source_sha256"], row["current_audio"]["sha256"])
        self.assertEqual(pending["preparation_id"], "known-fixture-preparation")
        item = land.land_audio_item(row)
        self.assertEqual(pending["source_identity"], {key: item.get(key) for key in (
            "project_id", "speaker_id", "item_id", "audio_id", "source_id", "task_id", "sha256", "text_revision")})
        self.assertEqual(pending["audio_path"], "")

    def test_injected_seal_failure_after_source_commit_requires_explicit_retry(self):
        ops, owner, project, _config, key, target, payload = self.context("land", "gsv")
        pcm(target)
        selected = self.watch(ops, payload)
        from voicepack_backend.land_audio import adopt_locked_land_source
        attempts = []

        def fail_first_seal(*args, **kwargs):
            attempts.append(args[1]["source_id"])
            if len(attempts) == 1:
                raise OSError("injected seal failure after real source registry commit")
            return adopt_locked_land_source(*args, **kwargs)

        with patch("voicepack_backend.land_audio.adopt_locked_land_source", side_effect=fail_first_seal):
            ops.completion_select(selected)
            self.wait(lambda: self.last(selected["watch_id"], "error"))
            store = land.load_land_store(project)
            revision = store["revision"]
            self.assertNotEqual(revision, payload["expected_revision"])
            registered = land.land_audio_item(store["items"][key])
            self.assertIsNone(get_track(project, registered, verify_file=True))
            print("SEAL_FAILURE_FIXTURE before_revision=%s registered_revision=%s seal_calls=%s" %
                (payload["expected_revision"], revision, len(attempts)))
            ops.completion_select(dict(selected, expected_revision=revision))
            owner._completion_monitor.refresh()
            self.wait(lambda: not owner._completion_snapshot.get("checking"))
            self.assertEqual(len(attempts), 1, "same observed failure cannot loop after its own store write")
            ops.completion_select(dict(selected, expected_revision=revision, retry=True))
            self.wait(lambda: self.last(selected["watch_id"], "ready"))
            self.assertEqual(len(attempts), 2)
            self.assertEqual(attempts[0], attempts[1], "retry resumes the source already registered by the failed call")
            self.assertIsNotNone(get_track(project, registered, verify_file=True))


if __name__ == "__main__":
    unittest.main()
