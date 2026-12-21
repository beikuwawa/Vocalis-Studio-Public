"""Navigation readiness uses real isolated registry/run files and synthetic weights."""
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.local_gsv import LocalGsvStore
from voicepack_backend.project_paths import project_record, speaker_path, trained_export_directory
from voicepack_backend.training_drafts import TrainingDraftStore
from voicepack_backend.storage import read_json, write_json
from voicepack_backend.synthesis_draft import AudioDraftStore
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.training_ops import TrainingOps
from voicepack_service.flow_ops import FlowOps


class ProductionEntryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="training entry ")
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name).resolve()
        settings = patch.dict(os.environ, VOCALIS_SETTINGS_DIR=str(self.project / "settings"))
        settings.start()
        self.addCleanup(settings.stop)
        self.sid = "speaker1"
        speakers = [{"id": self.sid, "name": "Test"}]
        write_json(self.project / "project.json", {"speakers": speakers})
        self.store = {}
        self.ops = TrainingOps(task_manager=SimpleNamespace(
            get=self.store.get, records=lambda project=None: list(self.store.values()),
            record_changed=SimpleNamespace(connect=lambda slot: None)))
        self.ops.session = {
            "path": self.project, "speaker_id": self.sid,
            "config": {"speakers": speakers},
            "document": {"project_id": "project1", "speakers": {self.sid: {"selected_version": "v4"}}},
            "v5_document": {"speakers": {self.sid: {}}},
        }
        self.events = []
        self.ops._send_event = lambda op, payload: self.events.append((op, payload))
        self.index = speaker_path(self.project, self.sid, "models") / "index.json"
        self.rows = []

    def export(self, kind, dataset="dataset1", final=None):
        task = kind + str(len(self.rows))
        request = {"project_path": str(self.project), "project_id": "project1", "speaker_id": self.sid,
                   "gsv_version": "v4", "kind": kind, "task_id": task}
        path = trained_export_directory(request) / (task + ".pth")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"navigation metadata fixture")
        row = {**request, "dataset_id": dataset, "verified_loadable": True,
               "sha256": "a" * 64, "path": str(path)}
        if final is not None:
            row["final"] = final
        self.rows.append(row)
        write_json(self.index, {"schema_version": 1, "records": self.rows})
        run = speaker_path(self.project, self.sid, "training") / "v4" / task / "run.json"
        state = speaker_path(self.project, self.sid, "tasks") / task / "state.json"
        write_json(run, {"task_id": task, "request": request, "kind": kind, "validated": True,
                         "dataset_id": dataset, "exports": [str(path)], "state": "succeeded",
                         "source_fingerprint": "fixture-source",
                         "base_model_hashes": {"pretrained_g": [{"sha256": "b" * 64}]}})
        write_json(state, {"task_id": task, "request": request, "status": "succeeded"})
        self.store[task] = SimpleNamespace(request=SimpleNamespace(**request), status="succeeded",
                                           task_id=task, created_at="", message="", stage="done",
                                           progress=1., error="")
        return task, path, state

    def ready(self):
        return self.ops.check_status()["production"]["ready"]

    def opened_gsv_project(self):
        config = {"project_id": "project1", "workflow": "gsv", "category": "air",
                  "speakers": [{"id": "another", "name": "First"}, {"id": self.sid, "name": "Test"}]}
        self.ops.project_ops.opened = {"path": self.project, "config": config}
        drafts = TrainingDraftStore(self.project, config)
        doc = drafts.load()
        doc["speakers"][self.sid]["selected_version"] = "v4"
        write_json(drafts.path, doc)
        return {"path": str(self.project), "project_id": "project1", "speaker_id": self.sid, "version": "v4"}

    def test_resume_needs_both_production_history_and_current_trained_pair(self):
        payload = self.opened_gsv_project()
        self.export("sovits_train")
        with self.assertRaisesRegex(ProjectOpsError, "model_not_ready"):
            self.ops.enter_production(payload)
        self.assertFalse(project_record(self.project, "workspace_navigation.json").exists())
        _, weight, _ = self.export("gpt_train")
        self.assertEqual(self.ops.project_ops.production_speakers(), [])
        with self.assertRaisesRegex(ProjectOpsError, "session_required"):
            self.ops.enter_production({**payload, "project_id": "unrelated"})
        self.ops.enter_production(payload)
        reopened = TrainingOps(task_manager=self.ops.task_manager)
        reopened.project_ops.opened = {"path": self.project, "config": self.ops.project_ops.opened["config"]}
        candidates = reopened.project_ops.production_speakers()
        self.assertEqual(candidates, [self.sid])
        self.assertEqual(reopened.restore_production(candidates), self.sid)
        self.assertEqual(reopened.session["speaker_id"], self.sid)
        weight.unlink()
        self.assertEqual(reopened.restore_production(candidates), "")

    def test_legacy_track_owner_and_tools_are_isolated_without_writing_bookmark(self):
        self.opened_gsv_project()
        self.export("sovits_train")
        self.export("gpt_train")
        record = {"kind": "audio_track", "base_id": "existing", "ready_status": "ready",
                  "project_id": "project1", "speaker_id": self.sid}
        index = project_record(self.project, "audio_tracks.json")
        write_json(index, {"schema_version": 1, "records": {
            "a": record, "b": {**record, "speaker_id": "another", "project_id": "foreign"},
            "c": {**record, "speaker_id": "another", "ready_status": "pending"}}})
        original = index.read_bytes()
        candidates = self.ops.project_ops.production_speakers()
        self.assertEqual(candidates, [self.sid])
        self.assertEqual(self.ops.restore_production(candidates), self.sid)
        self.assertEqual(index.read_bytes(), original)
        self.assertFalse(project_record(self.project, "workspace_navigation.json").exists())
        self.ops.project_ops.opened["config"]["workflow"] = "tools"
        self.assertEqual(self.ops.project_ops.production_speakers(), [])

    def test_resumed_second_speaker_freezes_own_models_and_saved_reference(self):
        payload = self.opened_gsv_project()
        _, sovits, _ = self.export("sovits_train", final=True)
        _, gpt, _ = self.export("gpt_train", final=True)
        store = AudioDraftStore(self.project, "project1", self.sid)
        reference = self.project / "second speaker.wav"
        with wave.open(str(reference), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00" * 48000)
        data, revision = store.load("zh")
        store.save({**data, "ref_audio_path": str(reference), "prompt_text": "参考", "prompt_lang": "all_zh"},
                   revision)
        self.ops.enter_production(payload)
        requests = []
        # Capture the request where it would enter the GPU queue.
        def capture(request):
            requests.append(request)
            return "captured"

        self.ops.task_manager.submit = capture
        reopened = TrainingOps(task_manager=self.ops.task_manager)
        reopened.project_ops.opened = {"path": self.project, "config": self.ops.project_ops.opened["config"]}
        self.assertEqual(reopened.restore_production(reopened.project_ops.production_speakers()), self.sid)
        flow = FlowOps(reopened)
        items = [{"item_id": "vws_low", "text": "low"}]
        with self.assertRaises(ProjectOpsError) as missing:
            flow.air_submit(items, "en")
        self.assertEqual(missing.exception.code, "local_gsv_required")
        self.assertEqual(requests, [])

        # Supply a detection result, not a running SDK. Exercise real activation and bundle resolution.
        root = self.project / "test-gsv"
        root.mkdir()
        profile = {
            "family": "native", "adapter": "native", "identity": "fixture-v4",
            "root": str(root), "shared": str(root), "python": sys.executable,
            "capabilities": {"v4": {"inference": {"available": True}}}, "asr_checks": {},
        }
        LocalGsvStore().activate({"family": "native", "profile": profile})
        flow.air_submit(items, "en")
        self.assertEqual(len(requests), 1)
        request = requests[0]
        self.assertEqual(request.inputs["local_gsv_source"]["identity"], profile["identity"])
        self.assertEqual((request.project_id, request.speaker_id, request.gsv_version),
                         ("project1", self.sid, "v4"))
        self.assertEqual((Path(request.inputs["sovits_export"]), Path(request.inputs["gpt_export"])),
                         (sovits, gpt))
        self.assertEqual(Path(request.inputs["ref_audio_path"]), reference)
        self.assertEqual((request.parameters["text_lang"], request.parameters["prompt_lang"]), ("en", "all_zh"))

    def test_first_inference_uses_current_final_pair_without_registering_success(self):
        self.export("sovits_train", final=False)
        self.export("gpt_train", final=True)
        flow = FlowOps(self.ops)
        self.assertEqual(flow._usable_pairs("v4"), [])
        self.assertFalse(self.ready())
        _, first, _ = self.export("sovits_train", final=True)
        candidate = flow._usable_pairs("v4")[0]
        self.assertEqual(candidate["sovits_export"], str(first))
        self.assertFalse(candidate["verified_synthesis"])
        self.assertTrue(self.ready())
        pairs = self.index.with_name("pairs.json")
        self.assertFalse(pairs.exists())
        verified = {**candidate, "project_id": "project1", "gsv_version": "v4",
                    "speaker_id": self.sid, "status": "usable", "verified_synthesis": True}
        write_json(pairs, {"records": [verified]})
        self.assertTrue(flow._usable_pairs("v4")[0]["verified_synthesis"])
        # A newer final with identical fixture bytes still has its own exact path.
        _, second, _ = self.export("sovits_train", final=True)
        selected = flow._usable_pairs("v4")[0]
        self.assertEqual(selected["sovits_export"], str(second))
        self.assertFalse(selected["verified_synthesis"])
        self.export("gpt_train", dataset="other", final=True)
        self.assertEqual(flow._usable_pairs("v4"), [])
        self.assertFalse(self.ready())
        second.unlink()
        self.assertEqual(flow._usable_pairs("v4"), [])
        self.assertEqual(read_json(pairs)["records"], [verified])

    def test_matching_pair_and_terminal_refresh_do_not_hash_or_require_audition(self):
        with patch("voicepack_backend.inference.file_hash", side_effect=AssertionError("no weight reads")):
            self.assertFalse(self.ready())
            self.export("sovits_train")
            self.assertFalse(self.ready())
            task, path, _ = self.export("gpt_train")
            self.ops._on_record_changed(task)
            self.assertEqual(self.events[-1][1]["training_kind"], "gpt_train")
            self.assertEqual(self.events[-1][1]["status"], "succeeded")
            status = self.events[-1][1]["production"]
            self.assertEqual(status, {"ready": True, "path": str(self.project),
                                      "speaker_id": self.sid, "version": "v4"})
            path.unlink()
            self.assertFalse(self.ready())

    def test_mismatching_dataset_failed_task_and_foreign_owner_are_not_ready(self):
        self.export("gpt_train")
        self.export("sovits_train", "unrelated")
        self.assertFalse(self.ready())
        _, _, state = self.export("sovits_train")
        self.assertTrue(self.ready())
        data = read_json(state)
        write_json(state, {**data, "status": "failed"})
        self.assertFalse(self.ready())
        data["request"]["project_id"] = "other_project"
        write_json(state, data)
        self.assertFalse(self.ready())

    def test_unverified_index_version_and_malformed_records(self):
        self.export("gpt_train")
        self.export("sovits_train")
        self.rows[0]["verified_loadable"] = False
        write_json(self.index, {"records": self.rows})
        self.assertFalse(self.ready())
        self.rows[0]["verified_loadable"] = True
        write_json(self.index, {"records": self.rows})
        self.ops.session["document"]["speakers"][self.sid]["selected_version"] = "v2ProPlus"
        self.assertFalse(self.ready())
        self.ops.session["document"]["speakers"][self.sid]["selected_version"] = "v4"
        write_json(self.index, {"records": [None]})
        self.assertFalse(self.ready())
