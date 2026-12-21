"""Retained-model selection uses real isolated model records and draft storage."""
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.project_paths import speaker_path, trained_export_directory
from voicepack_backend.storage import read_json, write_json
from voicepack_backend.synthesis_draft import AudioDraftStore, selected_model_paths
from voicepack_service.flow_ops import FlowOps
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.training_ops import TrainingOps


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="model selection ")
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name).resolve()
        self.requests = []
        self.records = []
        self.models = []
        self.config = {"project_id": "project1", "name": "Test", "workflow": "gsv", "category": "air",
                       "language": "zh", "speakers": [{"id": "speaker1", "name": "Speaker one"},
                                                        {"id": "speaker2", "name": "Speaker two"}]}
        write_json(self.project / "project.json", self.config)
        manager = SimpleNamespace(submit=self.capture, records=lambda *_: self.records)
        self.training = TrainingOps(task_manager=manager)
        self.training.session = {
            "path": self.project, "config": self.config, "speaker_id": "speaker1",
            "document": {"project_id": "project1", "speakers": {
                "speaker1": {"selected_version": "v4"}, "speaker2": {"selected_version": "v4"}}},
            "v5_document": {"speakers": {"speaker1": {}, "speaker2": {}}},
        }
        self.flow = FlowOps(self.training)
        self.reference = self.project / "reference.wav"
        with wave.open(str(self.reference), "wb") as wav:
            wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x01\x00" * 48000)
        store = AudioDraftStore(self.project, "project1", "speaker1")
        draft, revision = store.load()
        store.save({**draft, "ref_audio_path": str(self.reference), "prompt_text": "Reference",
                    "prompt_lang": "en"}, revision)

    def capture(self, request):
        self.requests.append(request)
        return "captured_" + str(len(self.requests))

    def export(self, role, epoch, *, final=False, dataset="dataset1", task=None, version="v4"):
        task = task or role + "_task_" + str(len(self.models))
        kind = role + "_train"
        request = {"project_path": str(self.project), "project_id": "project1", "speaker_id": "speaker1",
                   "gsv_version": version, "kind": kind, "task_id": task}
        path = trained_export_directory(request) / (task + "_" + str(epoch) + ".pth")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic inference export")
        row = {**request, "dataset_id": dataset, "verified_loadable": True,
               "sha256": "a" * 64, "path": str(path), "epoch": epoch, "final": final}
        self.models.append(row)
        index = speaker_path(self.project, "speaker1", "models") / "index.json"
        write_json(index, {"schema_version": 1, "records": self.models})
        run_path = speaker_path(self.project, "speaker1", "training") / version / task / "run.json"
        exports = [item["path"] for item in self.models if item["task_id"] == task]
        write_json(run_path, {"task_id": task, "request": request, "kind": kind, "validated": True,
                              "dataset_id": dataset, "exports": exports, "state": "succeeded",
                              "source_fingerprint": "fixture-source",
                              "base_model_hashes": {"pretrained_g": [{"sha256": "b" * 64}]}})
        state = speaker_path(self.project, "speaker1", "tasks") / task / "state.json"
        write_json(state, {"task_id": task, "request": request, "status": "succeeded"})
        return path

    def select(self, role, path):
        snapshot = self.flow.infer_options()["model_selection"]
        model = next(row for row in snapshot[role] if row["path"] == str(path))
        return self.flow.models_select({"role": role, "model_id": model["id"]})

    def test_shared_request_selection_and_frozen_history(self):
        sovits6 = self.export("sovits", 6)
        self.export("sovits", 20, final=True)
        self.export("gpt", 10)
        gpt20 = self.export("gpt", 20, final=True)
        with patch("voicepack_backend.inference.file_hash", side_effect=AssertionError("no weight scan")):
            self.select("sovits", sovits6)
            self.select("gpt", gpt20)
            self.flow.infer_start({"text": "Hello", "ref_audio_path": str(self.reference),
                                   "prompt_text": "Reference", "prompt_lang": "en"})
            self.flow.air_submit([{"item_id": "vws_low", "text": "low"}], "en")
            self.config["category"] = "land"
            self.flow.land_submit([{"item_id": "land_slot", "text": "Test"}])
        for request in self.requests:
            self.assertEqual(Path(request.inputs["sovits_export"]), sovits6)
            self.assertEqual(Path(request.inputs["gpt_export"]), gpt20)
            frozen = request.parameters["model_selection"]
            self.assertEqual((frozen["sovits"]["epoch"], frozen["gpt"]["epoch"]), (6, 20))
            self.assertEqual(Path(request.inputs["sovits_run"]).name, frozen["sovits"]["task_id"])
            self.assertEqual(Path(request.inputs["gpt_run"]).name, frozen["gpt"]["task_id"])
        self.assertEqual(self.requests[1].parameters["text_lang"], "en")
        self.assertEqual(self.requests[1].parameters["prompt_lang"], "en")
        old_request = self.requests[0]
        other = self.export("sovits", 17)
        self.select("sovits", other)
        self.assertEqual(Path(old_request.inputs["sovits_export"]), sovits6)
        self.records = [SimpleNamespace(task_id="audition", request=old_request, status="succeeded",
                                        outputs=[], error="", progress=100, updated_at="now")]
        self.assertEqual(self.flow.infer_history()["items"][0]["model_selection"],
                         old_request.parameters["model_selection"])

    def test_configuration_prefers_project_models_and_commits_pair_together(self):
        empty = self.flow.models_external_get()
        self.assertEqual(empty["trained_candidates"], {"gpt": [], "sovits": []})
        sovits = self.export("sovits", 10, final=True)
        earlier = self.export("gpt", 5)
        gpt = self.export("gpt", 15, final=True)
        session = self.flow.models_external_get()
        self.assertEqual(session["trained_candidates"]["gpt"][0]["path"], str(gpt))
        self.assertEqual(session["trained_candidates"]["sovits"][0]["path"], str(sovits))
        earlier_id = next(row["id"] for row in session["trained_candidates"]["gpt"] if row["path"] == str(earlier))
        result = self.flow.models_external_update({
            "speaker_id": "speaker1", "version": "v4", "gpt_model_id": earlier_id,
            "sovits_model_id": session["trained_initial"]["sovits"],
        })["model_selection"]
        self.assertEqual(result["selected_gpt"], earlier_id)
        self.assertFalse(result["external"]["configured"])
        self.assertEqual(self.flow.models_external_get()["trained_initial"]["gpt"], earlier_id)


    def test_reopen_owner_isolation_and_protected_paths(self):
        first = self.export("sovits", 6)
        second = self.export("sovits", 6, final=True)
        gpt = self.export("gpt", 20, final=True)
        self.select("sovits", first)
        self.select("gpt", gpt)
        reopened = FlowOps(self.training).infer_options()["model_selection"]
        self.assertEqual(len({row["id"] for row in reopened["sovits"]}), 2)
        self.assertTrue(reopened["explicit"])
        self.assertEqual(set(selected_model_paths(self.project, "project1", "speaker1")), {str(first), str(gpt)})
        store = AudioDraftStore(self.project, "project1", "speaker1")
        raw = read_json(store.path)["settings"]["model_selection"]["v4"]
        self.assertFalse(Path(raw["sovits"]["path"]).is_absolute())
        self.training.session["speaker_id"] = "speaker2"
        snapshot = self.flow.infer_options()["model_selection"]
        self.assertFalse(snapshot["explicit"])
        self.assertEqual(snapshot["sovits"], [])
        self.training.session["speaker_id"] = "speaker1"
        self.training.session["document"]["speakers"]["speaker1"]["selected_version"] = "v2ProPlus"
        snapshot = self.flow.infer_options()["model_selection"]
        self.assertFalse(snapshot["explicit"])
        self.assertEqual(snapshot["gpt"], [])
        self.assertTrue(second.exists())

        other = self.project / "another project"
        other.mkdir()
        other_config = {**self.config, "project_id": "project2"}
        write_json(other / "project.json", other_config)
        self.training.session["path"] = other
        self.training.session["config"] = other_config
        self.training.session["document"]["project_id"] = "project2"
        snapshot = self.flow.infer_options()["model_selection"]
        self.assertFalse(snapshot["explicit"])
        self.assertEqual(snapshot["gpt"], [])
        self.assertFalse(AudioDraftStore(other, "project2", "speaker1").path.exists())

    def test_deleted_explicit_choice_is_not_replaced_with_final(self):
        early = self.export("sovits", 6)
        final = self.export("sovits", 20, final=True)
        self.export("gpt", 20, final=True)
        self.select("sovits", early)
        early.unlink()
        options = self.flow.infer_options()
        self.assertFalse(options["ready"])
        self.assertEqual(options["model_selection"]["error_code"], "infer_model_selection_invalid")
        self.assertEqual([row["path"] for row in options["model_selection"]["sovits"]], [str(final)])
        with self.assertRaisesRegex(ProjectOpsError, "infer_model_selection_invalid"):
            self.flow._infer_request({"ref_audio_path": str(self.reference), "prompt_text": "Reference"})
        self.assertEqual(self.requests, [])

    def test_compatibility_checked_without_forcing_equal_epochs(self):
        original = self.export("sovits", 20, final=True)
        self.export("gpt", 20, final=True)
        other_sovits = self.export("sovits", 7, dataset="dataset2")
        other_gpt = self.export("gpt", 11, dataset="dataset2")
        default = self.flow.infer_options()["model_selection"]
        self.assertFalse(default["explicit"])
        self.assertEqual(next(row["path"] for row in default["sovits"]
                              if row["id"] == default["selected_sovits"]), str(original))
        mismatch = self.select("sovits", other_sovits)
        self.assertFalse(mismatch["ready"])
        ready = self.select("gpt", other_gpt)
        self.assertTrue(ready["ready"])
        request = self.flow._infer_request({"ref_audio_path": str(self.reference), "prompt_text": "Reference"})
        self.assertEqual(request.dataset_id, "dataset2")
        self.assertEqual((request.parameters["model_selection"]["sovits"]["epoch"],
                          request.parameters["model_selection"]["gpt"]["epoch"]), (7, 11))

    def test_inventory_excludes_wrong_owner_checkpoint_and_loss_only(self):
        self.export("gpt", 20, final=True)
        self.export("sovits", 20, final=True)
        self.export("sovits", 7)
        self.models[-1]["project_id"] = "other_project"
        self.export("sovits", 8)
        self.models[-1]["kind"] = "checkpoint"
        self.export("sovits", 9)
        self.models[-1]["verified_loadable"] = False
        index = speaker_path(self.project, "speaker1", "models") / "index.json"
        write_json(index, {"schema_version": 1, "records": self.models})
        snapshot = self.flow.infer_options()["model_selection"]
        self.assertEqual([row["epoch"] for row in snapshot["sovits"]], [20])
        self.assertEqual([row["epoch"] for row in snapshot["gpt"]], [20])


if __name__ == "__main__":
    unittest.main()
