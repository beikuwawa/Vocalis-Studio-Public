# -*- coding: utf-8 -*-
"""裁剪页台词/切点落盘（素材库根索引，原子保存、指纹校验、坏文件容错）。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import wave
from array import array
from pathlib import Path
from unittest import mock

from voicepack_backend import clip_annotations as ann


def _write_wav(path: Path, duration_ms: int = 1000, rate: int = 16000) -> None:
    samples = array("h", (int(6000 * (1 if i % 2 else -1))
                          for i in range(int(rate * duration_ms / 1000))))
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())


class ClipAnnotationsStoreTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="clip_ann_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.lib = self.base / "lib"
        self.lib.mkdir()
        self.source = self.lib / "clips" / "说话人甲" / "使用素材" / "clip-0001.wav"
        _write_wav(self.source, 2000)
        patcher = mock.patch.dict(
            os.environ, {"VOICEWT_CLIP_LIBRARY": str(self.lib)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_save_and_load_roundtrip(self):
        rows = [{"start_ms": 0, "end_ms": 1000, "text": "你好", "export": True},
                {"start_ms": 1000, "end_ms": 2000, "text": "世界", "export": False}]
        result = ann.save(self.source, 2000, rows)
        self.assertTrue(result["saved"])
        loaded = ann.load(self.source, 2000)
        self.assertTrue(loaded["applied"])
        self.assertEqual(loaded["rows"], rows)

    def test_source_change_not_applied(self):
        ann.save(self.source, 2000, [{"start_ms": 0, "end_ms": 1000,
                                      "text": "旧", "export": True}])
        os.utime(self.source, ns=(1_000_000_000, 1_000_000_000))
        loaded = ann.load(self.source, 2000)
        self.assertFalse(loaded["applied"])
        self.assertEqual(loaded["rows"], [])

    def test_corrupt_store_treated_as_empty(self):
        ann.save(self.source, 2000, [{"start_ms": 0, "end_ms": 1000,
                                      "text": "先", "export": True}])
        path = self.lib / "clip_annotations.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertIn("clip-0001", next(iter(data)))
        path.write_text("{not json", encoding="utf-8")
        loaded = ann.load(self.source, 2000)
        self.assertEqual(loaded, {"rows": [], "applied": False})
        # 再保存一次用干净内容覆盖坏文件
        result = ann.save(self.source, 2000, [{"start_ms": 0, "end_ms": 500,
                                               "text": "再", "export": True}])
        self.assertTrue(result["saved"])
        self.assertTrue(ann.load(self.source, 2000)["applied"])

    def test_invalid_rows_dropped(self):
        rows = [{"start_ms": 800, "end_ms": 400, "text": "倒置"},
                {"start_ms": 0, "end_ms": 5000, "text": "超时长"},
                {"start_ms": 200, "end_ms": 900, "text": "合法", "export": True},
                {"start_ms": 300, "end_ms": 500, "text": "回退"}]
        ann.save(self.source, 2000, rows)
        loaded = ann.load(self.source, 2000)
        self.assertEqual([r["text"] for r in loaded["rows"]], ["合法"])

    def test_empty_rows_remove_entry(self):
        ann.save(self.source, 2000, [{"start_ms": 0, "end_ms": 100,
                                      "text": "x", "export": True}])
        ann.save(self.source, 2000, [])
        self.assertEqual(ann.load(self.source, 2000)["applied"], False)

    def test_export_text_gsv_format(self):
        target = self.base / "out" / "sep-1.list"
        result = ann.export_text(target, [
            {"path": str(self.base / "out" / "sep-1.wav"), "speaker": "说话人甲",
             "language": "zh", "text": "第一句"},
            {"path": "", "speaker": "甲", "language": "zh", "text": "无路径"},
            {"path": "b.wav", "speaker": "甲", "language": "zh", "text": ""}])
        self.assertEqual(result["count"], 1)
        content = target.read_text(encoding="utf-8")
        self.assertEqual(content.strip().split("|")[3], "第一句")
        self.assertEqual(len(content.strip().split("|")), 4)


class ClipOpsAnnotationsTests(unittest.TestCase):
    """clip_ops 三个 annotations op 的接线。"""

    def setUp(self):
        from PySide6.QtCore import QCoreApplication
        QCoreApplication.instance() or QCoreApplication(sys.argv[:1])
        self.base = Path(tempfile.mkdtemp(prefix="clip_ann_ops_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.lib = self.base / "lib"
        self.source = self.lib / "clips" / "说话人甲" / "使用素材" / "clip-0001.wav"
        _write_wav(self.source, 2000)
        patcher = mock.patch.dict(
            os.environ, {"VOICEWT_CLIP_LIBRARY": str(self.lib)})
        patcher.start()
        self.addCleanup(patcher.stop)
        from voicepack_service.clip_ops import ClipOps
        self.ops = ClipOps()

    def test_annotations_ops_roundtrip(self):
        saved = self.ops.annotations_save({
            "path": str(self.source), "duration_ms": 2000,
            "rows": [{"start_ms": 0, "end_ms": 900, "text": "台词", "export": True}]})
        self.assertTrue(saved["saved"])
        loaded = self.ops.annotations_get({"path": str(self.source),
                                           "duration_ms": 2000})
        self.assertTrue(loaded["applied"])
        self.assertEqual(loaded["rows"][0]["text"], "台词")
        exported = self.ops.annotations_export_text({
            "file": str(self.base / "list" / "batch.list"),
            "rows": [{"path": str(self.base / "x.wav"), "speaker": "说话人甲",
                      "language": "zh", "text": "台词"}]})
        self.assertEqual(exported["count"], 1)

    def _pump(self, start, timeout_ms=20000):
        from PySide6.QtCore import QEventLoop, QTimer
        self.events = getattr(self, "events", [])
        self.events.clear()
        start()
        loop = QEventLoop()
        tick = QTimer()
        tick.timeout.connect(
            lambda: loop.quit()
            if self.events and self.events[-1][1].get("phase") in
            ("done", "failed", "cancelled") else None)
        tick.start(50)
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(loop.quit)
        guard.start(timeout_ms)
        loop.exec()
        return self.events[-1][1] if self.events else {"phase": "timeout"}

    def test_open_restores_adjacent_segments_without_merging_or_dirty_undo(self):
        rows = [{"start_ms": 0, "end_ms": 980, "text": "甲", "export": True},
                {"start_ms": 980, "end_ms": 2000, "text": "乙", "export": False}]
        args = {"path": str(self.source), "duration_ms": 2000}
        self.assertTrue(self.ops.annotations_save({**args, "rows": rows})["saved"])
        opened = self.ops.timeline_open(args)
        self.assertFalse(opened["can_undo"])
        self.assertEqual(opened["segments"], [
            {"start": 0, "end": 980, "text": "甲", "export": True},
            {"start": 980, "end": 2000, "text": "乙", "export": False}])
        self.ops.script_set({"index": 1, "text": "乙改"})
        self.assertEqual(self.ops.timeline_open(args)["segments"][1]["text"], "乙改")

    def test_export_keeps_preexisting_sidecar(self):
        from voicepack_service.clip_ops import write_sibling_list

        before = self.base / "sep-1.list"
        before.write_bytes(b"existing user file")
        failures = []
        write_sibling_list(before.with_suffix(".wav"), "甲", True, "Test", "zh", failures)
        self.assertEqual(before.read_bytes(), b"existing user file")
        self.assertEqual(failures[0]["filename"], before.name)

    def test_export_writes_sibling_list_files(self):
        self.ops.timeline_open({"path": str(self.source), "duration_ms": 2000})
        self.ops.bind_events(
            lambda op, payload: self.events.append((op, dict(payload))))
        out = self.base / "out"
        # 导出两条带台词的段
        result = self._pump(lambda: self.ops.export_start({
            "ranges": [[0, 1000, "第一句"], [1000, 2000, ""]],
            "folder": str(out), "prefix": "sep", "format": "wav",
            "naming": "auto", "language": "zh"}))
        self.assertEqual(result["phase"], "done", result)
        self.assertTrue((out / "sep-1.wav").is_file())
        list_file = out / "sep-1.list"
        self.assertTrue(list_file.is_file(), "有台词的段必须写同名 .list")
        self.assertEqual(list_file.read_text(encoding="utf-8").strip().split("|")[3],
                         "第一句")
        self.assertFalse((out / "sep-2.list").exists(), "空台词段不写 .list")

    def test_export_without_list_flag(self):
        self.ops.timeline_open({"path": str(self.source), "duration_ms": 2000})
        self.ops.bind_events(
            lambda op, payload: self.events.append((op, dict(payload))))
        out = self.base / "out2"
        result = self._pump(lambda: self.ops.export_start({
            "ranges": [[0, 1000, "第一句"]],
            "folder": str(out), "prefix": "sep", "format": "wav",
            "naming": "auto", "write_list": False, "language": "zh"}))
        self.assertEqual(result["phase"], "done", result)
        self.assertFalse((out / "sep-1.list").exists())

    # ---- B5：分离导出同样写伴随 .list（同一函数、同两条语义） ----

    def _separation_env(self):
        """分离夹具：假 torch worker + 假权重，探测替身由用例自行打上。"""
        root = Path(__file__).resolve().parents[1]
        fake = root / "tests" / "fixtures" / "fake_separation_worker.py"
        settings = self.base / "settings"
        settings.mkdir(exist_ok=True)
        models = self.base / "models"
        models.mkdir(exist_ok=True)
        (models / "fake.ckpt").write_bytes(b"c")
        (models / "config.yaml").write_text("fake: true\n", encoding="utf-8")
        return {
            "VOCALIS_SETTINGS_DIR": str(settings),
            "VOCALIS_SEPARATION_BACKEND": "bs_roformer",
            "VOCALIS_SEPARATION_PYTHON": sys.executable,
            "VOCALIS_SEPARATION_MODEL": str(models / "fake.ckpt"),
            "VOCALIS_SEPARATION_WORKER_SCRIPT": str(fake),
        }

    def _export_separated(self, out, ranges, write_list=True):
        from voicepack_backend import clip_separation as sep
        self.ops.timeline_open({"path": str(self.source), "duration_ms": 2000})
        self.ops.bind_events(
            lambda op, payload: self.events.append((op, dict(payload))))
        probe = mock.patch.object(sep, "_probe_state", return_value=("ok", ""))
        with mock.patch.dict(os.environ, self._separation_env()), probe:
            return self._pump(lambda: self.ops.export_start({
                "ranges": ranges, "folder": str(out), "prefix": "sep",
                "format": "wav_separated", "naming": "auto",
                "write_list": write_list, "language": "zh"}))

    def test_export_separated_writes_sibling_list_files(self):
        out = self.base / "out_sep"
        result = self._export_separated(out, [[0, 1000, "第一句"], [1000, 2000, ""]])
        self.assertEqual(result["phase"], "done", result)
        self.assertTrue((out / "sep-1.wav").is_file())
        list_file = out / "sep-1.list"
        self.assertTrue(list_file.is_file(), "分离成品也要写同名 .list")
        self.assertIn("第一句", list_file.read_text(encoding="utf-8"))
        self.assertFalse((out / "sep-2.list").exists(), "空台词段不写 .list")
        self.assertFalse((out / ".vocalis-sep-tmp").exists(), "scratch 用完即删")

    def test_export_separated_without_list_flag(self):
        out = self.base / "out_sep2"
        result = self._export_separated(out, [[0, 1000, "第一句"]], write_list=False)
        self.assertEqual(result["phase"], "done", result)
        self.assertTrue((out / "sep-1.wav").is_file())
        self.assertFalse((out / "sep-1.list").exists())


class ClipHandoffReviewedTests(unittest.TestCase):
    """裁剪页送来的 .list 导入即已校对（mark_reviewed）。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="clip_handoff_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        from voicepack_backend.annotations import AnnotationStore
        from voicepack_backend.project_store import ProjectDraft, ProjectStore
        from voicepack_backend.training_drafts import TrainingDraftStore

        project_store = ProjectStore(self.root / "recent.json")
        self.project = project_store.create_project(ProjectDraft(
            category="air", name="交接项目", parent_dir=self.root / "projects",
            language="jp", speakers=["甲"]))
        config = project_store.load_project(self.project)
        TrainingDraftStore(self.project, config).save(TrainingDraftStore(self.project, config).load())
        self.store = AnnotationStore(self.project, config["speakers"][0]["id"])
        self.audio = self.root / "导出"
        self.audio.mkdir()
        for name in ("c.wav", "d.wav"):
            _write_wav(self.audio / name, 2000)
        self.source = self.root / "导出.list"
        self.source.write_text("c.wav|说话人甲|JP|こんにちは。\nd.wav|说话人甲|JP|世界。\n",
                               encoding="utf-8")

    def test_import_marks_reviewed(self):
        record = self.store.import_list(
            self.source, audio_dir=str(self.audio), confirmed_mapping=True,
            expected_revision="", mark_reviewed=True)
        self.assertEqual(record["stats"]["total"], 2)
        for row in record["rows"]:
            self.assertTrue(row["reviewed"], "裁剪清单导入的行必须已校对")
        reread = self.store.read_revision(record["revision"])
        self.assertTrue(all(row["reviewed"] for row in reread["rows"]))

    def test_import_without_flag_stays_pending(self):
        record = self.store.import_list(
            self.source, audio_dir=str(self.audio), confirmed_mapping=True,
            expected_revision="")
        for row in record["rows"]:
            self.assertFalse(row["reviewed"], "普通外部导入保持待校对")


