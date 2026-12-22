"""V5 routing/real-result contracts; fixtures never claim model verification."""

import copy
import json
import io
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests import test_inference_backend as legacy
from voicepack_backend.bundles import V5_BUNDLE, V5_MODEL_REVISION
from voicepack_backend.inference import InferenceInputError, disable_language_model_downloads, guard_japanese_dictionary, inference_checkpoint, inference_input_failure, inference_inputs, inference_items, preflight_inference, publish_pair, retry_failed_inference, validate_inference_items
from voicepack_backend.storage import file_hash, write_json


class V5Inference(unittest.TestCase):
    # Reuse the legacy fixture without duplicating its test methods.
    setUp = legacy.InferenceContracts.setUp
    file = legacy.InferenceContracts.file
    wav = legacy.InferenceContracts.wav

    def v5_request(self, version="v5turbo"):
        request = copy.deepcopy(self.request)
        request["gsv_version"] = version
        request["backend_bundle_id"] = V5_BUNDLE
        request["parameters"].update(model_source="pretrained")
        source = self.gsv / "bundles" / V5_BUNDLE
        self.file(source / "runtime/python.exe")
        self.file(source / "GPT_SoVITS/TTS_infer_pack/TTS.py")
        folder = self.gsv / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained"
        files = {}
        for name in ("s2Gv5turbo.pth", "s2Gv5dev.pth", "vocoder.pth"):
            path = self.file(folder / name)
            files[name] = {"size": path.stat().st_size, "sha256": file_hash(path)}
        publication = {name: (entry["size"], entry["sha256"]) for name, entry in files.items()}
        patcher = patch("voicepack_backend.inference.V5_PUBLICATION", publication)
        patcher.start()
        self.addCleanup(patcher.stop)
        write_json(self.gsv.parent / "v5_models_manifest.json", {
            "revision": V5_MODEL_REVISION, "files": files,
            "directory": "gsv/GPT_SoVITS/pretrained_models/gsv-v5-pretrained"})
        gpt = self.file(self.gsv / "GPT_SoVITS/pretrained_models/s1v3.ckpt")
        write_json(self.gsv.parent / "component_manifest.json", {"files": {
            "GPT_SoVITS/pretrained_models/s1v3.ckpt": {"size": gpt.stat().st_size, "sha256": file_hash(gpt)}}})
        for folder_name in ("chinese-roberta-wwm-ext-large", "chinese-hubert-base"):
            for name in ("config.json", "pytorch_model.bin", "tokenizer.json"):
                self.file(self.gsv / "GPT_SoVITS/pretrained_models" / folder_name / name)
        request["inputs"].update(sovits_export=str(folder / ("s2G%s.pth" % version)), gpt_export=str(gpt))
        request["inputs"].pop("sovits_run")
        request["inputs"].pop("gpt_run")
        return request

    def test_v5_defaults_and_acceleration_ordinary(self):
        for version, steps, cfg in (("v5turbo", 4, 0.0), ("v5dev", 32, 1.3)):
            item = inference_inputs({"text": "测试", "prompt_text": "参考音频"}, "ref.wav", version)
            self.assertEqual(item["sample_steps"], steps)
            self.assertEqual(item["cfg_rate"], cfg)
            self.assertFalse(item["use_cuda_graph"])
            self.assertFalse(item["use_flash_attention"])

    def test_language_download_guard_matches_legacy_and_v5_sdk(self):
        class LegacyDownloader:
            @staticmethod
            def download(*args):
                raise AssertionError("must not call original downloader")
        old = SimpleNamespace(ModelDownloader=LegacyDownloader)
        self.assertEqual(disable_language_model_downloads(old), ["ModelDownloader.download"])
        with self.assertRaises(RuntimeError):
            old.ModelDownloader.download("network")
        new = SimpleNamespace(_download_model=lambda *args: None)
        self.assertEqual(disable_language_model_downloads(new), ["_download_model"])
        with self.assertRaises(RuntimeError):
            new._download_model("network")
        unknown = SimpleNamespace()
        with self.assertRaises(RuntimeError):
            disable_language_model_downloads(unknown)
        self.assertFalse(hasattr(unknown, "_download_model"))

    def test_japanese_dictionary_guard_forbids_download_and_allows_private_copy(self):
        original = self.root / "共享词典"
        copied = self.project / "scratch/TEMP/ja"
        for folder in (original, copied):
            for name in ("sys.dic", "unk.dic", "char.bin", "matrix.bin"):
                self.file(folder / name)
        sdk = SimpleNamespace(_lazy_init=lambda: "local_ready", _extract_dic=lambda: None, urlopen=lambda *args: None)
        guard_japanese_dictionary(sdk, original)
        self.assertEqual(sdk._lazy_init(), "local_ready")
        with self.assertRaises(RuntimeError):
            sdk._extract_dic()
        with self.assertRaises(RuntimeError):
            sdk.urlopen("network")
        sdk.OPEN_JTALK_DICT_DIR = str(copied).encode("utf-8")
        self.assertEqual(sdk._lazy_init(), "local_ready")
        (copied / "sys.dic").unlink()
        with self.assertRaises(ValueError):
            sdk._lazy_init()

    def test_v5_pretrained_selects_isolated_runtime_shared_models(self):
        for version in ("v5turbo", "v5dev"):
            request = self.v5_request(version)
            check = preflight_inference(request)
            self.assertTrue(check["ok"], check["errors"])
            self.assertIn(V5_BUNDLE, check["runtime_python"])
            self.assertEqual(Path(check["resolved"]["shared_root"]), self.gsv)
            self.assertEqual(check["resolved"]["model_source"], "pretrained")
            self.assertEqual(check["resolved"]["jobs"][0]["input"]["sample_steps"], 4 if version == "v5turbo" else 32)

    def test_fresh_project_descriptor_needs_no_training_draft(self):
        request = self.v5_request()
        descriptor = self.project / "project.json"
        config = json.loads(descriptor.read_text(encoding="utf8"))
        config["project_id"] = request["project_id"]
        write_json(descriptor, config)
        (self.project / "training_workspace.json").unlink()
        check = preflight_inference(request)
        self.assertTrue(check["ok"], check["errors"])

    def test_descriptor_and_existing_draft_conflict_remains_blocked(self):
        request = self.v5_request()
        descriptor = self.project / "project.json"
        config = json.loads(descriptor.read_text(encoding="utf8"))
        config["project_id"] = "another_project"
        write_json(descriptor, config)
        check = preflight_inference(request)
        self.assertFalse(check["ok"])
        self.assertIn("ID", check["errors"][0])

    def test_v5_does_not_guess_version_or_accept_unverified_weights(self):
        request = self.v5_request()
        request["inputs"]["sovits_export"] = str(self.gsv / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained/s2Gv5dev.pth")
        self.assertFalse(preflight_inference(request)["ok"])
        request = self.v5_request()
        manifest = self.gsv.parent / "v5_models_manifest.json"
        data = json.loads(manifest.read_text(encoding="utf8"))
        data["revision"] = "different"
        write_json(manifest, data)
        self.assertFalse(preflight_inference(request)["ok"])
        data["revision"] = V5_MODEL_REVISION
        data["files"]["s2Gv5turbo.pth"]["sha256"] = "1" * 64
        write_json(manifest, data)
        self.assertIn("固定官方发布", preflight_inference(request)["errors"][0])
        request["gsv_version"] = "v5"
        self.assertFalse(preflight_inference(request)["ok"])

    def test_failed_only_retry_preserves_model_and_reference_snapshot(self):
        request = self.v5_request()
        request["parameters"]["texts"] = ["第一句", "第二句", "第三句"]
        request["parameters"].pop("text")
        items = inference_items(request["parameters"])
        rows = [dict(item, status="failed" if item["index"] == 2 else "succeeded") for item in items]
        result = {key: request[key] for key in ("project_id", "speaker_id", "task_id", "gsv_version")}
        result["items"] = rows
        retried = retry_failed_inference(request, result)
        self.assertEqual(retried["inputs"], request["inputs"])
        self.assertEqual(retried["backend_bundle_id"], V5_BUNDLE)
        self.assertEqual(retried["parameters"]["items"], [items[1]])
        self.assertEqual(inference_items(retried["parameters"])[0]["item_id"], items[1]["item_id"])
        self.assertNotIn("task_id", retried)
        incomplete = dict(result, items=rows[:2])
        with self.assertRaises(ValueError):
            retry_failed_inference(request, incomplete)
        result["items"][1]["text"] = "偷偷替换"
        with self.assertRaises(ValueError):
            retry_failed_inference(request, result)

    def test_invalid_batch_text_is_preserved_as_failed_item_not_omitted(self):
        request = self.v5_request()
        request["parameters"].pop("text")
        request["parameters"]["texts"] = ["正常文本", "", "另一条文本"]
        check = preflight_inference(request)
        self.assertTrue(check["ok"], check["errors"])
        jobs = check["resolved"]["jobs"]
        self.assertEqual(len(jobs), 3)
        self.assertIn("不能为空", jobs[1]["error"])
        self.assertEqual(len(check["resolved"]["items"]), 2)

    def test_invalid_only_retry_is_input_failure_and_missing_model_is_environment(self):
        request = self.v5_request()
        request["parameters"]["items"] = [{"item_id": "blank", "index": 2, "text": ""}]
        check = preflight_inference(request)
        self.assertFalse(check["ok"])
        self.assertEqual(check["error_category"], "input")
        self.assertEqual(check["errors"], ["合成文本不能为空"])
        request["parameters"]["items"][0]["text"] = "低"
        Path(request["inputs"]["sovits_export"]).unlink()
        check = preflight_inference(request)
        self.assertFalse(check["ok"])
        self.assertEqual(check["error_category"], "environment")

    def test_worker_preflight_blank_retry_fails_without_starting_model(self):
        from voicepack_backend.worker import Worker
        request = self.v5_request()
        request["parameters"]["items"] = [{"item_id": "blank", "index": 2, "text": ""}]
        request_path = self.speaker / "tasks" / request["task_id"] / "request.json"
        write_json(request_path, request)
        write_json(request_path.parent / "inference_checkpoint.json", inference_checkpoint(request))
        worker = Worker(request_path)
        worker.protocol_stream = io.StringIO()
        with patch.object(worker, "wait_start"), patch("voicepack_backend.worker.validate_request_relocation"), patch("voicepack_backend.worker.make_overlay", side_effect=AssertionError("must not initialize models")):
            with self.assertRaises(InferenceInputError) as raised:
                worker.execute()
        worker.failure(raised.exception)
        worker.log_handle.close()
        events = [json.loads(line) for line in worker.protocol_stream.getvalue().splitlines()]
        result = events[-1]["data"]
        self.assertEqual(result["outcome"], "failed")
        self.assertEqual(result["error_category"], "input")
        self.assertEqual(result["stats"], {"total": 1, "processed": 1, "succeeded": 0, "failed": 1, "pending": 0})
        self.assertNotIn("pause_reason", result)
        self.assertEqual(result["items"][0]["error"], "合成文本不能为空")
        self.assertEqual(json.loads((request_path.parent / "inference_checkpoint.json").read_text(encoding="utf-8"))["outcome"], "failed")

    def test_input_failure_retains_verified_audio_and_does_not_keep_pause_reason(self):
        request = self.v5_request()
        request["parameters"]["items"] = [{"item_id": "done", "index": 1, "text": "低"}, {"item_id": "blank", "index": 2, "text": ""}]
        rows = inference_items(request["parameters"])
        audio = self.speaker / "audio/generated" / request["task_id"] / "done.wav"
        self.wav(audio)
        rows[0].update(status="succeeded", audio_path=str(audio), sha256=file_hash(audio))
        rows[1]["status"] = "pending"
        saved = inference_checkpoint(request, rows, outcome="paused", reason="stale CUDA diagnostic")
        failed = inference_input_failure(request, saved, "合成文本不能为空")
        self.assertEqual(failed["outcome"], "failed")
        self.assertEqual(failed["stats"]["succeeded"], 1)
        self.assertTrue(failed["items"][0]["validated"])
        self.assertEqual(failed["outputs"], [str(audio.resolve())])
        self.assertEqual(failed["items"][1]["status"], "failed")
        self.assertNotIn("pause_reason", failed)

    def test_partial_does_not_publish_usable_pair_even_if_flags_tampered(self):
        request = self.v5_request()
        result = {"project_id": request["project_id"], "speaker_id": request["speaker_id"],
                  "task_id": request["task_id"], "validated": True,
                  "verified_synthesis": True, "inference_verified": True, "outcome": "partial"}
        with self.assertRaises(ValueError):
            publish_pair(request, result)
        self.assertFalse((self.speaker / "models/pairs.json").exists())

    def test_batch_per_item_failure_can_continue_without_gpu(self):
        root = Path(__file__).resolve().parents[1]
        code = """
import sys
sys.path.insert(0,sys.argv[1])
import numpy as np
from pathlib import Path
from voicepack_backend.inference import synthesize_jobs
class Engine:
    def run(self,item):
        if item['text']=='bad':
            yield 16000,np.zeros(16000,dtype=np.int16)
            raise RuntimeError('failure after GSV fallback yield')
        yield 16000,np.tile(np.array([-2000,2000],dtype=np.int16),8000)
jobs=[{'item_id':str(i),'index':i,'text':text,'input':{'text':text}} for i,text in enumerate(['good','bad','good'],1)]
audios,items,stats=synthesize_jobs(Engine(),jobs,Path(sys.argv[2]),lambda *args,**kwargs:None)
assert [row['status'] for row in items]==['succeeded','failed','succeeded']
assert stats=={'total':3,'processed':3,'succeeded':2,'failed':1}
assert len(audios)==2 and 'failure after' in items[1]['error']
assert all(Path(row['audio_path']).is_file() for row in items if row['status']=='succeeded')
failed_audio,failed_items,failed_stats=synthesize_jobs(Engine(),[jobs[1]],Path(sys.argv[2]),lambda *args,**kwargs:None)
assert not failed_audio and failed_items[0]['status']=='failed'
assert failed_stats=={'total':1,'processed':1,'succeeded':0,'failed':1}
class OptionalAcceleration:
    def run(self,item):
        if item.get('use_cuda_graph'):
            raise RuntimeError('optional accelerator unavailable')
        yield 16000,np.tile(np.array([-2000,2000],dtype=np.int16),8000)
optional=[{'item_id':'optional','index':4,'text':'good','input':{'text':'good','use_cuda_graph':True}}]
messages=[]
ordinary_audio,ordinary_items,ordinary_stats=synthesize_jobs(OptionalAcceleration(),optional,Path(sys.argv[2]),lambda *args,**kwargs:messages.append((args,kwargs)))
assert ordinary_stats['succeeded']==1 and ordinary_items[0]['status']=='succeeded'
assert ordinary_audio[0]['parameters']['use_cuda_graph'] is False
assert any(message[1].get('fallback')=='ordinary' for message in messages)
print('batch_partial_validated')
"""
        output = self.project / "generated"
        output.mkdir()
        run = subprocess.run([sys.executable, "-c", code, str(root), str(output)], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("batch_partial_validated", run.stdout)

    def test_full_wav_parameters_are_passed_and_model_modes_are_enforced(self):
        parameters = dict(text="测试", prompt_text="参考", top_k=20, top_p=.8, temperature=.7,
                          repetition_penalty=1.2, speed_factor=.9, seed=123, text_split_method="cut5",
                          batch_size=3, batch_threshold=.6, split_bucket=False, fragment_interval=.2,
                          parallel_infer=False, aux_ref_audio_paths=["辅助.wav"], sample_steps=8, cfg_rate=.5)
        result = inference_inputs(parameters, "参考.wav", "v5dev")
        for key, value in parameters.items():
            self.assertEqual(result[key], value, key)
        self.assertFalse(result["return_fragment"])
        for key, value in (("batch_size", 0), ("batch_threshold", float("nan")), ("seed", -2),
                           ("split_bucket", "false"), ("text_split_method", "unknown"), ("fragment_interval", -1),
                           ("repetition_penalty", 3), ("top_k", 1.5), ("aux_ref_audio_paths", ["x", "x"])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                inference_inputs(dict(parameters, **{key: value}), "ref.wav", "v5dev")
        for version in ("v4", "v5turbo", "v5dev"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                inference_inputs(dict(text="test", prompt_text="", ref_text_free=True), "ref.wav", version)
        free = inference_inputs(dict(text="test", prompt_text="ignored", ref_text_free=True), "ref.wav", "v2")
        self.assertEqual(free["prompt_text"], "")
        for key, value in (("cfg_rate", 1), ("use_cuda_graph", True), ("sample_steps", 8), ("super_sampling", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                inference_inputs(dict(text="test", prompt_text="ref", **{key: value}), "ref.wav", "v2")

    def test_pending_is_valid_for_recovery_but_never_for_completed_inventories(self):
        for outcome in ("paused", "cancelled", "interrupted"):
            with self.subTest(outcome=outcome):
                saved = inference_checkpoint(self.request, outcome=outcome)
                checked = validate_inference_items(self.request, saved)
                self.assertEqual(checked["stats"]["pending"], 1)
                self.assertFalse(checked["validated"])
                self.assertFalse(checked["verified_synthesis"])
        for outcome in ("succeeded", "partial"):
            with self.subTest(outcome=outcome):
                saved = inference_checkpoint(self.request, outcome=outcome)
                with self.assertRaisesRegex(ValueError, "推理逐项状态无效"):
                    validate_inference_items(self.request, saved)

    def test_frozen_reference_cannot_be_adopted_as_task_output(self):
        request = self.request
        reference = self.speaker / "tasks" / request["task_id"] / "reference.wav"
        self.wav(reference)
        request["inputs"]["ref_audio_path"] = str(reference)
        rows = inference_items(request["parameters"])
        rows[0].update(status="succeeded", audio_path=str(reference), sha256=file_hash(reference))
        checked = validate_inference_items(request, inference_checkpoint(request, rows, "succeeded"))
        self.assertEqual(checked["items"][0]["status"], "failed")
        self.assertIn("参考音频", checked["items"][0]["error"])
        self.assertEqual(checked["outputs"], [])
        actual = self.speaker / "audio/generated" / request["task_id"] / "speech.wav"
        actual.parent.mkdir(parents=True)
        actual.write_bytes(reference.read_bytes())  # Distinct output files are not screened by content.
        rows[0]["audio_path"] = str(actual)
        checked = validate_inference_items(request, inference_checkpoint(request, rows, "succeeded"))
        self.assertEqual(checked["outputs"], [str(actual.resolve())])

    def test_checkpoint_validates_each_success_and_retries_pending_with_context(self):
        request = self.v5_request()
        request["parameters"]["items"] = [{"item_id": str(i), "index": i, "text": "文本" + str(i)} for i in range(1, 4)]
        request["parameters"]["air_context"] = {"language": "zh", "rows": {"1": {"trigger": "warning", "revision": 7}}}
        rows = inference_items(request["parameters"])
        for row in rows[:2]:
            path = self.speaker / "audio/generated" / request["task_id"] / (row["item_id"] + ".wav")
            self.wav(path)
            row.update(status="succeeded", audio_path=str(path), sha256=file_hash(path))
        rows[2]["status"] = "pending"
        saved = inference_checkpoint(request, rows, "cancelled")
        checked = validate_inference_items(request, saved)
        self.assertEqual(checked["stats"]["succeeded"], 2)
        self.assertTrue(checked["items"][0]["verified_synthesis"])
        Path(rows[1]["audio_path"]).write_bytes(b"modified after cancellation")
        checked = validate_inference_items(request, saved)
        self.assertEqual([row["status"] for row in checked["items"]], ["succeeded", "failed", "pending"])
        retry = retry_failed_inference(request, checked)
        self.assertEqual([row["item_id"] for row in retry["parameters"]["items"]], ["2", "3"])
        self.assertEqual(retry["parameters"]["air_context"], request["parameters"]["air_context"])
        failed_only = retry_failed_inference(request, checked, include_pending=False)
        self.assertEqual([row["item_id"] for row in failed_only["parameters"]["items"]], ["2"])
        saved["air_context"]["language"] = "ja"
        with self.assertRaises(ValueError):
            validate_inference_items(request, saved)

    def test_system_oom_pauses_before_acceleration_retry_and_checkpoints_survive_cancel(self):
        root = Path(__file__).resolve().parents[1]
        code = """
import sys
sys.path.insert(0,sys.argv[1])
import numpy as np
from pathlib import Path
from voicepack_backend.inference import synthesize_jobs
class Engine:
    def __init__(self): self.calls=[]
    def run(self,item):
        self.calls.append(item['text'])
        if item['text']=='oom': raise RuntimeError('CUDA out of memory')
        yield 16000,np.tile(np.array([-2000,2000],dtype=np.int16),8000)
jobs=[{'item_id':str(i),'index':i,'text':text,'input':{'text':text,'use_cuda_graph':True}} for i,text in enumerate(['good','oom','unstarted'],1)]
engine=Engine(); snapshots=[]
audios,items,stats=synthesize_jobs(engine,jobs,Path(sys.argv[2]),lambda *a,**k:None,checkpoint=lambda rows,counts:snapshots.append(([r['status'] for r in rows],dict(counts))))
assert engine.calls==['good','oom'],engine.calls
assert [r['status'] for r in items]==['succeeded','failed','pending']
assert stats['pending']==1 and 'out of memory' in stats['pause_reason']
assert snapshots[-1][0]==['succeeded','failed','pending']
other=Path(sys.argv[2])/'cancelled';other.mkdir()
snapshots=[]
audios,items,stats=synthesize_jobs(Engine(),jobs,other,lambda *a,**k:None,checkpoint=lambda rows,counts:snapshots.append(dict(counts)),cancelled=lambda: bool(snapshots and snapshots[-1]['processed']==1))
assert [r['status'] for r in items]==['succeeded','pending','pending']
assert len(audios)==1 and stats['cancelled'] is True and stats['pending']==2
print('oom_cancel_checkpoint_validated')
"""
        output = self.project / "system-failure"
        output.mkdir()
        run = subprocess.run([sys.executable, "-c", code, str(root), str(output)], capture_output=True, text=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("oom_cancel_checkpoint_validated", run.stdout)

    def test_worker_model_failure_has_paused_inventory_without_loading_models(self):
        from voicepack_backend.worker import Worker
        request = self.v5_request()
        request["parameters"]["items"] = [{"item_id": "a", "index": 1, "text": "低"}, {"item_id": "b", "index": 65, "text": "敌方雷达锁定"}]
        request_path = self.speaker / "tasks" / request["task_id"] / "request.json"
        write_json(request_path, request)
        write_json(request_path.parent / "inference_checkpoint.json", inference_checkpoint(request))
        worker = Worker(request_path)
        worker.protocol_stream = io.StringIO()
        worker.failure(RuntimeError("CUDA model initialization failed fixture"))
        event = json.loads(worker.protocol_stream.getvalue())
        self.assertEqual(event["data"]["outcome"], "paused")
        self.assertEqual(event["data"]["stats"]["pending"], 2)
        self.assertFalse(event["data"]["verified_synthesis"])
        self.assertIn("initialization", event["data"]["pause_reason"])
