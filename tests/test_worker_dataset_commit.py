"""worker.dataset_stage 提交/回滚协议：提交与回滚换入都要扛过瞬时句柄占用。

三条用例全部走 dataset_stage 真入口，用注入的 os.replace 替身制造 WinError 5（拒绝访问），
退避等待保持真实（一次拒绝只多等 0.05s），不依赖真实杀软时机。

协议的关键不是「没抛异常」，而是盘上状态：
- 提交某条首次被拒：重试后该条必须真的落在 destination，且不得触发任何回滚；
- 回滚某条首次被拒：重试后所有已提交文件必须真的回到 directory，destination 不得残留；
- 回滚自己被持续拒绝：抛出的必须是原始异常（例如 manifest 写入失败），残留 relative
  列表必须同时出现在事件与异常附加信息里，其余文件仍要继续回滚。
"""

import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from voicepack_backend import worker as worker_module
from voicepack_backend.storage import file_hash
from voicepack_backend.worker import Worker


class _DeniedSwap:
    """os.replace 替身：按谓词拒绝指定次数，形状是真实 WinError（errno 13 + winerror 5）。"""

    def __init__(self, predicate, denials=1, winerror=5):
        self.real = os.replace
        self.predicate = predicate
        self.denials = denials
        self.winerror = winerror
        self.hits = 0
        self.calls = []

    def __call__(self, source, destination, *args, **kwargs):
        source, destination = Path(source), Path(destination)
        self.calls.append((source, destination))
        if self.denials > 0 and self.predicate(source, destination):
            self.denials -= 1
            self.hits += 1
            raise PermissionError(13, "模拟的句柄占用", None, self.winerror)
        return self.real(str(source), str(destination), *args, **kwargs)


