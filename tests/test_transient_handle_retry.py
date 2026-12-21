"""落盘换入（rename/replace）必须扛过杀软/索引器的瞬时句柄占用。

本机全量测试实测过两次：deploy_ffmpeg 的发布 rename 与 annotations 的修订换入各被
WinError 5（拒绝访问）打断一次——杀软/索引器短暂持有新建文件的句柄，几毫秒后释放。
这两处都没有 deployment.py 那样的 journal+续跑兜底，一次瞬时拒绝就是一次可见失败，
所以对「瞬时句柄占用」（WinError 32 共享冲突 / 33 锁冲突 / 5 拒绝访问）做短退避重试；
其他 OSError（路径不存在、目标冲突 183 等）是真实状态，立即抛出不重试。

所有用例注入驱动：句柄竞争用假 os.replace/os.rename 制造，退避用注入的 sleep，
不碰真实杀软行为，也不真等待。
"""

import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import deploy_ffmpeg, storage
from voicepack_backend.annotations import AnnotationStore
from voicepack_backend.tool_paths import ToolPaths


class _Denied(PermissionError):
    """winerror 可控的 PermissionError 替身（必须是 OSError 子类，helper 只捕 OSError）。"""

    def __init__(self, winerror):
        super().__init__(winerror, "模拟的句柄占用")
        self.winerror = winerror


class HelperTests(unittest.TestCase):
    def test_transient_denials_are_retried_until_the_handle_is_released(self):
        attempts = []
        sleeps = []

        def flaky():
            attempts.append(1)
            if len(attempts) < 3:
                raise _Denied(5)
            return "published"

        result = storage.retry_on_transient_handle(flaky, sleep=sleeps.append)
        self.assertEqual(result, "published")
        self.assertEqual(len(attempts), 3)
        self.assertEqual(sleeps, [0.05, 0.1])

    def test_both_transient_kinds_share_the_ladder(self):
        # 33 = ERROR_LOCK_VIOLATION，与 32（共享冲突）同属「文件被短暂持有」家族；
        # 上游 storage.publish_new_directory 的独立实现同样收录（(5, 32, 33)）。
        # 本机遥测 305 次重试未见 33，补上属同族对齐：持久 33 的代价是有界白等后抛原始异常。
        for winerror in (5, 32, 33):
            with self.subTest(winerror=winerror):
                attempts = []
                sleeps = []

                def flaky():
                    attempts.append(1)
                    raise _Denied(winerror)

                with self.assertRaises(_Denied):
                    storage.retry_on_transient_handle(flaky, attempts=4, sleep=sleeps.append)
                self.assertEqual(len(attempts), 4)
                self.assertEqual(len(sleeps), 3)

    def test_the_transient_set_is_pinned_against_silent_drift(self):
        # 哨兵：谁能被重试是全部约 30 处调用点共同依赖的语义，集合内容不得静默增删。
        self.assertEqual(storage.TRANSIENT_HANDLE_ERRORS, (32, 33, 5))

    def test_non_transient_errors_raise_immediately_without_sleeping(self):
        attempts = []
        sleeps = []

        def flaky():
            attempts.append(1)
            raise _Denied(183)  # 目标已存在：真实状态，重试只会同样失败

        with self.assertRaises(_Denied):
            storage.retry_on_transient_handle(flaky, sleep=sleeps.append)
        self.assertEqual(len(attempts), 1)
        self.assertEqual(sleeps, [])


class _FakeResponse(io.BytesIO):
    def __init__(self, payload):
        super().__init__(payload)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _FlakyReplace:
    """os.replace/os.rename 替身：第一次遇到「目录换入」就拒绝，之后放行真实调用。"""

    def __init__(self, real, winerror=5):
        self.real = real
        self.denials = 0
        self.winerror = winerror

    def __call__(self, src, dst, *_args, **_kwargs):
        if os.path.isdir(src):
            self.denials += 1
            if self.denials == 1:
                # 真实 WinError 5 的形状：errno=EACCES(13) + winerror=5；2 参构造的
                # winerror 是 None，helper 判不出来。
                raise PermissionError(13, "模拟的句柄占用", None, 5)
        return self.real(src, dst, *_args, **_kwargs)


