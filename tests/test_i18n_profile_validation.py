"""Known profile errors localize without translating profile or log contents."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from voicepack_backend import ui_i18n
from voicepack_backend.app_settings import (
    AppSettingsError, AppSettingsStore, normalize_profile, profile_defaults,
    validate_profile,
)


CASES = (
    ("name", [], "昵称必须为文字。", "Display name must be text.", "表示名には文字列を入力してください。"),
    ("name", "x" * 81, "昵称最多80个字符。", "Display name must not exceed 80 characters.", "表示名は80文字以内で入力してください。"),
    ("name", "bad\x00name", "昵称含有无效控制字符。", "Display name contains invalid control characters.", "表示名に無効な制御文字が含まれています。"),
    ("bio", None, "简短说明必须为文字。", "Bio must be text.", "自己紹介には文字列を入力してください。"),
    ("bio", "x" * 241, "简短说明最多240个字符。", "Bio must not exceed 240 characters.", "自己紹介は240文字以内で入力してください。"),
    ("bio", "bad\x1bbio", "简短说明含有无效控制字符。", "Bio contains invalid control characters.", "自己紹介に無効な制御文字が含まれています。"),
)


class ProfileValidationI18nTests(unittest.TestCase):
    def setUp(self):
        self.language = ui_i18n.current_ui_language()
        self.addCleanup(ui_i18n.set_ui_language, self.language)
        temporary = tempfile.TemporaryDirectory(prefix="profile_error_i18n_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_six_canonical_errors_localize_as_complete_sentences(self):
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            for field, value, canonical, english, japanese in CASES:
                with self.subTest(language=language, field=field, error=canonical):
                    profile = profile_defaults()
                    profile[field] = copy.deepcopy(value)
                    original = copy.deepcopy(profile)
                    errors = validate_profile(profile)
                    self.assertEqual(errors, {field: canonical})
                    expected = {"zh_CN": canonical, "en": english, "ja": japanese}[language]
                    self.assertEqual(ui_i18n.localize_message(errors[field]), expected)
                    # Validation and persisted diagnostics do not depend on UI language.
                    with self.assertRaisesRegex(AppSettingsError, canonical):
                        normalize_profile(profile)
                    self.assertEqual(profile, original)

    def test_limits_and_control_character_rules_are_unchanged(self):
        profile = profile_defaults()
        profile.update(name="名" * 80, bio="説" * 240)
        self.assertEqual(validate_profile(profile), {})
        for field, limit in (("name", 80), ("bio", 240)):
            with self.subTest(field=field):
                current = copy.deepcopy(profile)
                current[field] = "x" * (limit + 1)
                self.assertIn(field, validate_profile(current))
                current[field] = "  first\nsecond\rthird\tlast  "
                self.assertEqual(normalize_profile(current)[field], current[field])
                current[field] = "first\x1fsecond"
                self.assertIn(field, validate_profile(current))

    def test_actual_save_failure_preserves_json_and_renders_the_known_error(self):
        store = AppSettingsStore(self.root / "isolated settings")
        profile = profile_defaults()
        profile.update(name="Existing user name", bio="Unchanged profile")
        saved = store.save(profile, expected_revision=0)
        original_bytes = store.path.read_bytes()
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            for field, value, canonical, english, japanese in CASES:
                with self.subTest(language=language, field=field, error=canonical):
                    draft = copy.deepcopy(saved["profile"])
                    draft[field] = copy.deepcopy(value)
                    original_draft = copy.deepcopy(draft)
                    with self.assertRaises(AppSettingsError) as caught:
                        store.save(draft, expected_revision=saved["revision"])
                    self.assertEqual(str(caught.exception), canonical)
                    self.assertEqual(ui_i18n.localize_message(str(caught.exception)),
                                     {"zh_CN": canonical, "en": english, "ja": japanese}[language])
                    self.assertEqual(store.path.read_bytes(), original_bytes)
                    self.assertEqual(draft, original_draft)

    def test_valid_user_text_that_resembles_messages_roundtrips_verbatim(self):
        for language in ui_i18n.UI_LANGUAGES:
            ui_i18n.set_ui_language(language)
            store = AppSettingsStore(self.root / language)
            profile = profile_defaults()
            profile.update(name="昵称必须为文字。", bio="简短说明含有无效控制字符。")
            profile["links"].update(contact="用户自定义字段必须为文字。", fans="@例 123456")
            before = copy.deepcopy(profile)
            saved = store.save(profile, expected_revision=0)
            raw = json.loads(store.path.read_text(encoding="utf-8"))
            self.assertEqual(raw["profile"], before)
            self.assertEqual(AppSettingsStore(store.directory).load()["profile"], before)
            self.assertEqual(saved["profile"], before)
            self.assertEqual(profile, before)

    def test_retired_generic_field_templates_do_not_rewrite_unknown_text(self):
        samples = (
            "用户自定义字段必须为文字。",
            "用户自定义字段最多17个字符。",
            "用户自定义字段含有无效控制字符。",
            "third-party log: 昵称必须为文字。 / keep this raw",
        )
        for language in ("en", "ja"):
            ui_i18n.set_ui_language(language)
            for sample in samples:
                self.assertEqual(ui_i18n.localize_message(sample), sample)
