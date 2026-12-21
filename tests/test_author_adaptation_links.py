"""Shared author-link validation; isolated records, no external services."""
import tempfile
import unittest
from pathlib import Path

from voicepack_backend.author_adaptation import (
    AuthorAdaptationError, AuthorAdaptationStore, HTTP_LINK_FIELDS, LINK_FIELDS,
    validate_info, validate_link_field,
)
from voicepack_backend.storage import write_json


class AuthorLinkValidationTests(unittest.TestCase):
    def test_only_three_main_fields_require_complete_http_urls(self):
        self.assertEqual(
            {"link_bilibili", "link_wtlive", "link_liker"}, set(HTTP_LINK_FIELDS))
        for key in HTTP_LINK_FIELDS:
            for value in ("", "https://example.test/u/1", "http://127.0.0.1:8080/path",
                          "https://[::1]/", "  HTTPS://example.test/path  "):
                with self.subTest(key=key, value=value):
                    self.assertEqual(value.strip(), validate_link_field(key, value))
                    self.assertEqual(value.strip(), validate_info({"title": "作品", key: value})[key])

    def test_invalid_http_inputs_report_domain_error(self):
        invalid = ("example.test/user", "12345678", "javascript:alert(1)",
                   "file:///C:/example", "https:///path", "https://", "https://[broken",
                   "https://example.test:bad/path", "https://example.test:70000/",
                   "https://exa mple.test", "https://example.test/line\nbreak",
                   "https://example.test/\tvalue", "https://example.test\\@evil.test")
        for key in HTTP_LINK_FIELDS:
            for value in invalid:
                with self.subTest(key=key, value=value):
                    with self.assertRaises(AuthorAdaptationError):
                        validate_link_field(key, value)
                    with self.assertRaises(AuthorAdaptationError):
                        validate_info({"title": "作品", key: value})

    def test_contact_and_other_main_fields_preserve_plain_text(self):
        values = ("12345678", "QQ群 12345678", "user@example.test", "example.test/user",
                  "  联系我：虚构账号  ", '<b>display only</b><script>alert("fixture")</script>',
                  "C:\\not-a-link\\fixture", "javascript:display-only")
        for key in set(LINK_FIELDS) - set(HTTP_LINK_FIELDS):
            for value in values:
                with self.subTest(key=key, value=value):
                    self.assertEqual(value, validate_link_field(key, value))
                    self.assertEqual(value, validate_info({"title": "作品", key: value})[key])

    def test_plain_text_retains_existing_type_size_and_nul_checks(self):
        for key in ("link_feedback", "link_qq_group", "link_video"):
            for value in (None, 123, "bad\x00text", "x" * 4097):
                with self.subTest(key=key, value_type=type(value).__name__):
                    with self.assertRaises(AuthorAdaptationError):
                        validate_link_field(key, value)

    def test_related_work_links_keep_existing_validation(self):
        for value in ("example.test/work", "12345678", "javascript:alert(1)"):
            with self.subTest(value=value), self.assertRaises(AuthorAdaptationError):
                validate_info({"title": "作品", "related_voicepacks": [
                    {"id": "related-test", "name": "关联", "link": value}]})

    def test_save_reopen_draft_and_preview_share_contact_rules(self):
        with tempfile.TemporaryDirectory(prefix="链接 校验 ") as directory:
            project = Path(directory) / "隔离 项目"
            project.mkdir()
            write_json(project / "project.json", {
                "schema_version": 2, "layout_version": 2, "project_id": "link-test",
                "name": "虚构资料", "category": "air", "speakers": [],
            })
            store = AuthorAdaptationStore(project)
            doc = store.load()
            info = {"title": "虚构作品", "link_bilibili": "https://example.test/b",
                    "link_wtlive": "https://example.test/w", "link_liker": "http://example.test/l",
                    "link_video": "video account", "link_qq_group": "  QQ群 12345678  ",
                    "link_feedback": '<b>contact</b> 虚构账号'}
            preview = store.preview(info)
            self.assertEqual(info["link_qq_group"], preview["info"]["link_qq_group"])
            saved = store.save(info, {}, doc["revision"])
            reopened = AuthorAdaptationStore(project).load()
            for key in LINK_FIELDS:
                self.assertEqual(info[key], reopened["info"][key])
            info["link_feedback"] = "next fixture contact"
            store.save_draft(info, saved["revision"])
            self.assertEqual(info["link_feedback"], store.load()["draft"]["info"]["link_feedback"])


if __name__ == "__main__":
    unittest.main()