class _AnnotationProjectFixture(unittest.TestCase):
    """真项目 + 真导入 + 真说话人音频，供 annotations 的两处换入用例共用。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="anno_retry_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        from voicepack_ui.project_store import ProjectDraft, ProjectStore
        from voicepack_ui.training_drafts import TrainingDraftStore

        project_store = ProjectStore(self.root / "recent.json")
        self.project = project_store.create_project(ProjectDraft(
            category="air", name="校对项目", parent_dir=self.root / "projects",
            language="jp", speakers=["甲", "乙"]))
        config = project_store.load_project(self.project)
        TrainingDraftStore(self.project, config).save(TrainingDraftStore(self.project, config).load())
        self.store = AnnotationStore(self.project, config["speakers"][0]["id"])
        self.audio = self.root / "原音频"
        self.audio.mkdir()
        import wave
        for name in ("a.wav", "b.wav"):
            with wave.open(str(self.audio / name), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(16000)
                handle.writeframes(b"\x10\x00\xf0\xff" * 800)
        self.source = self.root / "原标注.list"
        self.source.write_text("a.wav|外部甲|JP|テスト一。\nb.wav|外部甲|JP|テスト二。\n", encoding="utf-8")

    def imported(self):
        return self.store.import_list(self.source, audio_dir=str(self.audio), confirmed_mapping=True,
                                      source_labels=["外部甲"], expected_revision="")


class AnnotationRevisionRetryTests(_AnnotationProjectFixture):
    """annotations.save_revision 的修订换入：一次瞬时拒绝不再让导入失败。"""

    def test_one_transient_denial_does_not_fail_the_import(self):
        real = os.replace
        with patch.object(os, "replace", _FlakyReplace(real)):
            record = self.imported()
        self.assertTrue(Path(record["metadata_path"]).is_file())
        self.assertEqual(record["stats"]["total"], 2)


class AnnotationExportListRetryTests(_AnnotationProjectFixture):
    """annotations.export_list 收口到门面后的两条现场证据。"""

    def test_one_transient_denial_of_the_export_swap_still_writes_the_list(self):
        self.imported()
        real_replace = os.replace
        denied = [True]

        def flaky(src, dst, *_args, **_kwargs):
            if denied[0]:
                denied[0] = False
                raise PermissionError(13, "模拟的句柄占用", None, 5)
            return real_replace(src, dst, *_args, **_kwargs)

        destination = self.root / "另存为" / "labels.list"
        with patch.object(os, "replace", flaky):
            written = self.store.export_list(destination)
        self.assertEqual(written.read_text(encoding="utf-8-sig").splitlines(),
                         ["a.wav|外部甲|JP|テスト一。", "b.wav|外部甲|JP|テスト二。"])
        self.assertEqual(list(destination.parent.glob(".*.tmp")), [], "换入后不得留下临时文件")

    def test_a_denied_temp_cleanup_does_not_mask_the_export_swap_failure(self):
        """旧代码在这里报的是清理的 winerror 32，真凶却是换入的 5——遮蔽缺陷的现场复现。"""
        import time as time_module

        self.imported()

        def always_denied_replace(src, dst, *_args, **_kwargs):
            raise PermissionError(13, "换入被模拟的句柄占用", None, 5)

        def denied_unlink(path, *_args, **_kwargs):
            raise PermissionError(33, "清理被模拟的句柄占用", None, 32)

        destination = self.root / "另存为" / "labels.list"
        with patch.object(os, "replace", always_denied_replace), \
                patch.object(os, "unlink", denied_unlink), \
                patch.object(time_module, "sleep", lambda seconds: None):
            with self.assertRaises(PermissionError) as raised:
                self.store.export_list(destination)
        self.assertEqual(raised.exception.winerror, 5, "必须报换入的真实失败，不是清理的 32")
        self.assertFalse(destination.exists())


class FFmpegPublishRetryTests(unittest.TestCase):
    """deploy_ffmpeg 的发布 rename：一次瞬时拒绝不再让整次部署报错。"""

    def setUp(self):
        self.app = None

    def test_one_transient_denial_does_not_fail_the_deployment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real_rename = os.rename
            with patch.object(os, "rename", _FlakyReplace(real_rename)), \
                    patch.object(deploy_ffmpeg, "download_archive", self._fake_download), \
                    patch.object(deploy_ffmpeg, "verify_capabilities",
                                 return_value={"ffmpeg_version": "test"}):
                manifest = deploy_ffmpeg._deploy_unlocked(root)
                target = ToolPaths(root).tool_dir / "ffmpeg"
                self.assertTrue((target / "component_manifest.json").is_file())
        self.assertEqual(manifest["status"], "published")

    def _fake_download(self, destination, **_kwargs):
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        output = io.BytesIO()
        prefix = "ffmpeg-%s-essentials_build/" % deploy_ffmpeg.VERSION
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr(prefix + "bin/ffmpeg.exe", b"test-only executable bytes")
            archive.writestr(prefix + "bin/ffprobe.exe", b"test-only probe bytes")
            archive.writestr(prefix + "LICENSE", b"test-only license")
            archive.writestr(prefix + "README.txt", b"test-only readme")
        destination.write_bytes(output.getvalue())
        return destination


class WriteJsonRetryTests(unittest.TestCase):
    """write_json 是全项目写盘底座：它的换入与临时文件清理都要扛过瞬时句柄占用。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="write_json_retry_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_a_transient_denial_of_the_swap_is_retried_and_the_json_lands(self):
        real_replace = os.replace
        denied = [True]

        def flaky(src, dst, *_args, **_kwargs):
            if denied[0]:
                denied[0] = False
                raise PermissionError(13, "模拟的句柄占用", None, 5)
            return real_replace(src, dst, *_args, **_kwargs)

        target = self.root / "data" / "manifest.json"
        with patch.object(os, "replace", flaky):
            storage.write_json(target, {"组件": "v1"})
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"组件": "v1"})

    def test_a_denied_temp_cleanup_does_not_mask_the_real_swap_failure(self):
        import time as time_module

        def always_denied_replace(src, dst, *_args, **_kwargs):
            raise PermissionError(13, "换入被模拟的句柄占用", None, 5)

        def denied_unlink(path, *_args, **_kwargs):
            raise PermissionError(33, "清理被模拟的句柄占用", None, 32)

        target = self.root / "manifest.json"
        with patch.object(os, "replace", always_denied_replace), \
                patch.object(os, "unlink", denied_unlink), \
                patch.object(time_module, "sleep", lambda seconds: None):
            with self.assertRaises(PermissionError) as raised:
                storage.write_json(target, {"k": "v"})
        # 清理失败不得盖掉换入的真实失败：报出来的必须是 winerror 5（换入），不是 32（清理）。
        self.assertEqual(raised.exception.winerror, 5)
        self.assertFalse(target.exists())


