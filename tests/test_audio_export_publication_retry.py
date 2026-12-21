"""audio_export 四处落盘换入必须扛过杀软/索引器的瞬时句柄占用。

覆盖四处（现场形态各不相同，所以逐处取证）：
- _legacy_export_audio_items 的 FFmpeg 产物换入（converted → raw）；
- 效果预览缓存换入（tmp → preview.wav）；
- 正式发布的提交换入（temporary → target）；
- 登记失败后的回滚换入（backup → temporary → target）——这一处失败的后果不是「这条没导出」，
  而是新文件已发布、登记失败、旧文件没回来的损坏状态，因此它是本批价值最高的用例。

发布路径是「校验→备份→换入→登记→回滚」的多步事务，不能压进 write_text_atomic，只能在调用点
就地套 retry_on_transient_handle，所以这里的用例全部走 export_audio_items 真入口。

环境事实：configured 导出要求隔离 FFmpeg 文件存在（component_identity 只做 stat + sha256，从不
执行它），真正跑音频处理的是 process_audio——本模块注入桩替掉它，组件用假文件；Legacy 转换用假
subprocess.Popen 替掉 FFmpeg 子进程。因此四条用例在没有 tool/ffmpeg 的机器上照样执行，不会 skip。
退避等待保持真实（一次拒绝只多等 0.05s）。
"""

import array
import hashlib
import math
import os
import tempfile
import unittest
import wave
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from voicepack_backend import audio_export, audio_processing
from voicepack_backend.audio_export import export_audio_items, get_export_record
from voicepack_backend.audio_processing import DEFAULT_PROCESSING
from voicepack_backend.storage import file_hash, read_json, write_json


def pcm_wave(path, *, rate=48000, channels=1, seconds=.3, phase=0.):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = array.array("h")
    for frame in range(int(rate * seconds)):
        value = round(6000 * math.sin(2 * math.pi * 440 * frame / rate + phase))
        data.extend([value] * channels)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(data.tobytes())
    return path


class _SwapDenier:
    """os.replace 替身：按谓词拒绝指定次数，形状是真实 WinError（errno 13 + winerror 5）。"""

    def __init__(self, predicate, denials=1, winerror=5):
        self.real = os.replace
        self.predicate = predicate
        self.denials = denials
        self.winerror = winerror
        self.hits = 0

    def __call__(self, src, dst, *args, **kwargs):
        if self.denials > 0 and self.predicate(Path(src), Path(dst)):
            self.denials -= 1
            self.hits += 1
            raise PermissionError(13, "模拟的句柄占用", None, self.winerror)
        return self.real(src, dst, *args, **kwargs)


