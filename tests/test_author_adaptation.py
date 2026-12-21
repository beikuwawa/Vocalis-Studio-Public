"""Small isolated author-adaptation fixtures; no model, FMOD build or game.

RIFF/FEV fixtures only exercise signature/routing/byte preservation. They are
not described as real playable banks or a completed game voice pack.
"""
import copy
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import wave
import zipfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QColor, QImage

from voicepack_backend.author_adaptation import (AuthorAdaptationCancelled,
    AuthorAdaptationConflict, AuthorAdaptationError, AuthorAdaptationStore, validate_info)
from voicepack_backend.project_access import _FileLease
from voicepack_backend.project_paths import project_record
from voicepack_backend.storage import file_hash, read_json, write_json


class AuthorAdaptationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="作者 适配 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "隔离 项目"
        self.project.mkdir()
        write_json(self.project / "project.json", {"schema_version": 2, "layout_version": 2,
            "project_id": "test-project", "name": "测试作品", "category": "air", "speakers": []})
        self.store = AuthorAdaptationStore(self.project)
        self.initial = self.store.load()
        self.cover = self.root / "原始 封面.jpg"
        image = QImage(32, 24, QImage.Format_RGB32)
        image.fill(QColor("#ee8844"))
        self.assertTrue(image.save(str(self.cover), "JPG"))
        self.wav = self.root / "样音.wav"
        with wave.open(str(self.wav), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes((1234).to_bytes(2, "little", signed=True) * 4800)
        self.bank = self.root / "真实签名夹具.bank"
        self.bank.write_bytes(b"RIFF" + (20).to_bytes(4, "little") + b"FEV " + b"fixture-only")

    def info(self):
        return {"title": "独立作品", "author": "虚构作者", "version": "1.2", "tags": ["空战"],
                "language": ["中", "日"], "preview_use_random_bank": False,
                "preview_audio_files": [{"id": "sample-a", "display_name": "主样音"}],
                "related_voicepacks": [{"id": "related-a", "name": "关联作品", "description": "虚构资料",
                    "preview_audio_files": [{"id": "sample-b", "display_name": "关联样音"}]}]}

    def inputs(self):
        return {"cover": str(self.cover), "preview_audio_files": {"sample-a": str(self.wav)},
            "related_voicepacks": {"related-a": {"avatar": str(self.cover),
                "preview_audio_files": {"sample-b": str(self.wav)}}}}

    def save(self):
        return self.store.save(self.info(), self.inputs(), self.initial["revision"])

    def plan(self, mode="full", **kwargs):
        output = self.root / ("输出(AimerWT).bank" if mode == "full" else "分离 输出")
        return self.store.plan_distribution([{"path": str(self.bank),
            "relative_path": "sound/aircraft_voice.bank"}], str(output), mode, **kwargs)

    def test_identity_record_and_profile_are_project_owned(self):
        self.assertEqual(self.initial["work_id"], AuthorAdaptationStore(self.project).load()["work_id"])
        self.assertEqual(project_record(self.project, "author_work.json"), self.store.path)
        self.assertIn("导出与分配记录", str(self.store.path))
        self.assertNotIn("AimerWT", str(self.store.path))
        self.assertEqual("", self.initial["info"]["author"])
        self.assertNotIn("profile", self.initial)
        self.assertIn("作者分发", self.initial["suggested_output_directory"])

    def test_legacy_and_compact_layout_use_registered_record_entry(self):
        for layout in ("legacy", "compact"):
            with self.subTest(layout=layout):
                project = self.root / layout
                project.mkdir()
                if layout == "legacy":
                    write_json(project / "project.json", {"schema_version": 1,
                        "project_id": layout, "category": "land", "name": layout, "speakers": []})
                else:
                    (project / "info").mkdir()
                    write_json(project / "info/project.json", {"schema_version": 2, "layout_version": 2,
                        "storage_profile": "compact-v1", "project_id": layout,
                        "category": "land", "name": layout, "speakers": []})
                store = AuthorAdaptationStore(project)
                doc = store.load()
                self.assertEqual(layout, doc["project_id"])
                self.assertEqual(store.path, project_record(project, "author_work.json"))
                self.assertEqual(doc["work_id"], store.load()["work_id"])

    def test_immutable_png_audio_and_stable_ids_survive_source_move(self):
        cover_before, wav_before = file_hash(self.cover), file_hash(self.wav)
        doc = self.save()
        main = doc["info"]["preview_audio_files"][0]
        self.assertEqual("sample-a", main["id"])
        self.assertTrue(main["source_file"].endswith(".wav"))
        self.assertEqual(wav_before, doc["media"]["sample-a"]["sha256"])
        cover = self.project / doc["media"][doc["cover_asset_id"]]["path"]
        self.assertEqual(b"\x89PNG\r\n\x1a\n", cover.read_bytes()[:8])
        self.assertEqual(cover_before, file_hash(self.cover))
        old_audio = self.project / doc["media"]["sample-a"]["path"]
        self.wav.rename(self.root / "已移动.wav")
        reloaded = AuthorAdaptationStore(self.project).load()
        self.assertEqual(str(old_audio), reloaded["preview"]["audio_paths"]["sample-a"])
        changed = copy.deepcopy(doc["info"])
        changed["title"] = "改名不改媒体"
        saved = self.store.save(changed, {}, doc["revision"])
        self.assertEqual(doc["media"], saved["media"])
        self.assertEqual(file_hash(old_audio), wav_before)

    def test_replacement_keeps_old_bytes_and_failure_keeps_record(self):
        doc = self.save()
        old = self.project / doc["media"]["sample-a"]["path"]
        original = old.read_bytes()
        with wave.open(str(self.wav), "wb") as audio:
            audio.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
            audio.writeframes((-700).to_bytes(2, "little", signed=True) * 3200)
        saved = self.store.save(doc["info"], {"preview_audio_files": {"sample-a": str(self.wav)}}, doc["revision"])
        self.assertNotEqual(doc["media"]["sample-a"]["path"], saved["media"]["sample-a"]["path"])
        self.assertEqual(original, old.read_bytes())
        before = self.store.path.read_bytes()
        from voicepack_backend import author_adaptation as module
        real_write = module.write_json
        def fail_author(path, value):
            if Path(path) == self.store.path:
                raise OSError("injected metadata publication failure")
            return real_write(path, value)
        with patch.object(module, "write_json", fail_author), self.assertRaises(OSError):
            self.store.save(saved["info"], {"cover": str(self.cover)}, saved["revision"])
        self.assertEqual(before, self.store.path.read_bytes())
        self.assertEqual(original, old.read_bytes())

    def test_invalid_media_and_stale_save_never_replace_authority(self):
        doc = self.save()
        before = self.store.path.read_bytes()
        broken = self.root / "损坏.png"
        broken.write_bytes(b"not an image")
        with self.assertRaises(AuthorAdaptationError):
            self.store.save(doc["info"], {"cover": str(broken)}, doc["revision"])
        truncated = self.root / "截断.wav"
        truncated.write_bytes(self.wav.read_bytes()[:-10])
        with self.assertRaises(ValueError):
            self.store.save(doc["info"], {"preview_audio_files": {"sample-a": str(truncated)}}, doc["revision"])
        with self.assertRaises(AuthorAdaptationConflict):
            self.store.save(doc["info"], {}, 0)
        self.assertEqual(before, self.store.path.read_bytes())

    def test_preview_clear_and_draft_do_not_replace_saved_info(self):
        doc = self.save()
        result = self.store.preview(doc["info"], {"clear_cover": True,
            "related_voicepacks": {"related-a": {"clear_avatar": True}}})
        self.assertEqual("", result["preview"]["cover_data_url"])
        self.assertEqual({}, result["preview"]["related_avatar_data_urls"])
        self.assertEqual(doc["revision"], self.store.load()["revision"])
        draft = copy.deepcopy(doc["info"])
        draft["title"] = "尚未保存的标题"
        saved = self.store.save_draft(draft, doc["revision"])
        self.assertEqual(doc["info"]["title"], saved["info"]["title"])
        self.assertEqual(draft["title"], saved["draft"]["info"]["title"])

    def test_draft_media_reopens_and_explicit_discard_preserves_saved_work(self):
        doc = self.save()
        draft = copy.deepcopy(doc["info"])
        draft["title"] = "未提交草稿"
        draft["preview_audio_files"].append({"id": "sample-new", "display_name": "新样音"})
        pending = {"cover": str(self.cover), "preview_audio_files": {"sample-new": str(self.wav)}}
        saved = self.store.save_draft(draft, doc["revision"], pending)
        reopened = AuthorAdaptationStore(self.project).load()
        self.assertEqual(draft["title"], reopened["draft"]["info"]["title"])
        self.assertEqual(str(self.wav), reopened["draft"]["media_inputs"]["preview_audio_files"]["sample-new"])
        self.assertEqual(str(self.wav), reopened["preview"]["audio_paths"]["sample-new"])
        self.assertEqual(doc["info"], reopened["info"])
        with self.assertRaises(AuthorAdaptationConflict):
            self.plan()
        self.cover.rename(self.root / "暂时移动.jpg")
        missing = self.store.load()
        self.assertIn("preview_error", missing)
        self.assertEqual(draft["title"], missing["draft"]["info"]["title"])
        cleared = self.store.clear_draft(saved["revision"])
        self.assertIsNone(cleared["draft"])
        self.assertEqual(doc["info"], cleared["info"])
        self.assertEqual(doc["media"], cleared["media"])

    def test_draft_write_failure_preserves_old_record_and_new_draft_input(self):
        before = self.store.path.read_bytes()
        info, incoming = self.info(), self.inputs()
        with patch("voicepack_backend.author_adaptation.write_json", side_effect=OSError("injected")), self.assertRaises(OSError):
            self.store.save_draft(info, 0, incoming)
        self.assertEqual(before, self.store.path.read_bytes())
        self.assertEqual("独立作品", info["title"])
        self.assertEqual(str(self.wav), incoming["preview_audio_files"]["sample-a"])

    def test_limits_duplicate_ids_and_invalid_links_are_explicit(self):
        info = self.info()
        info["preview_audio_files"] *= 4
        with self.assertRaises(AuthorAdaptationError):
            validate_info(info)
        info = self.info()
        info["related_voicepacks"][0]["preview_audio_files"][0]["id"] = "sample-a"
        with self.assertRaises(AuthorAdaptationError):
            validate_info(info)
        with self.assertRaises(AuthorAdaptationError):
            validate_info(dict(title="作品", link_wtlive="javascript:alert(1)"))

    def test_check_requires_audio_and_cancellation_preserves_original(self):
        before = self.store.path.read_bytes()
        with self.assertRaises(AuthorAdaptationError):
            self.store.check(self.info())
        with self.assertRaises(AuthorAdaptationCancelled):
            self.store.save(self.info(), self.inputs(), 0, cancelled=lambda: True)
        self.assertEqual(before, self.store.path.read_bytes())
        self.assertTrue(self.store.check(self.info(), self.inputs())["valid"])

    def test_hash_is_chunk_cancellable_and_plan_cancel_does_not_publish(self):
        from voicepack_backend.author_adaptation import _identity
        large = self.root / "大文件夹具.bank"
        large.write_bytes(self.bank.read_bytes() + b"x" * (3 * 1024 * 1024))
        calls = []
        def cancelled():
            calls.append(1)
            return len(calls) >= 3
        with self.assertRaises(AuthorAdaptationCancelled):
            _identity(large, cancelled)
        self.assertEqual(3, len(calls))
        event = threading.Event()
        event.set()
        with self.assertRaises(AuthorAdaptationCancelled):
            self.store.plan_distribution([{"path": str(self.bank)}],
                str(self.root / "取消(AimerWT).bank"), cancelled=event)
        plans = self.store.path.parent / "author_distribution_plans"
        self.assertFalse(plans.exists() and list(plans.glob("*.json")))

    def test_real_ffmpeg_mp3_decode_preserves_original_bytes_without_dsp(self):
        from voicepack_backend.tool_paths import get_tool_paths
        ffmpeg = get_tool_paths().export_ffmpeg
        if not ffmpeg.is_file():
            self.skipTest("Existing isolated FFmpeg is unavailable; no download")
        mp3 = self.root / "真实解码夹具.mp3"
        encoded = subprocess.run([str(ffmpeg), "-nostdin", "-hide_banner", "-v", "error",
            "-i", str(self.wav), "-c:a", "libmp3lame", str(mp3)], capture_output=True, timeout=20)
        self.assertEqual(0, encoded.returncode, encoded.stderr.decode("utf-8", "replace"))
        before = mp3.read_bytes()
        info = {"title": "MP3小夹具", "preview_use_random_bank": False,
                "preview_audio_files": [{"id": "mp3-a", "display_name": "MP3"}]}
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP forbidden")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("manual DSP forbidden")):
            doc = self.store.save(info, {"preview_audio_files": {"mp3-a": str(mp3)}}, 0)
        managed = self.project / doc["media"]["mp3-a"]["path"]
        self.assertEqual(before, managed.read_bytes())
        self.assertTrue(doc["info"]["preview_audio_files"][0]["source_file"].endswith(".mp3"))
        self.assertGreater(doc["media"]["mp3-a"]["duration_seconds"], 0)

    def test_corrupt_record_is_not_defaulted_or_overwritten(self):
        self.store.path.write_text('{"broken":', encoding="utf-8")
        before = self.store.path.read_bytes()
        with self.assertRaises(ValueError):
            self.store.load()
        self.assertEqual(before, self.store.path.read_bytes())

    def test_media_external_rewrite_is_reported(self):
        doc = self.save()
        managed = self.project / doc["media"]["sample-a"]["path"]
        managed.write_bytes(b"changed")
        with self.assertRaises(AuthorAdaptationError):
            self.store.load()

    def test_full_manifest_alias_bytes_and_no_recursive_private_files(self):
        doc = self.save()
        (self.project / "不应上传.txt").write_text("private fixture", encoding="utf-8")
        plan = self.plan(info_bank=True, cover_bank=True)
        plan_before = copy.deepcopy(plan)
        # Frontend changes cannot add entries: build uses only persisted plan_id.
        plan["entries"].append({"path": str(self.project / "不应上传.txt"), "relative_path": "private.txt"})
        with self.assertRaises(AuthorAdaptationConflict):
            self.store.build_distribution(plan)
        result = self.store.build_distribution(plan_before)
        with zipfile.ZipFile(result["output_path"]) as archive:
            self.assertEqual({row["relative_path"] for row in plan_before["entries"]}, set(archive.namelist()))
            self.assertNotIn("private.txt", archive.namelist())
            info_bytes = next(row["text"].encode("utf-8") for row in plan_before["entries"] if row["kind"] == "info")
            self.assertEqual(info_bytes, archive.read("info.bank"))
            self.assertEqual(b"\x89PNG\r\n\x1a\n", archive.read("cover.bank")[:8])
            public = json.loads(info_bytes)
            sample = public["preview_audio_files"][0]
            self.assertTrue(sample["source_file"].endswith(".wav"))
            self.assertEqual(self.wav.read_bytes(), archive.read(sample["source_file"]))
            self.assertEqual(self.bank.read_bytes(), archive.read("sound/aircraft_voice.bank"))
            self.assertNotIn("id", sample)
            self.assertNotIn("project_id", public)
        self.assertEqual(doc["work_id"], result["work_id"])

    def test_fake_bank_duplicate_and_traversal_are_rejected(self):
        self.save()
        output = str(self.root / "输出(AimerWT).bank")
        fake = self.root / "伪装.bank"
        fake.write_bytes(b"PK\x03\x04fixture")
        with self.assertRaises(AuthorAdaptationError):
            self.store.plan_distribution([{"path": str(fake)}], output)
        for name in ("../escape.bank", "C:/escape.bank", "info.bank"):
            with self.subTest(name=name), self.assertRaises(AuthorAdaptationError):
                self.store.plan_distribution([{"path": str(self.bank), "relative_path": name}], output, info_bank=True)

    def test_changed_inputs_and_stale_revision_reject_publication(self):
        doc = self.save()
        plan = self.plan()
        self.bank.write_bytes(self.bank.read_bytes() + b"changed")
        with self.assertRaises(AuthorAdaptationError):
            self.store.build_distribution(plan)
        self.assertFalse(Path(plan["output_path"]).exists())
        plan = self.plan()
        self.store.save(doc["info"], {}, doc["revision"])
        with self.assertRaises(AuthorAdaptationConflict):
            self.store.build_distribution(plan)

    def test_unreadable_target_is_not_missing_and_changed_parent_is_rejected(self):
        from voicepack_backend.author_adaptation import _identity
        target = self.root / "未知目标(AimerWT).bank"
        real_stat = Path.lstat
        def denied(path):
            if Path(path) == target:
                raise PermissionError("injected target stat denial")
            return real_stat(path)
        with patch.object(Path, "lstat", denied), self.assertRaises(PermissionError):
            _identity(target)
        self.save()
        parent = self.root / "原父目录"
        parent.mkdir()
        plan = self.store.plan_distribution([{"path": str(self.bank)}], str(parent / "作品(AimerWT).bank"))
        parent.rename(self.root / "保留原父目录")
        parent.mkdir()
        with self.assertRaises(AuthorAdaptationConflict):
            self.store.build_distribution(plan)
        self.assertFalse((parent / "作品(AimerWT).bank").exists())

    def test_overwrite_needs_confirmation_preserves_backup_and_target_race(self):
        self.save()
        first = self.store.build_distribution(self.plan())
        target = Path(first["output_path"])
        old_bytes = target.read_bytes()
        plan = self.plan()
        with self.assertRaises(AuthorAdaptationConflict):
            self.store.build_distribution(plan)
        self.assertEqual(old_bytes, target.read_bytes())
        changed = target.read_bytes() + b"external"
        target.write_bytes(changed)
        with self.assertRaises(AuthorAdaptationConflict):
            self.store.build_distribution(plan, overwrite_confirmed=True)
        plan = self.plan()
        result = self.store.build_distribution(plan, overwrite_confirmed=True)
        self.assertEqual(changed, Path(result["backup_path"]).read_bytes())

    def test_cancel_and_registration_error_leave_old_product(self):
        self.save()
        initial = self.store.build_distribution(self.plan())
        target = Path(initial["output_path"])
        old_bytes = target.read_bytes()
        plan = self.plan()
        old_record = self.store.path.read_bytes()
        with self.assertRaises(AuthorAdaptationCancelled):
            self.store.build_distribution(plan, overwrite_confirmed=True, cancelled=lambda: True)
        from voicepack_backend import author_adaptation as module
        real_write = module.write_json
        def fail_record(path, value):
            if Path(path) == self.store.path:
                raise OSError("injected post-publication record failure")
            return real_write(path, value)
        with patch.object(module, "write_json", fail_record), self.assertRaises(OSError):
            self.store.build_distribution(plan, overwrite_confirmed=True)
        self.assertEqual(old_bytes, target.read_bytes())
        self.assertEqual(old_record, self.store.path.read_bytes())

    def test_derived_avatar_id_conflict_cannot_overwrite_sample(self):
        for owner in ("main", "related"):
            with self.subTest(owner=owner):
                info = self.info()
                if owner == "main":
                    info["preview_audio_files"][0]["id"] = "related-a-avatar"
                else:
                    info["related_voicepacks"][0]["preview_audio_files"][0]["id"] = "related-a-avatar"
                before = self.store.path.read_bytes()
                with self.assertRaises(AuthorAdaptationError):
                    validate_info(info)
                with self.assertRaises(AuthorAdaptationError):
                    self.store.save(info, {}, 0)
                self.assertEqual(before, self.store.path.read_bytes())

    def test_disk_plan_tampering_cannot_authorize_unselected_file(self):
        self.save()
        original = self.plan()
        extra = self.root / "不允许发布.txt"
        extra.write_text("private text fixture", encoding="utf-8")
        plan_file = self.store.path.parent / "author_distribution_plans" / (original["plan_id"] + ".json")
        tampered = read_json(plan_file)
        tampered["entries"].append({"path": str(extra), "relative_path": "secret.txt", "kind": "bank",
            "sha256": file_hash(extra), "size": extra.stat().st_size})
        write_json(plan_file, tampered)
        for caller in (original, original["plan_id"], dict(tampered, plan_sha256=original["plan_sha256"])):
            with self.subTest(caller=type(caller).__name__), self.assertRaises(AuthorAdaptationConflict):
                self.store.build_distribution(caller)
        self.assertFalse(Path(original["output_path"]).exists())
        self.assertEqual("private text fixture", extra.read_text("utf-8"))

    def test_registration_failure_preserves_external_replacement_and_backup(self):
        from voicepack_backend import author_adaptation as module
        import shutil
        self.save()
        for mode in ("full", "split"):
            with self.subTest(mode=mode):
                initial = self.store.build_distribution(self.plan(mode=mode))
                output = Path(initial["output_path"])
                original = output.read_bytes() if mode == "full" else (output / "sound/aircraft_voice.bank").read_bytes()
                plan = self.plan(mode=mode)
                record_before = self.store.path.read_bytes()
                real_write = module.write_json
                def replace_then_fail(path, value):
                    if Path(path) == self.store.path:
                        if mode == "full":
                            replacement = output.with_name("foreign.tmp")
                            replacement.write_bytes(b"external replacement fixture")
                            os.replace(replacement, output)
                        else:
                            shutil.rmtree(output)
                            output.mkdir()
                            (output / "foreign.txt").write_text("external replacement fixture", encoding="utf-8")
                        raise PermissionError("injected registration failure after external replace")
                    return real_write(path, value)
                with patch.object(module, "write_json", replace_then_fail), self.assertRaises(AuthorAdaptationConflict) as caught:
                    self.store.build_distribution(plan, overwrite_confirmed=True)
                if mode == "full":
                    self.assertEqual(b"external replacement fixture", output.read_bytes())
                else:
                    self.assertEqual("external replacement fixture", (output / "foreign.txt").read_text("utf-8"))
                backups = list(output.parent.glob(output.name + ".backup-*"))
                self.assertEqual(1, len(backups))
                if mode == "full":
                    self.assertEqual(original, backups[0].read_bytes())
                else:
                    self.assertEqual(original, (backups[0] / "sound/aircraft_voice.bank").read_bytes())
                self.assertIn(str(backups[0]), str(caught.exception))
                self.assertEqual(record_before, self.store.path.read_bytes())

    def test_split_paths_and_unowned_directory_protection(self):
        self.save()
        plan = self.plan(mode="split")
        result = self.store.build_distribution(plan)
        output = Path(result["output_path"])
        with zipfile.ZipFile(output / "作品(AimerWT).bank") as archive:
            info = json.loads(archive.read("info.json"))
            sample = info["preview_audio_files"][0]
            self.assertNotIn(sample["source_file"], archive.namelist())
            self.assertEqual(self.wav.read_bytes(), (output / sample["source_file"]).read_bytes())
        self.assertEqual(self.bank.read_bytes(), (output / "sound/aircraft_voice.bank").read_bytes())
        unknown = self.root / "不是本作品"
        unknown.mkdir()
        (unknown / "保留.txt").write_text("keep", encoding="utf-8")
        with self.assertRaises(AuthorAdaptationError):
            self.store.plan_distribution([{"path": str(self.bank)}], str(unknown), "split")
        self.assertTrue((unknown / "保留.txt").exists())
        plan = self.plan(mode="split")
        (output / "sound/aircraft_voice.bank").write_bytes(b"externally changed")
        with self.assertRaises(AuthorAdaptationConflict):
            self.store.build_distribution(plan, overwrite_confirmed=True)

    def test_real_cross_process_lease_blocks_without_overwriting(self):
        before = self.store.path.read_bytes()
        code = """import sys
from voicepack_backend.author_adaptation import AuthorAdaptationStore
try:
    AuthorAdaptationStore(sys.argv[1]).load()
except ValueError:
    print('BLOCKED')
else:
    raise SystemExit('lease incorrectly passed')
"""
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        with _FileLease(self.store.path.parent, True, lock_name=".author-adaptation.lock"):
            child = subprocess.run([sys.executable, "-B", "-c", code, str(self.project)],
                cwd=str(Path(__file__).resolve().parents[1]), capture_output=True, text=True,
                encoding="utf-8", env=env, timeout=20)
        self.assertEqual(0, child.returncode, child.stderr)
        self.assertIn("BLOCKED", child.stdout)
        self.assertEqual(before, self.store.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