class WriteTextAtomicFacadeTests(unittest.TestCase):
    """文本原子写门面必须一次到位地带上 write_json 那套加固：换入重试 + 清理不遮蔽真实失败。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="write_text_atomic_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_a_transient_denial_of_the_swap_is_retried_and_the_text_lands(self):
        real_replace = os.replace
        denied = [True]

        def flaky(src, dst, *_args, **_kwargs):
            if denied[0]:
                denied[0] = False
                raise PermissionError(13, "模拟的句柄占用", None, 5)
            return real_replace(src, dst, *_args, **_kwargs)

        target = self.root / "out" / "annotations.list"
        with patch.object(os, "replace", flaky):
            storage.write_text_atomic(target, "a.wav|甲|JP|本文\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "a.wav|甲|JP|本文\n")
        self.assertEqual(list(target.parent.glob(".*.tmp")), [], "换入后不得留下临时文件")

    def test_a_denied_temp_cleanup_does_not_mask_the_real_swap_failure(self):
        import time as time_module

        def always_denied_replace(src, dst, *_args, **_kwargs):
            raise PermissionError(13, "换入被模拟的句柄占用", None, 5)

        def denied_unlink(path, *_args, **_kwargs):
            raise PermissionError(33, "清理被模拟的句柄占用", None, 32)

        target = self.root / "annotations.list"
        with patch.object(os, "replace", always_denied_replace), \
                patch.object(os, "unlink", denied_unlink), \
                patch.object(time_module, "sleep", lambda seconds: None):
            with self.assertRaises(PermissionError) as raised:
                storage.write_text_atomic(target, "text\n")
        # 报出来的必须是换入的 winerror 5，不是清理的 32：清理异常盖掉真凶是上一轮验证过的遮蔽缺陷。
        self.assertEqual(raised.exception.winerror, 5)
        self.assertFalse(target.exists())

    def test_a_non_transient_swap_failure_raises_immediately_without_sleeping(self):
        import time as time_module

        attempts = []

        def conflicting_replace(src, dst, *_args, **_kwargs):
            attempts.append(1)
            raise PermissionError(17, "模拟的目标冲突", None, 183)

        target = self.root / "annotations.list"
        with patch.object(os, "replace", conflicting_replace), \
                patch.object(time_module, "sleep", side_effect=AssertionError("非瞬态错误不得退避")):
            with self.assertRaises(PermissionError) as raised:
                storage.write_text_atomic(target, "text\n")
        self.assertEqual(len(attempts), 1)
        self.assertEqual(raised.exception.winerror, 183)
        self.assertFalse(target.exists())

    def test_default_newline_keeps_the_caller_platform_line_endings(self):
        """接线点靠默认 newline=None 保住旧文件的换行语义，不能被门面悄悄改成 LF。"""
        target = self.root / "annotations.list"
        storage.write_text_atomic(target, "一\n二\n")
        self.assertEqual(target.read_bytes(), ("一\n二\n").replace("\n", os.linesep).encode("utf-8"))
        verbatim = self.root / "verbatim.list"
        storage.write_text_atomic(verbatim, "一\n二\n", newline="\n")
        self.assertEqual(verbatim.read_bytes(), "一\n二\n".encode("utf-8"))


class WriteJsonFormatContractTests(unittest.TestCase):
    """write_json 收口到门面之后，落盘格式必须被永久钉住，不能只靠一次性脚本证明逐字节不变。

    变异复核发现：把 write_json 还原成门面之前的独立实现，本模块全绿——委托关系本身没有
    哨兵。这里钉的是契约（ensure_ascii=False、indent=2、utf-8 无 BOM、分隔符按 os.linesep
    转换），任何改动只要动了产出的字节就会转红。
    """

    PAYLOADS = {
        "unicode": {"组件": "语音包", "path": "D:\\项目\\a.wav", "n": 1},
        "empty": {},
        "empty_list": [],
        "nested": {"a": [1, 2.5, True, None, {"b": []}], "c": {"d": {}}},
        "text_newlines": {"body": "第一行\n第二行\r\n第三行\r尾"},
        "separators": {"u": "  ", "nel": "", "nul": "\x00", "quote": 'a"b\\c'},
        "nonstring_keys": {7: "int key"},
        "infinites": {"pos": float("inf"), "neg": float("-inf"), "nan": float("nan"), "zero": -0.0},
    }

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="write_json_contract_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_the_produced_bytes_match_the_documented_format(self):
        for name, value in self.PAYLOADS.items():
            with self.subTest(payload=name):
                target = self.root / (name + ".json")
                storage.write_json(target, value)
                expected = json.dumps(value, ensure_ascii=False, indent=2)
                self.assertEqual(target.read_bytes(),
                                 expected.replace("\n", os.linesep).encode("utf-8"))
                self.assertFalse(target.read_bytes().startswith(b"\xef\xbb\xbf"), "不得写 BOM")

    def test_read_json_still_round_trips_except_for_non_finite_floats(self):
        for name, value in self.PAYLOADS.items():
            if name == "infinites":
                continue  # Infinity/NaN 照常落盘，但默认 json.load 会解析成非有限浮点，另测
            with self.subTest(payload=name):
                target = self.root / (name + ".json")
                storage.write_json(target, value)
                self.assertEqual(storage.read_json(target), json.loads(json.dumps(value)))

    def test_a_bom_prefixed_legacy_file_is_still_readable(self):
        target = self.root / "legacy.json"
        target.write_bytes(b"\xef\xbb\xbf" + json.dumps({"组件": "旧项目"}, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(storage.read_json(target), {"组件": "旧项目"})

    def test_non_finite_floats_are_written_in_the_json_infinity_shape(self):
        target = self.root / "infinites.json"
        storage.write_json(target, {"pos": float("inf")})
        self.assertIn(b"Infinity", target.read_bytes())

    def test_write_json_delegates_to_the_facade_with_the_documented_shape(self):
        """委托关系本身要有哨兵：变异复核发现把 write_json 换回独立实现时全绿。"""
        real = storage.write_text_atomic
        seen = []

        def spy(path, text, **kwargs):
            seen.append((Path(path).name, text, kwargs))
            return real(path, text, **kwargs)

        value = {"组件": "v1", "嵌套": [1, {"k": None}], "path": "D:\\项目\\a.wav"}
        with patch.object(storage, "write_text_atomic", spy):
            storage.write_json(self.root / "settings.json", value)
        self.assertEqual(len(seen), 1, "write_json 必须经门面落盘")
        name, text, kwargs = seen[0]
        self.assertEqual(name, "settings.json")
        self.assertEqual(text, json.dumps(value, ensure_ascii=False, indent=2),
                         "序列化形状（ensure_ascii/indent）不得漂移")
        self.assertEqual(kwargs, {}, "委托不得改 encoding/newline 默认值")


class AnnotationRevisionCleanupMaskingTests(_AnnotationProjectFixture):
    """save_revision 的 finally rmtree 也在同一缺陷形态里：清理异常会盖掉换入的真因。"""

    def test_a_denied_staging_cleanup_does_not_mask_the_revision_swap_failure(self):
        import shutil as shutil_module
        import time as time_module

        real_replace = os.replace

        def denied_swap(src, dst, *_args, **_kwargs):
            # 只拒绝目录换入（393 那一处），write_json 的文件换入照常放行。
            if os.path.isdir(src):
                raise PermissionError(13, "换入被模拟的句柄占用", None, 5)
            return real_replace(src, dst, *_args, **_kwargs)

        def denied_rmtree(path, *_args, **_kwargs):
            raise PermissionError(33, "清理被模拟的句柄占用", None, 32)

        sleeps = []
        with patch.object(os, "replace", denied_swap), \
                patch.object(shutil_module, "rmtree", denied_rmtree), \
                patch.object(time_module, "sleep", sleeps.append):
            with self.assertRaises(PermissionError) as raised:
                self.imported()
        self.assertEqual(raised.exception.winerror, 5, "必须报换入的真实失败，不是清理的 32")
        # 冻结预算是这条链的界面契约：换入满档 1.55s + 清理短阶梯 0.15s = 上限 1.7s。
        # 这条槽是 GUI 线程直连（annotation_editor.py:382-389），谁把清理也换回满阶梯，
        # 这里就会以 3.1s 变红，逼着改的人重新确认界面影响。
        self.assertEqual(sleeps, [0.05, 0.1, 0.2, 0.4, 0.8, 0.05, 0.1])
        self.assertAlmostEqual(sum(sleeps), 1.7, places=9)


if __name__ == "__main__":
    unittest.main()