class PublicationRetryFixture(unittest.TestCase):
    """configured 发布路径的最小真项目：真源 WAV、真校验链、只有处理组件是假的。"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="export_swap_retry_")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "项目 工作区"
        self.speaker = self.project / "speakers" / "s1"
        self.destination = self.project / "exports" / "air" / "zh"
        self.ffmpeg = self.root / "ffmpeg-stub.exe"
        self.ffmpeg.write_bytes(b"component_identity hashes this file but never runs it")
        self.settings = dict(DEFAULT_PROCESSING, loudness_enabled=False)
        source = pcm_wave(self.speaker / "audio/generated/t1/source.wav")
        self.item = {"item_id": "item1", "speaker_id": "s1", "task_id": "t1", "status": "succeeded",
            "audio_path": str(source), "sha256": file_hash(source), "filename": "0001.wav",
            "text": "明确标注的合成测试夹具", "language": "zh"}
        write_json(self.speaker / "tasks/t1/state.json", {"task_id": "t1", "status": "succeeded",
            "request": {"project_id": "p1", "speaker_id": "s1", "project_path": str(self.project)},
            "result_data": {"items": [self.item]}})
        self.delivered = pcm_wave(self.root / "processed" / "0001.wav", phase=.9)
        self.processed_sha = file_hash(self.delivered)

    def _fake_process(self, *_args, **_kwargs):
        return {"path": str(self.delivered), "sha256": self.processed_sha,
            "sample_rate": 48000, "channels": 1,
            "measurement": {"accepted": True, "integrated_loudness_lufs": -10.0, "true_peak_dbtp": -1.0}}

    def export(self, denier=None, **kwargs):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(mock.patch.object(audio_processing, "process_audio", side_effect=self._fake_process))
        if denier is not None:
            stack.enter_context(mock.patch.object(os, "replace", denier))
        return export_audio_items([self.item], self.destination, project_path=self.project,
            project_id="p1", speaker_id="s1", task_id="t1", settings=self.settings,
            ffmpeg_path=self.ffmpeg, **kwargs)


class CommitSwapRetryTests(PublicationRetryFixture):
    def test_one_transient_denial_of_the_commit_still_publishes_and_registers(self):
        denier = _SwapDenier(lambda src, dst: src.name.startswith(".export-") and src.is_file())
        result = self.export(denier=denier, export_id="commit_retry")
        self.assertEqual(denier.hits, 1, "提交换入必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertEqual(result["stats"], {"selected": 1, "exported": 1, "failed": 0, "unprocessed": 0}, result["failures"])
        target = self.destination / "0001.wav"
        self.assertEqual(file_hash(target), self.processed_sha)
        self.assertEqual(Path(result["items"][0]["audio_path"]).resolve(), target.resolve())
        # manifest 登记就位：发布不只是文件换入，还包括 _register_export 写进的导出记录。
        record = get_export_record(self.project, self.item)
        self.assertEqual(record["export_sha256"], self.processed_sha)
        self.assertEqual(Path(record["audio_path"]).resolve(), target.resolve())
        self.assertEqual(read_json(self.project / "audio_exports.json")["revision"], 1)
        self.assertEqual(list(self.destination.glob(".export-*.wav")), [], "换入后不得留下发布临时文件")


class RollbackSwapRetryTests(PublicationRetryFixture):
    def test_one_transient_denial_of_the_rollback_restores_the_previous_file(self):
        """本批价值最高的用例：登记失败后回滚又被瞬时句柄挡住，旧文件仍必须逐字节回来。"""
        previous = pcm_wave(self.destination / "0001.wav", phase=.4)
        previous_bytes = previous.read_bytes()
        previous_sha = hashlib.sha256(previous_bytes).hexdigest()
        register_attempted = []
        # 只拒绝登记失败之后那一次换入：提交换入照常放行，才能把回滚单独钉住。
        denier = _SwapDenier(lambda src, dst: bool(register_attempted) and src.name.startswith(".export-"))

        def fail_register(*_args, **_kwargs):
            register_attempted.append(1)
            raise OSError("模拟登记失败")

        with mock.patch.object(audio_export, "_register_export", side_effect=fail_register):
            result = self.export(denier=denier, export_id="rollback_retry", replace_existing=True,
                expected_targets={str(previous): previous_sha})
        self.assertEqual(len(register_attempted), 1, "必须先真的走到登记失败")
        self.assertEqual(denier.hits, 1, "回滚换入必须真的被拒绝过一次")
        self.assertEqual(result["stats"], {"selected": 1, "exported": 0, "failed": 1, "unprocessed": 0})
        self.assertIn("模拟登记失败", result["failures"][0]["error"])
        self.assertFalse(get_export_record(self.project, self.item))
        # 断言恢复的是内容，而不是「没抛异常」：目标逐字节回到旧文件。
        self.assertEqual(previous.read_bytes(), previous_bytes)
        self.assertEqual(file_hash(previous), previous_sha)
        self.assertNotEqual(file_hash(previous), self.processed_sha, "目标不能停在已发布的新版内容")
        backup_file = self.destination / ".backups" / "rollback_retry" / "0001.wav"
        self.assertTrue(backup_file.is_file())
        self.assertEqual(backup_file.read_bytes(), previous_bytes)
        self.assertEqual(list(self.destination.glob(".export-*.wav")), [], "回滚后不得留下临时文件")


class PublicationRecoveryTests(PublicationRetryFixture):
    """恢复分支的另两种遮蔽形态：清理盖掉换入、撤回失败盖掉登记真因。"""

    def test_a_denied_publication_temp_cleanup_does_not_mask_the_swap_failure(self):
        """钉住 finally 的清理加固：换入恒失败时报出来的必须是换入的 5，不是清理的 32。"""
        real_replace, real_unlink = os.replace, os.unlink
        cleanup_denied = []

        def denied_swap(src, dst, *_args, **_kwargs):
            if Path(src).name.startswith(".export-"):
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_replace(src, dst, *_args, **_kwargs)

        def denied_cleanup(path, *_args, **_kwargs):
            if Path(path).name.startswith(".export-"):
                cleanup_denied.append(Path(path).name)
                raise PermissionError(33, "清理被模拟的句柄占用", None, 32)
            return real_unlink(path, *_args, **_kwargs)

        with mock.patch.object(os, "replace", denied_swap), \
                mock.patch.object(os, "unlink", denied_cleanup), \
                mock.patch("time.sleep", lambda seconds: None):
            result = self.export(export_id="cleanup_masking")
        self.assertEqual(len(cleanup_denied), 1, "清理必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertEqual(result["stats"], {"selected": 1, "exported": 0, "failed": 1, "unprocessed": 0})
        error = result["failures"][0]["error"]
        self.assertIn("换入被模拟的句柄占用", error)
        self.assertNotIn("清理被", error, "清理失败不得盖掉换入的真实失败")
        self.assertFalse((self.destination / "0001.wav").exists())

    def test_a_first_publication_withdrawal_recovers_after_one_transient_denial(self):
        """无备份的首次发布：登记失败后撤回被瞬时句柄挡住，重试仍要把文件撤掉且保留登记真因。"""
        real_unlink = os.unlink
        register_attempted, denials = [], []

        def fail_register(*_args, **_kwargs):
            register_attempted.append(1)
            raise OSError("模拟登记失败")

        def denied_once_unlink(path, *_args, **_kwargs):
            if register_attempted and Path(path).name == "0001.wav" and not denials:
                denials.append(1)
                raise PermissionError(33, "模拟的句柄占用", None, 32)
            return real_unlink(path, *_args, **_kwargs)

        with mock.patch.object(audio_export, "_register_export", side_effect=fail_register), \
                mock.patch.object(os, "unlink", denied_once_unlink):
            result = self.export(export_id="withdraw_retry")
        self.assertTrue(register_attempted, "必须先真的走到登记失败")
        self.assertEqual(len(denials), 1, "撤回 unlink 必须真的被拒绝过一次")
        self.assertFalse((self.destination / "0001.wav").exists(), "重试后撤回必须真的把已发布文件撤掉")
        self.assertEqual(result["stats"], {"selected": 1, "exported": 0, "failed": 1, "unprocessed": 0})
        self.assertIn("模拟登记失败", result["failures"][0]["error"], "登记真因不能被句柄占用盖掉")
        self.assertFalse(get_export_record(self.project, self.item))


class PreviewCacheSwapRetryTests(PublicationRetryFixture):
    def test_one_transient_denial_of_the_cache_swap_still_fills_the_preview_cache(self):
        export_id = "cache_retry"
        denier = _SwapDenier(lambda src, dst: src.name == "." + export_id + ".wav")
        result = self.export(denier=denier, export_id=export_id, preview=True)
        self.assertEqual(denier.hits, 1, "缓存换入必须真的被拒绝过一次")
        self.assertEqual(result["stats"], {"selected": 1, "exported": 1, "failed": 0, "unprocessed": 0}, result["failures"])
        cache_wave = Path(result["items"][0]["audio_path"])
        self.assertEqual(file_hash(cache_wave), self.processed_sha)
        self.assertEqual(read_json(cache_wave.with_name("metadata.json"))["sha256"], self.processed_sha)
        self.assertFalse(cache_wave.with_name("." + export_id + ".wav").exists())


class LegacyConversionSwapRetryTests(unittest.TestCase):
    """_legacy_export_audio_items 的 FFmpeg 产物换入：converted 刚写完就被句柄握住的那一档。"""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="legacy_swap_retry_")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "项目"
        self.destination = self.root / "导出"
        self.ffmpeg = self.root / "ffmpeg-stub.exe"
        self.ffmpeg.write_bytes(b"legacy path only checks this file exists")
        source = pcm_wave(self.project / "speakers/s1/audio/generated/t1/source.wav", rate=48000)
        self.converted = pcm_wave(self.root / "ffmpeg_output.wav", rate=16000, seconds=.2)
        self.item = {"item_id": "item1", "status": "succeeded", "audio_path": str(source),
            "sha256": file_hash(source), "filename": "0001.wav", "text": "测试", "language": "zh"}

    def _fake_popen(self, command, **_kwargs):
        converted_bytes = self.converted.read_bytes()

        class _Process:
            returncode = 0

            def __init__(self):
                Path(command[-1]).write_bytes(converted_bytes)

            def poll(self):
                return 0

            def wait(self):
                return 0

            def kill(self):
                pass

        return _Process()

    def test_one_transient_denial_of_the_converted_swap_still_exports(self):
        denier = _SwapDenier(lambda src, dst: src.name.startswith("converted_"))
        with mock.patch("subprocess.Popen", side_effect=self._fake_popen), \
                mock.patch.object(os, "replace", denier):
            manifest = export_audio_items([self.item], self.destination, project_path=self.project,
                speaker_id="s1", task_id="t1", sample_rate=16000, ffmpeg_path=self.ffmpeg)
        self.assertEqual(denier.hits, 1, "换入必须真的被拒绝过一次")
        self.assertEqual(manifest["stats"]["exported"], 1, manifest)
        exported = self.destination / "0001.wav"
        self.assertEqual(file_hash(exported), hashlib.sha256(self.converted.read_bytes()).hexdigest())
        self.assertNotEqual(file_hash(exported), self.item["sha256"], "导出必须是转码后的产物而非源文件")


    def test_a_denied_log_cleanup_does_not_fail_the_completed_conversion(self):
        """ffmpeg.log 清不掉不得判死整批：换入已经成功，legacy 循环里没有逐项 try 兜着。"""
        real_unlink = os.unlink
        denied = []

        def denied_log_unlink(path, *_args, **_kwargs):
            if Path(path).name == "ffmpeg.log":
                denied.append(1)
                raise PermissionError(33, "模拟的句柄占用", None, 32)
            return real_unlink(path, *_args, **_kwargs)

        with mock.patch("subprocess.Popen", side_effect=self._fake_popen), \
                mock.patch.object(os, "unlink", denied_log_unlink), \
                mock.patch("time.sleep", lambda seconds: None):
            manifest = export_audio_items([self.item], self.destination, project_path=self.project,
                speaker_id="s1", task_id="t1", sample_rate=16000, ffmpeg_path=self.ffmpeg)
        self.assertTrue(denied, "日志清理必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertEqual(manifest["stats"]["exported"], 1, manifest)
        exported = self.destination / "0001.wav"
        self.assertTrue(exported.is_file(), "destination 必须照常落盘")
        self.assertEqual(file_hash(exported), hashlib.sha256(self.converted.read_bytes()).hexdigest())


class _RenameDenier:
    """os.rename 替身：按谓词拒绝指定次数，形状是真实 WinError（errno 13 + winerror 5）。"""

    def __init__(self, predicate, denials=1, winerror=5):
        self.real = os.rename
        self.predicate = predicate
        self.denials = denials
        self.winerror = winerror
        self.hits = 0

    def __call__(self, src, dst, *args, **kwargs):
        if self.denials > 0 and self.predicate(Path(src), Path(dst)):
            self.denials -= 1
            self.hits += 1
            raise PermissionError(13, "模拟的句柄占用", None, self.winerror)
        return self.real(src, dst, *args, **kwargs)


class StagingRenameRetryTests(unittest.TestCase):
    """legacy 导出路径的目录就位（.audio-export-* staging → 目标导出目录）：170 行 mkdtemp
    出 staging，258 行保证目标不存在（空新目录契约），260 的 rename 整体成功或整体失败，
    失败则 finally 清理。与上面四处文件级换入是同一瞬时句柄语义，但它是目录树的一次性
    改名，不是多步事务；夹具镜像 LegacyConversionSwapRetryTests（legacy 路径才走 260）。
    """

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="staging_rename_retry_")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "项目"
        self.destination = self.root / "导出"
        self.ffmpeg = self.root / "ffmpeg-stub.exe"
        self.ffmpeg.write_bytes(b"legacy path only checks this file exists")
        source = pcm_wave(self.project / "speakers/s1/audio/generated/t1/source.wav", rate=48000)
        self.converted = pcm_wave(self.root / "ffmpeg_output.wav", rate=16000, seconds=.2)
        self.item = {"item_id": "item1", "status": "succeeded", "audio_path": str(source),
            "sha256": file_hash(source), "filename": "0001.wav", "text": "测试", "language": "zh"}

    def _fake_popen(self, command, **_kwargs):
        converted_bytes = self.converted.read_bytes()

        class _Process:
            returncode = 0

            def __init__(self):
                Path(command[-1]).write_bytes(converted_bytes)

            def poll(self):
                return 0

            def wait(self):
                return 0

            def kill(self):
                pass

        return _Process()

    def _export(self, denier):
        with mock.patch("subprocess.Popen", side_effect=self._fake_popen), \
                mock.patch.object(os, "rename", denier):
            return export_audio_items([self.item], self.destination, project_path=self.project,
                speaker_id="s1", task_id="t1", sample_rate=16000, ffmpeg_path=self.ffmpeg)

    def test_one_transient_denial_of_the_staging_rename_still_publishes_the_export(self):
        denier = _RenameDenier(lambda src, dst: src.name.startswith(".audio-export-")
                               and src.is_dir())
        manifest = self._export(denier)
        self.assertEqual(denier.hits, 1, "目录改名必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertEqual(manifest["stats"]["exported"], 1, manifest)
        # 盘上状态：导出目录真的就位，staging 真的改名为目标目录而不是被留下。
        self.assertTrue((self.destination / "0001.wav").is_file())
        self.assertTrue((self.destination / "manifest.json").is_file())
        self.assertEqual([p.name for p in self.destination.parent.iterdir()
                          if p.name.startswith(".audio-export-")], [])

    def test_a_persistent_denial_fails_loudly_and_leaves_no_staging_behind(self):
        denier = _RenameDenier(lambda src, dst: src.name.startswith(".audio-export-")
                               and src.is_dir(), denials=99)
        with mock.patch("time.sleep", lambda seconds: None), self.assertRaises(OSError):
            self._export(denier)
        self.assertGreaterEqual(denier.hits, 6, "重试必须真的发生（attempts=6）")
        self.assertFalse(self.destination.exists(), "持久失败不得留下半就位目标")
        self.assertEqual([p.name for p in self.destination.parent.iterdir()
                          if p.name.startswith(".audio-export-")], [],
                         "持久失败后 staging 必须被 finally 清掉")


if __name__ == "__main__":
    unittest.main()