class H1ListEscapeTests(unittest.TestCase):
    """H1：.list 竖线/换行/反斜杠转义——写出→导入闭环不断裂。"""

    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="h1_list_"))
        self.addCleanup(lambda: shutil.rmtree(self.base, ignore_errors=True))
        self.audio_dir = self.base / "audio"
        self.audio_dir.mkdir(parents=True)
        for name in ("a.wav", "b.wav", "c.wav", "d.wav"):
            _write_wav(self.audio_dir / name, 1000)

    def test_write_read_roundtrip_special_chars(self):
        from voicepack_backend.annotations import read_list
        target = self.base / "special.list"
        rows = [
            {"path": str(self.audio_dir / "a.wav"), "speaker": "甲",
             "language": "ZH", "text": "含|竖线"},
            {"path": str(self.audio_dir / "b.wav"), "speaker": "甲",
             "language": "ZH", "text": "含\n换行"},
            {"path": str(self.audio_dir / "c.wav"), "speaker": "甲",
             "language": "ZH", "text": "含\\反斜杠"},
            {"path": str(self.audio_dir / "d.wav"), "speaker": "甲",
             "language": "ZH", "text": "a\\|b 相邻转义"},
        ]
        result = ann.export_text(target, rows)
        self.assertEqual(result["count"], 4)
        # 台词里的竖线已转义：每行仍是 4 字段（split_list_line 口径）。
        for line in target.read_text(encoding="utf-8").splitlines():
            self.assertEqual(len(ann.split_list_line(line)), 4, line)
        loaded = read_list(target, audio_dir=str(self.audio_dir))
        self.assertEqual([row["text"] for row in loaded],
                         ["含|竖线", "含\n换行", "含\\反斜杠", "a\\|b 相邻转义"])

    def test_legacy_format_without_escapes_unchanged(self):
        from voicepack_backend.annotations import read_list
        target = self.base / "legacy.list"
        # 旧格式样例（无转义）：逐字段读回不变。
        target.write_text(
            "a.wav|说话人甲|ZH|普通文本\n"
            "b.wav|说话人甲|ZH|带一点标点，但没有反斜杠\n",
            encoding="utf-8")
        loaded = read_list(target, audio_dir=str(self.audio_dir))
        self.assertEqual([row["text"] for row in loaded],
                         ["普通文本", "带一点标点，但没有反斜杠"])

    def test_split_adjacent_escaped_pipes_edge(self):
        # 边界样例：切分按未转义竖线进行、字段保持原样；解转义只用于台词列。
        self.assertEqual(ann.split_list_line(r"a\|b\|c|x"),
                         [r"a\|b\|c", "x"])
        self.assertEqual(ann.unescape_list_field(r"a\|b\|c"), "a|b|c")
        self.assertEqual(ann.unescape_list_field(r"end\|"), "end|")
        self.assertEqual(ann.unescape_list_field(r"back\\slash"), r"back\slash")
        self.assertEqual(ann.unescape_list_field("trailing\\"), "trailing\\")
        # Windows 路径里的 \r/\n 字面序列不能被吃掉（旧文件兼容）。
        self.assertEqual(ann.split_list_line(r"D:\tmp\rt.wav|甲|ZH|词"),
                         [r"D:\tmp\rt.wav", "甲", "ZH", "词"])
        # 对比：按 `split("|")` 直接解析会把字段切碎（不对齐四字段语义）。
        self.assertEqual(r"a\|b\|c|x".split("|"), ["a\\", "b\\", "c", "x"])


if __name__ == "__main__":
    unittest.main()
