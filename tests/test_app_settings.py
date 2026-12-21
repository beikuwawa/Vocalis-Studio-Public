"""Isolated profile persistence tests; never touch QStandardPaths/AppData."""

import copy
import json
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import app_settings
from voicepack_backend.app_settings import (
    AppSettingsConflict, AppSettingsError, AppSettingsStore, LINK_KEYS,
    general_defaults, normalize_general, normalize_profile, profile_defaults,
    validate_profile,
)
from voicepack_backend.application_paths import ApplicationPaths


def png_bytes(size=256, color=(42, 94, 180, 255)):
    def chunk(kind, body):
        return (struct.pack(">I", len(body)) + kind + body +
                struct.pack(">I", zlib.crc32(kind + body) & 0xffffffff))
    pixels = (b"\0" + bytes(color) * size) * size
    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")


class AppSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name) / "中文 空格资料"
        self.store = AppSettingsStore(self.directory)

    def save(self, profile=None, avatar=None, revision=None):
        current = self.store.load()
        return self.store.save(profile or current["profile"], avatar,
                               expected_revision=current["revision"] if revision is None else revision)

    def test_empty_load_is_read_only_and_placeholder_not_persisted(self):
        loaded = self.store.load()
        self.assertEqual(loaded["revision"], 0)
        self.assertEqual(loaded["profile"]["name"], "")
        self.assertEqual(set(loaded["profile"]["links"]), set(LINK_KEYS))
        self.assertFalse(self.directory.exists())
        saved = self.save()
        self.assertEqual(saved["profile"]["name"], "")
        self.assertNotIn("创作者", self.store.path.read_text(encoding="utf-8"))

    def test_roundtrip_profile_and_managed_avatar(self):
        profile = profile_defaults()
        profile.update(name=" 隔离测试作者 ", bio="仅测试用资料")
        profile["links"]["bilibili"] = "https://space.bilibili.com/12345"
        saved = self.save(profile, png_bytes())
        reopened = AppSettingsStore(self.directory)
        self.assertEqual(reopened.load(), saved)
        self.assertEqual(saved["profile"]["name"], " 隔离测试作者 ")
        self.assertEqual(reopened.avatar_path(saved).read_bytes(), png_bytes())
        self.assertEqual(len(list(self.directory.glob("*.png"))), 1)

    def test_replace_avatar_commits_one_copy_and_default_removes_managed_only(self):
        self.save(avatar=png_bytes())
        source = self.directory / "原始图片.png"
        source.write_bytes(b"untouched-user-source")
        old = self.store.avatar_path(self.store.load())
        saved = self.save(avatar=png_bytes(color=(128, 24, 40, 255)))
        self.assertNotEqual(old.name, saved["profile"]["avatar_file"])
        self.assertFalse(old.exists())
        self.assertEqual(len(list(self.directory.glob("profile-avatar-*.png"))), 1)
        self.save(avatar=b"")
        self.assertFalse(list(self.directory.glob("profile-avatar-*.png")))
        self.assertEqual(source.read_bytes(), b"untouched-user-source")

    def test_json_failure_preserves_old_json_avatar_and_draft(self):
        saved = self.save(avatar=png_bytes())
        old_json = self.store.path.read_bytes()
        old_avatar = self.store.avatar_path(saved)
        draft = copy.deepcopy(saved["profile"])
        draft["name"] = "失败后仍保留草稿"
        with patch.object(app_settings, "write_json", side_effect=PermissionError("test denied")):
            with self.assertRaisesRegex(AppSettingsError, "原资料与头像保持不变"):
                self.store.save(draft, png_bytes(color=(1, 2, 3, 255)), expected_revision=saved["revision"])
        self.assertEqual(self.store.path.read_bytes(), old_json)
        self.assertEqual(old_avatar.read_bytes(), png_bytes())
        self.assertEqual(draft["name"], "失败后仍保留草稿")
        self.assertEqual(list(self.directory.glob("profile-avatar-*.png")), [old_avatar])

    def test_avatar_write_failure_preserves_old_json(self):
        self.save(avatar=png_bytes())
        original = self.store.path.read_bytes()
        with patch.object(app_settings, "_write_avatar", side_effect=PermissionError("test denied")):
            with self.assertRaisesRegex(AppSettingsError, "头像保存失败"):
                self.save(avatar=png_bytes(color=(1, 2, 3, 255)))
        self.assertEqual(self.store.path.read_bytes(), original)

    def test_no_avatar_argument_preserves_current_and_requires_explicit_default(self):
        saved = self.save(avatar=png_bytes())
        draft = copy.deepcopy(saved["profile"])
        draft["avatar_file"] = ""
        saved = self.save(draft)
        self.assertTrue(saved["profile"]["avatar_file"])
        path = self.store.avatar_path(saved)
        path.unlink()
        loaded = self.store.load()
        self.assertEqual(loaded["profile"]["avatar_file"], path.name)
        with self.assertRaisesRegex(AppSettingsError, "更换头像或恢复默认"):
            self.save()
        saved = self.save(avatar=b"")
        self.assertEqual(saved["profile"]["avatar_file"], "")

    def test_damaged_avatar_not_silently_kept(self):
        saved = self.save(avatar=png_bytes())
        self.store.avatar_path(saved).write_bytes(b"bad image")
        with self.assertRaises(AppSettingsError):
            self.save()
        self.assertEqual(self.store.load(), saved)

    def test_five_contact_fields_roundtrip_plain_text_verbatim(self):
        values = ("www.example.com", "  12345678  ", "+86 138 0000 0000", "@测试账号",
                  "javascript:alert(1)", "C:\\测试资料\\联系方式.txt", "file:///C:/profile",
                  "https:///missing", "第一行\n第二行", "  ")
        for value in values:
            with self.subTest(value=value):
                profile = profile_defaults()
                profile["name"] = "  用户昵称  "
                profile["bio"] = "  简短说明\n逐字保留  "
                profile["links"] = {key: value for key in LINK_KEYS}
                self.assertEqual(validate_profile(profile), {})
                saved = self.save(profile)
                self.assertEqual(saved["profile"], profile)
                self.assertEqual(AppSettingsStore(self.directory).load()["profile"], profile)

    def test_empty_whitespace_and_valid_http_text_remain_unmodified(self):
        profile = profile_defaults()
        for value in ("", "https://example.com/a?b=1#c", "HTTP://localhost:8080", "https://例子.测试/个人", "http://[::1]/"):
            with self.subTest(value=value):
                profile["links"]["wtlive"] = value
                self.assertEqual(validate_profile(profile), {})
        profile["name"] = "   "
        self.assertEqual(normalize_profile(profile)["name"], "   ")
        saved = self.save(profile)
        self.assertEqual(saved["profile"]["name"], "   ")
        self.assertNotIn("创作者", self.store.path.read_text(encoding="utf-8"))

    def test_contact_text_type_and_length_errors_do_not_write(self):
        for value in (None, 12345678, ["text"], "x" * 2049):
            with self.subTest(value_type=type(value).__name__):
                profile = profile_defaults()
                profile["links"]["contact"] = value
                self.assertIn("links.contact", validate_profile(profile))
                with self.assertRaises(AppSettingsError):
                    self.store.save(profile, expected_revision=0)
        self.assertFalse(self.store.path.exists())

    def test_bad_name_and_avatar_paths_rejected(self):
        for value in ("../external.png", "C:\\private.png", "a/b.png", "profile-avatar-not-valid.png"):
            profile = profile_defaults()
            profile["avatar_file"] = value
            self.assertIn("avatar_file", validate_profile(profile))
            with self.assertRaises(AppSettingsError):
                self.store.save(profile, expected_revision=0)
        profile = profile_defaults()
        profile["name"] = "bad\x00name"
        self.assertIn("name", validate_profile(profile))

    def test_bad_png_rejected_without_modifying_previous_data(self):
        self.save(avatar=png_bytes())
        original = self.store.path.read_bytes()
        corrupt = bytearray(png_bytes())
        corrupt[-6] ^= 1
        for value in (b"not png", png_bytes(size=16), bytes(corrupt), png_bytes()[:-3]):
            with self.subTest(size=len(value)):
                with self.assertRaises(AppSettingsError):
                    self.save(avatar=value)
                self.assertEqual(self.store.path.read_bytes(), original)

    def test_revision_and_same_revision_external_change_conflicts(self):
        initial = self.save()
        other = AppSettingsStore(self.directory)
        other.load()
        changed = copy.deepcopy(initial["profile"])
        changed["name"] = "第二窗口"
        self.store.save(changed, expected_revision=initial["revision"])
        with self.assertRaises(AppSettingsConflict):
            other.save(initial["profile"], expected_revision=initial["revision"])
        loaded = self.store.load()
        raw = json.loads(self.store.path.read_text(encoding="utf-8"))
        raw["profile"]["bio"] = "外部修改但未增加修订"
        self.store.path.write_text(json.dumps(raw), encoding="utf-8")
        with self.assertRaises(AppSettingsConflict):
            self.store.save(loaded["profile"], expected_revision=loaded["revision"])

    def test_corrupt_or_future_settings_are_not_overwritten(self):
        self.directory.mkdir()
        for contents in (b"broken json", b'{"schema_version": 2, "profile": {}}',
                         b'{"schema_version": true, "revision": 0, "profile": {}}',
                         b'{"schema_version": 1, "revision": true, "profile": {}}'):
            with self.subTest(contents=contents):
                self.store.path.write_bytes(contents)
                with self.assertRaises(AppSettingsError):
                    self.store.load()
                with self.assertRaises(AppSettingsError):
                    self.store.save(profile_defaults(), expected_revision=0)
                self.assertEqual(self.store.path.read_bytes(), contents)

    def test_unknown_top_level_fields_are_preserved(self):
        self.save()
        data = json.loads(self.store.path.read_text(encoding="utf-8"))
        data["other_settings"] = {"keep": True}
        self.store.path.write_text(json.dumps(data), encoding="utf-8")
        current = self.store.load()
        saved = self.store.save(current["profile"], expected_revision=current["revision"])
        self.assertEqual(saved["other_settings"], {"keep": True})

    def test_interrupted_unreferenced_managed_image_cleaned_after_success(self):
        current = self.save(avatar=png_bytes())
        orphan = self.directory / ("profile-avatar-" + "f" * 32 + ".png")
        orphan.write_bytes(png_bytes())
        self.assertTrue(orphan.exists())
        # Read is deliberately passive: it never cleans files.
        self.store.load()
        self.assertTrue(orphan.exists())
        self.save()
        self.assertFalse(orphan.exists())
        self.assertTrue(self.store.avatar_path(current).exists())

    def test_cleanup_failure_warns_after_commit_and_next_save_retries(self):
        previous = self.save(avatar=png_bytes())
        old_avatar = self.store.avatar_path(previous)
        draft = copy.deepcopy(previous["profile"])
        draft["name"] = "新资料已提交"
        original_unlink = Path.unlink
        attempts = []

        def occupied(path, *args, **kwargs):
            if path == old_avatar:
                attempts.append(path)
                error = PermissionError("simulated file in use")
                error.winerror = 32
                raise error
            return original_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", new=occupied), patch("voicepack_backend.storage.time.sleep"):
            saved = self.store.save(draft, png_bytes(color=(1, 2, 3, 255)),
                                    expected_revision=previous["revision"])
        self.assertEqual(saved["profile"]["name"], "新资料已提交")
        self.assertEqual(AppSettingsStore(self.directory).load(), saved)
        self.assertTrue(old_avatar.exists())
        self.assertEqual(len(attempts), 6)
        self.assertEqual(self.store.last_warning, "资料已保存，旧头像清理未完成，下次保存重试。")
        self.assertNotIn("last_warning", self.store.path.read_text(encoding="utf-8"))
        self.save()
        self.assertFalse(old_avatar.exists())
        self.assertEqual(self.store.last_warning, "")
        self.assertEqual(len(list(self.directory.glob("profile-avatar-*.png"))), 1)


class AppSettingsLegacyCopyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.legacy = AppSettingsStore(root / "旧 AppData 资料")
        self.target = AppSettingsStore(root / "程序目录" / "user_data",
                                       legacy_directory=self.legacy.directory)

    def create_legacy(self, avatar=True):
        profile = profile_defaults()
        profile.update(name="  旧资料昵称  ", bio="原样保留说明")
        profile["links"]["fans"] = "测试群号 123456"
        return self.legacy.save(profile, png_bytes() if avatar else None, expected_revision=0)

    def test_copy_only_json_and_its_avatar_preserving_source_and_raw_json(self):
        expected = self.create_legacy()
        unrelated = self.legacy.directory / "其他私人文件.txt"
        unrelated.write_bytes(b"not part of profile")
        original = {p.name: p.read_bytes() for p in self.legacy.directory.iterdir()}
        self.assertEqual(self.target.load(), expected)
        self.assertEqual(self.target.path.read_bytes(), original["app_settings.json"])
        self.assertEqual(self.target.avatar_path(expected).read_bytes(), png_bytes())
        self.assertEqual({p.name: p.read_bytes() for p in self.legacy.directory.iterdir()}, original)
        self.assertEqual(set(p.name for p in self.target.directory.iterdir()),
                         {"app_settings.json", expected["profile"]["avatar_file"],
                          app_settings._SETTINGS_LOCK_NAME})
        self.assertFalse(unrelated.samefile(self.target.path))

    def test_after_copy_existing_target_does_not_read_legacy_again(self):
        expected = self.create_legacy()
        self.target.load()
        self.legacy.path.write_bytes(b"now invalid, must not be consulted")
        original_read = Path.read_bytes

        def no_old_reads(path):
            if path.parent == self.legacy.directory:
                raise AssertionError("legacy must not be read after first copy")
            return original_read(path)

        with patch.object(Path, "read_bytes", new=no_old_reads):
            self.assertEqual(self.target.load(), expected)
            reopened = AppSettingsStore(self.target.directory, legacy_directory=self.legacy.directory)
            self.assertEqual(reopened.load(), expected)

    def test_existing_target_wins_and_invalid_target_is_not_replaced(self):
        self.create_legacy()
        existing = AppSettingsStore(self.target.directory)
        profile = profile_defaults()
        profile["name"] = "新位置已有资料"
        wanted = existing.save(profile, expected_revision=0)
        before = existing.path.read_bytes()
        self.assertEqual(self.target.load(), wanted)
        self.assertEqual(existing.path.read_bytes(), before)
        existing.path.write_bytes(b"broken target")
        with self.assertRaises(AppSettingsError):
            self.target.load()
        self.assertEqual(existing.path.read_bytes(), b"broken target")

    def test_absent_legacy_is_read_only_default(self):
        self.assertEqual(self.target.load()["revision"], 0)
        self.assertFalse(self.legacy.directory.exists())
        self.assertFalse(self.target.directory.exists())

    def test_legacy_without_avatar_copies_json_only(self):
        expected = self.create_legacy(avatar=False)
        self.assertEqual(self.target.load(), expected)
        self.assertEqual(set(self.target.directory.iterdir()),
                         {self.target.path, self.target.directory / app_settings._SETTINGS_LOCK_NAME})
        self.assertEqual(self.target.path.read_bytes(), self.legacy.path.read_bytes())

    def test_invalid_legacy_json_does_not_create_blank_target(self):
        self.legacy.directory.mkdir(parents=True)
        for raw in (b"broken JSON", b'{"schema_version":2,"profile":{}}',
                    b'{"schema_version":1,"profile":{"avatar_file":"../outside.png"}}'):
            with self.subTest(raw=raw):
                self.legacy.path.write_bytes(raw)
                with self.assertRaisesRegex(AppSettingsError, "旧个人资料复制失败"):
                    self.target.load()
                self.assertEqual(self.legacy.path.read_bytes(), raw)
                self.assertFalse(self.target.path.exists())

    def test_missing_or_damaged_legacy_avatar_does_not_copy_json(self):
        expected = self.create_legacy()
        avatar = self.legacy.avatar_path(expected)
        original_json = self.legacy.path.read_bytes()
        avatar.unlink()
        with self.assertRaisesRegex(AppSettingsError, "旧个人资料复制失败"):
            self.target.load()
        self.assertFalse(self.target.path.exists())
        avatar.write_bytes(b"damaged PNG")
        with self.assertRaisesRegex(AppSettingsError, "旧个人资料复制失败"):
            self.target.load()
        self.assertFalse(self.target.path.exists())
        self.assertEqual(self.legacy.path.read_bytes(), original_json)
        self.assertEqual(avatar.read_bytes(), b"damaged PNG")

    def test_legacy_read_failure_does_not_copy_json(self):
        self.create_legacy()
        original_read = Path.read_bytes

        def fail_old_read(path):
            if path == self.legacy.path:
                raise PermissionError("simulated source unreadable")
            return original_read(path)

        with patch.object(Path, "read_bytes", new=fail_old_read):
            with self.assertRaisesRegex(AppSettingsError, "旧个人资料复制失败"):
                self.target.load()
        self.assertFalse(self.target.path.exists())

    def test_copy_write_failure_preserves_old_and_retries_no_clobber(self):
        expected = self.create_legacy()
        old_json = self.legacy.path.read_bytes()
        old_avatar = self.legacy.avatar_path(expected).read_bytes()
        operation = "rename" if app_settings.os.name == "nt" else "link"
        original_publish = getattr(app_settings.os, operation)

        def fail_json_publish(source, destination):
            if Path(destination) == self.target.path:
                raise PermissionError("simulated target denied")
            return original_publish(source, destination)

        with patch.object(app_settings.os, operation, side_effect=fail_json_publish):
            with self.assertRaisesRegex(AppSettingsError, "旧个人资料复制失败"):
                self.target.load()
        self.assertFalse(self.target.path.exists())
        self.assertEqual(self.legacy.path.read_bytes(), old_json)
        self.assertEqual(self.legacy.avatar_path(expected).read_bytes(), old_avatar)
        # The verified image from an interrupted initial copy is safe to reuse.
        self.assertEqual(self.target.load(), expected)
        self.assertEqual(self.target.path.read_bytes(), old_json)
        self.assertEqual(len(list(self.target.directory.glob("profile-avatar-*.png"))), 1)

    def test_concurrent_target_json_is_never_overwritten(self):
        self.create_legacy()
        winner = {"schema_version": 1, "revision": 7, "profile": profile_defaults()}
        winner["profile"]["name"] = "并发写入的正确资料"
        winner_raw = json.dumps(winner, ensure_ascii=False).encode("utf-8")
        operation = "rename" if app_settings.os.name == "nt" else "link"
        original_publish = getattr(app_settings.os, operation)

        def concurrent_publish(source, destination):
            if Path(destination) == self.target.path:
                self.target.path.write_bytes(winner_raw)
            return original_publish(source, destination)

        with patch.object(app_settings.os, operation, side_effect=concurrent_publish):
            loaded = self.target.load()
        self.assertEqual(loaded, dict(winner, general=general_defaults(), ui_language='zh_CN', training_presets={}))
        self.assertEqual(self.target.path.read_bytes(), winner_raw)

    def test_existing_different_avatar_is_not_overwritten(self):
        expected = self.create_legacy()
        self.target.directory.mkdir(parents=True)
        occupied = self.target.directory / expected["profile"]["avatar_file"]
        occupied.write_bytes(b"existing target bytes")
        with self.assertRaisesRegex(AppSettingsError, "同名头像"):
            self.target.load()
        self.assertEqual(occupied.read_bytes(), b"existing target bytes")
        self.assertFalse(self.target.path.exists())


class AppSettingsGeneralTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.paths = ApplicationPaths(self.root / "程序 中文目录")
        self.paths_patch = patch.object(app_settings, "get_app_paths", return_value=self.paths)
        self.paths_patch.start()
        self.addCleanup(self.paths_patch.stop)
        self.store = AppSettingsStore(self.paths.data_dir)
        self.parent = self.root / "项目 中文与 spaces"

    def test_default_path_is_application_relative_and_read_is_passive(self):
        document = self.store.load()
        self.assertEqual(document["general"], general_defaults())
        self.assertEqual(self.store.default_project_parent(document), self.paths.projects_dir)
        self.assertEqual(self.store.default_project_parent(), self.paths.projects_dir)
        self.assertFalse(self.paths.data_dir.exists())

    def test_profile_only_document_gains_default_without_rewrite(self):
        self.paths.data_dir.mkdir(parents=True)
        legacy = {"schema_version": 1, "revision": 4, "profile": profile_defaults()}
        raw = json.dumps(legacy, ensure_ascii=False).encode("utf-8")
        self.store.path.write_bytes(raw)
        loaded = self.store.load()
        self.assertEqual(loaded["general"], general_defaults())
        self.assertEqual(self.store.default_project_parent(loaded), self.paths.projects_dir)
        self.assertEqual(self.store.path.read_bytes(), raw)

    def test_new_parent_is_created_and_survives_new_store(self):
        document = self.store.load()
        saved = self.store.save_general({"project_parent": str(self.parent)},
                                        expected_revision=document["revision"])
        self.assertTrue(self.parent.is_dir())
        self.assertEqual(list(self.parent.iterdir()), [])
        reopened = AppSettingsStore(self.paths.data_dir)
        self.assertEqual(reopened.load(), saved)
        self.assertEqual(reopened.default_project_parent(), self.parent)
        self.assertEqual(saved["revision"], 1)

    def test_profile_general_and_unknown_top_level_fields_are_preserved(self):
        profile = profile_defaults()
        profile["name"] = "虚构测试用户"
        saved = self.store.save(profile, png_bytes(), expected_revision=0)
        raw = dict(saved, future_setting={"preserve": True})
        self.store.path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        loaded = self.store.load()
        saved = self.store.save_general({"project_parent": str(self.parent)},
                                        expected_revision=loaded["revision"])
        self.assertEqual(saved["profile"], loaded["profile"])
        self.assertEqual(self.store.avatar_path(saved).read_bytes(), png_bytes())
        self.assertEqual(saved["future_setting"], {"preserve": True})
        profile = dict(saved["profile"], name="另一个虚构名称")
        again = self.store.save(profile, expected_revision=saved["revision"])
        self.assertEqual(again["general"], saved["general"])
        self.assertEqual(again["future_setting"], {"preserve": True})
        self.assertEqual(AppSettingsStore(self.paths.data_dir).default_project_parent(), self.parent)

    def test_invalid_parent_does_not_create_or_write_settings(self):
        for value in (None, 1, ["path"], "relative/path", "..", ".", "C:relative",
                      "path\nnewline", "path\ttab", "path\x00null", "path\x7fdel"):
            with self.subTest(value=value):
                with self.assertRaises(AppSettingsError):
                    normalize_general({"project_parent": value})
                with self.assertRaises(AppSettingsError):
                    self.store.save_general({"project_parent": value}, expected_revision=0)
                self.assertFalse(self.store.path.exists())
        with self.assertRaises(AppSettingsError):
            normalize_general([])

    def test_file_instead_of_parent_rejected_and_old_setting_unchanged(self):
        saved = self.store.save_general({"project_parent": str(self.parent)}, expected_revision=0)
        original = self.store.path.read_bytes()
        invalid = self.root / "not a directory"
        invalid.write_bytes(b"user content")
        with self.assertRaisesRegex(AppSettingsError, "原设置保持不变"):
            self.store.save_general({"project_parent": str(invalid)}, expected_revision=saved["revision"])
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(invalid.read_bytes(), b"user content")

    def test_unwritable_parent_reports_failure_without_fallback(self):
        saved = self.store.save_general({"project_parent": str(self.parent)}, expected_revision=0)
        original = self.store.path.read_bytes()
        target = self.root / "denied target"
        with patch.object(self.paths, "ensure_directory", side_effect=PermissionError("simulated denied")) as probe:
            with self.assertRaisesRegex(AppSettingsError, "默认项目保存位置不可用"):
                self.store.save_general({"project_parent": str(target)}, expected_revision=saved["revision"])
        probe.assert_called_once_with(target)
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertFalse(target.exists())
        self.assertFalse(self.paths.projects_dir.exists())

    def test_json_failure_preserves_old_profile_and_general(self):
        saved = self.store.save(profile_defaults(), png_bytes(), expected_revision=0)
        original = self.store.path.read_bytes()
        old_avatar = self.store.avatar_path(saved).read_bytes()
        with patch.object(app_settings, "write_json", side_effect=PermissionError("simulated JSON denied")):
            with self.assertRaisesRegex(AppSettingsError, "保存失败"):
                self.store.save_general({"project_parent": str(self.parent)}, expected_revision=saved["revision"])
        self.assertEqual(self.store.path.read_bytes(), original)
        self.assertEqual(self.store.avatar_path(saved).read_bytes(), old_avatar)
        self.assertEqual(self.store.load(), saved)

    def test_general_respects_shared_revision_and_external_change_conflicts(self):
        saved = self.store.save_general({"project_parent": str(self.parent)}, expected_revision=0)
        other = AppSettingsStore(self.paths.data_dir)
        other.load()
        profile = dict(saved["profile"], name="其他窗口已保存")
        self.store.save(profile, expected_revision=saved["revision"])
        with self.assertRaises(AppSettingsConflict):
            other.save_general(general_defaults(), expected_revision=saved["revision"])
        loaded = self.store.load()
        data = dict(loaded, external_setting="changed without revision")
        self.store.path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(AppSettingsConflict):
            self.store.save_general(general_defaults(), expected_revision=loaded["revision"])

    def test_reset_default_only_creates_future_parent_and_preserves_existing_project(self):
        existing = self.root / "已有项目"
        existing.mkdir()
        marker = existing / "project.json"
        marker.write_bytes(b"existing project must not change")
        saved = self.store.save_general({"project_parent": str(existing)}, expected_revision=0)
        result = self.store.save_general(general_defaults(), expected_revision=saved["revision"])
        self.assertEqual(result["general"], general_defaults())
        self.assertEqual(self.store.default_project_parent(), self.paths.projects_dir)
        self.assertTrue(self.paths.projects_dir.is_dir())
        self.assertEqual(marker.read_bytes(), b"existing project must not change")
        self.assertEqual(list(existing.iterdir()), [marker])


if __name__ == "__main__":
    unittest.main()