class DatasetStageCommitFixture(unittest.TestCase):
    """最小真项目：真实来源文件、真 validate_dataset、假子进程、可注入的 os.replace。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="worker_commit_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 工作区"
        self.destination = self.project / "dataset"
        self.worker_dir = self.project / "worker_task"
        self.worker_dir.mkdir(parents=True)
        self.directory = self.worker_dir / "stages" / "1a"
        self.samples = []
        for name in ("a.wav", "b.wav"):
            source = self.root / "inputs" / name
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_bytes(("音频占位-" + name).encode("utf-8"))
            # language=JP：1a 的 BERT 期望集合为空，避免用例依赖 torch 真加载。
            self.samples.append({"name": name, "path": str(source), "language": "JP",
                                 "sha256": file_hash(source), "speaker_label": "测试", "text": "测试文本"})
        request = {"task_id": "commit_fixture", "inputs": {}, "project_path": str(self.project),
                   "gsv_version": "v2ProPlus", "parameters": {}, "kind": "dataset_1a"}
        self.request_path = self.worker_dir / "request.json"
        self.request_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        self.worker = Worker(self.request_path)
        self.resolved = {"dataset_dir": str(self.destination), "gpu_1a": "0",
                         "runtime_python": "not_executed", "bert_path": "fixture", "ssl_path": "fixture",
                         "pretrained_g": "fixture", "template": "fixture", "model_dir": "fixture",
                         "sv_path": "fixture"}
        self.manifest = {"dataset_id": "commit_fixture", "stages": {}}
        self.events = []

    def _fixture_shards(self, specifications, runtime_python, env):
        directory = Path(env["opt_dir"])
        (directory / "2-name2text-0.txt").write_text(
            "a.wav\tk a\t[1]\t一\nb.wav\tk b\t[1]\t二\n", encoding="utf-8")
        # 3-bert 目录存在即进入 commit_paths；JP 样本要求其 *.pt 集合为空。
        (directory / "3-bert").mkdir()
        (directory / "3-bert" / "blob.bin").write_bytes(b"test-only")

    def _record_event(self, kind, message="", progress=None, data=None):
        self.events.append({"kind": kind, "message": message, "progress": progress, "data": dict(data or {})})

    def stage(self, denier=None, register_error=None):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(self.worker, "run_children", side_effect=self._fixture_shards))
        stack.enter_context(mock.patch.object(self.worker, "emit", side_effect=self._record_event))
        if denier is not None:
            stack.enter_context(mock.patch.object(os, "replace", denier))
        if register_error is not None:
            def fail_register(*_args, **_kwargs):
                raise register_error
            stack.enter_context(mock.patch.object(worker_module, "write_json", side_effect=fail_register))
        return self.worker.dataset_stage("1a", self.resolved, self.samples, self.root / "overlay",
                                         {}, {"is_half": False}, self.manifest)

    def commit_direction(self, relative):
        return (lambda source, destination:
                source == self.directory / relative and destination == self.destination / relative)

    def rollback_direction(self, relative):
        return (lambda source, destination:
                source == self.destination / relative and destination == self.directory / relative)


class CommitRetryTests(DatasetStageCommitFixture):
    def test_one_transient_denial_of_a_commit_is_retried_and_no_rollback_runs(self):
        denier = _DeniedSwap(self.commit_direction("2-name2text.txt"))
        self.stage(denier=denier)
        self.assertEqual(denier.hits, 1, "提交必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertTrue((self.destination / "2-name2text.txt").is_file())
        self.assertTrue((self.destination / "3-bert" / "blob.bin").is_file())
        self.assertFalse((self.directory / "2-name2text.txt").exists())
        self.assertFalse((self.directory / "3-bert").exists())
        rollbacks = [call for call in denier.calls
                     if call[0].parent == self.destination and call[1].parent == self.directory]
        self.assertEqual(rollbacks, [], "提交重试成功后阶段未失败，不得触发回滚")
        self.assertTrue(self.manifest["stages"]["1a"]["validated"])
        self.assertTrue((self.destination / "manifest.json").is_file())
        self.assertEqual((self.destination / "2-name2text.txt").read_text(encoding="utf-8"),
                         "a.wav\tk a\t[1]\t一\nb.wav\tk b\t[1]\t二\n")


class RollbackRetryTests(DatasetStageCommitFixture):
    def test_one_transient_denial_of_a_rollback_still_restores_every_committed_file(self):
        original = OSError("模拟 manifest 登记失败")
        denier = _DeniedSwap(self.rollback_direction("2-name2text.txt"))
        with self.assertRaises(OSError) as caught:
            self.stage(denier=denier, register_error=original)
        self.assertIs(caught.exception, original, "登记失败必须原样抛出")
        self.assertEqual(denier.hits, 1, "回滚必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertEqual(list(self.destination.iterdir()), [], "所有已提交文件都必须回到 directory")
        self.assertTrue((self.directory / "2-name2text.txt").is_file())
        self.assertTrue((self.directory / "3-bert" / "blob.bin").is_file())
        self.assertNotIn("1a", self.manifest.get("stages", {}))


class RollbackFailureTests(DatasetStageCommitFixture):
    def test_persistently_denied_rollback_keeps_the_original_error_and_reports_the_residue(self):
        original = OSError("模拟 manifest 登记失败")
        # 六次全部拒绝：正好耗尽 retry_on_transient_handle 的默认阶梯。
        denier = _DeniedSwap(self.rollback_direction("2-name2text.txt"), denials=6)
        with self.assertRaises(OSError) as caught:
            self.stage(denier=denier, register_error=original)
        self.assertIs(caught.exception, original, "回滚失败不得盖掉原始异常")
        self.assertNotIn("句柄占用", str(caught.exception))
        self.assertEqual(denier.hits, 6, "重试阶梯必须真的耗尽六次")
        residue = getattr(caught.exception, "rollback_incomplete", None)
        self.assertIsNotNone(residue, "未完成回滚清单必须挂到原始异常上")
        self.assertEqual([row["relative"] for row in residue["incomplete_rollback"]], ["2-name2text.txt"])
        events = [event for event in self.events
                  if event["kind"] == "log" and "回滚未完成" in str(event["message"])]
        self.assertEqual(len(events), 1, "未完成回滚必须产生一条事件")
        self.assertEqual([row["relative"] for row in events[0]["data"]["incomplete_rollback"]],
                         ["2-name2text.txt"])
        # 其余文件继续回滚：3-bert 已回到 directory；被持续拒绝的那条留下是诚实残留。
        self.assertTrue((self.directory / "3-bert" / "blob.bin").is_file())
        self.assertFalse((self.destination / "3-bert").exists())
        self.assertTrue((self.destination / "2-name2text.txt").is_file())
        self.assertFalse((self.directory / "2-name2text.txt").exists())


if __name__ == "__main__":
    unittest.main()