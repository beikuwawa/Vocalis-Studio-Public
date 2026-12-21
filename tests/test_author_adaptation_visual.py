"""Bounded presentation contracts, without launching WebEngine or a model.

Static checks constrain the local card and data-only bridge. Native layout
checks use the same small Qt preview/player substitutes as the window tests.
No real profile, project, package or browser storage is opened.
"""
import ast
import json
import os
import re
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "voicepack_ui/assets/author_adaptation"
INFO_FIELDS = ("title", "author", "version", "date", "note", "full_desc", "version_note",
    "link_bilibili", "link_qq_group", "link_wtlive", "link_liker", "link_feedback", "link_video",
    "tags", "language", "preview_use_random_bank", "preview_audio_files", "related_voicepacks")
FORM_FIELDS = {"title", "author", "version", "date", "note", "full_desc", "version_note",
    "link_video", "link_wtlive", "link_bilibili", "link_liker", "link_qq_group", "link_feedback"}
DISPATCH = {
    "author_adaptation_load": set(), "author_adaptation_profile": set(),
    "author_adaptation_preview": {"info", "media_inputs"},
    "author_adaptation_draft": {"info", "media_inputs", "expected_revision"},
    "author_adaptation_discard_draft": {"expected_revision"},
    "author_adaptation_save": {"info", "media_inputs", "expected_revision", "_next_page"},
    "author_adaptation_check": {"bank_files", "output_path", "mode", "info_bank", "cover_bank"},
    "author_adaptation_build": {"plan", "overwrite_confirmed"},
}


class _CardHtml(HTMLParser):
    def __init__(self, source):
        super().__init__()
        self.ids, self.scripts, self.buttons, self.csp = [], [], {}, ""
        self.bad_attributes, self.active_tags = [], []
        self.feed(source)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "script":
            self.scripts.append(attrs.get("src", ""))
        if tag == "button":
            self.buttons[attrs.get("id")] = attrs.get("type")
        if tag == "meta" and attrs.get("http-equiv", "").lower() == "content-security-policy":
            self.csp = attrs.get("content", "")
        if tag in ("iframe", "object", "embed", "form", "foreignobject"):
            self.active_tags.append(tag)
        for key, value in attributes:
            if key.lower().startswith("on") or key.lower() in ("href", "xlink:href") and tag != "link":
                self.bad_attributes.append((tag, key, value))


def _css_block(css, selector):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    match = re.search(r"(?:^|\})\s*" + re.escape(selector) + r"\s*\{([^}]+)\}", css)
    if not match:
        raise AssertionError("Missing style block: " + selector)
    return {key.strip(): value.strip() for key, value in
            re.findall(r"([\w-]+)\s*:\s*([^;]+)", match.group(1))}


class AuthorCardVisualContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (ASSETS / "index.html").read_text("utf-8")
        cls.css = (ASSETS / "card.css").read_text("utf-8")
        cls.js = (ASSETS / "card.js").read_text("utf-8")

    def test_card_and_cover_use_one_proportional_design_canvas(self):
        card = _css_block(self.css, ".work-card")
        cover = _css_block(self.css, ".cover")
        width = float(card["width"].removesuffix("px"))
        height = float(card["height"].removesuffix("px"))
        self.assertGreater(width, 0)
        self.assertGreater(height, 0)
        self.assertAlmostEqual(width / height, 2.3, delta=.005)
        self.assertAlmostEqual(float(cover["width"].removesuffix("px")) / height, 5 / 8, delta=.01)
        self.assertEqual(cover["width"], cover["min-width"])
        self.assertEqual("100%", cover["height"])
        self.assertEqual("top left", card["transform-origin"])
        self.assertEqual("hidden", card["overflow"])

    def test_resize_scales_the_whole_card_without_transform_animation(self):
        self.assertRegex(self.js, r"box\.clientWidth\s*/\s*lastCanvasWidth")
        self.assertRegex(self.js, r'\.style\.transform\s*=\s*"scale\("\s*\+\s*scale\s*\+\s*"\)"')
        self.assertRegex(self.js, r"lastCanvasHeight\s*\*\s*scale")
        self.assertNotRegex(self.js, r"scale[XY]\s*\(")
        self.assertNotIn("transition", _css_block(self.css, ".work-card"))
        self.assertIn("prefers-reduced-motion: reduce", self.css)
        self.assertIn("object-fit: cover", self.css)

    def test_all_card_fields_and_inert_actions_survive_markup_changes(self):
        html = _CardHtml(self.html)
        required = {"preview", "preview-label", "viewport", "work-card", "cover", "cover-empty",
            "title", "version", "author", "size", "languages", "modules", "date", "description",
            "video", "wtlive", "bilibili", "load", "preview-help"}
        self.assertTrue(required <= set(html.ids))
        self.assertEqual(len(html.ids), len(set(html.ids)))
        self.assertEqual({key: "button" for key in ("video", "wtlive", "bilibili", "load")}, html.buttons)
        self.assertEqual([], html.bad_attributes)
        self.assertEqual([], html.active_tags)
        self.assertIn("<svg", self.html)
        self.assertIn('id="video-label"', self.html)
        self.assertIn('id="load-label"', self.html)

    def test_local_data_only_browser_boundary_is_preserved(self):
        html = _CardHtml(self.html)
        self.assertEqual(["qrc:///qtwebchannel/qwebchannel.js", "card.js"], html.scripts)
        for directive in ("default-src 'none'", "connect-src 'none'", "img-src data:",
                          "object-src 'none'", "base-uri 'none'", "form-action 'none'"):
            self.assertIn(directive, html.csp)
        self.assertNotRegex(self.js, r"\b(?:fetch|XMLHttpRequest|WebSocket)\b|window\.open|pywebview|\.innerHTML")
        self.assertEqual({"labels", "info", "size_str", "cover_data_url"},
                         set(re.findall(r"\bdata\.([A-Za-z_]\w*)", self.js)))
        self.assertEqual({"title", "version", "author", "language", "date", "note", "tags"},
                         set(re.findall(r"\binfo\.([A-Za-z_]\w*)", self.js)))

    def test_message_bridge_signature_and_dispatch_payload_contract_are_unchanged(self):
        self.assertRegex(self.js, r"const\s+bridge\s*=\s*channel\.objects\.preview\s*;\s*bridge\.changed\.connect\(render\)\s*;\s*bridge\.snapshot\(render\)")
        self.assertRegex(self.js, r"window\.renderAuthorCard\s*=\s*render")
        source = (ROOT / "voicepack_ui/author_adaptation_window.py").read_text("utf-8-sig")
        tree = ast.parse(source)
        bridge = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "_PreviewBridge")
        methods = {node.name: node for node in bridge.body if isinstance(node, ast.FunctionDef)}
        self.assertEqual({"__init__", "snapshot", "publish"}, set(methods))
        self.assertEqual(["self"], [node.arg for node in methods["snapshot"].args.args])
        self.assertEqual(["self", "value"], [node.arg for node in methods["publish"].args.args])
        self.assertIn("Slot(result=str)", ast.unparse(methods["snapshot"].decorator_list[0]))
        calls = {}
        for call in ast.walk(tree):
            if (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and
                    call.func.attr == "_dispatch" and call.args and isinstance(call.args[0], ast.Constant)):
                calls[call.args[0].value] = {item.arg for item in call.keywords}
        self.assertEqual(DISPATCH, calls)

    def test_public_info_and_existing_worker_operations_are_unchanged(self):
        backend = ast.parse((ROOT / "voicepack_backend/author_adaptation.py").read_text("utf-8-sig"))
        fields = next(ast.literal_eval(node.value) for node in backend.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "INFO_FIELDS" for target in node.targets))
        self.assertEqual(INFO_FIELDS, fields)
        jobs = ast.parse((ROOT / "voicepack_ui/author_adaptation_jobs.py").read_text("utf-8-sig"))
        operations = next(ast.literal_eval(node.value.args[0]) for node in jobs.body if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "AUTHOR_OPERATIONS" for target in node.targets))
        self.assertEqual(set(DISPATCH), operations)


class AuthorNativeVisualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from voicepack_backend.ui_i18n import current_ui_language
        self.old_language = current_ui_language()
        self.ui = None
        self.geometry_records = []
        self._create()

    def _create(self, language="zh_CN"):
        from voicepack_backend.ui_i18n import set_ui_language
        from voicepack_ui.author_adaptation_window import AuthorAdaptationWindow
        from tests.test_author_adaptation_window import Exporter, Preview, Player, document
        self._destroy()
        set_ui_language(language)
        self.exporter = Exporter()
        self.ui = AuthorAdaptationWindow(Path("isolated-visual-only"), {"category": "land"},
            exporter=self.exporter, preview_factory=Preview, player_factory=Player)
        self.exporter.finish("1", document())
        self.exporter.finish("2", {"profile": {"name": "虚构个人资料", "links": {}}})
        self.ui.show()
        self._events()

    def _events(self):
        from PySide6.QtTest import QTest
        QTest.qWait(20)  # layout work is intentionally coalesced to one GUI frame
        # Zero-time visual layout timers may enqueue another layout pass.
        for _ in range(4):
            self.app.processEvents()

    def _destroy(self):
        if self.ui is None:
            return
        from unittest.mock import patch
        from PySide6.QtCore import QCoreApplication, QEvent
        from PySide6.QtWidgets import QMessageBox
        self.ui._jobs.clear()
        self.ui._document["draft"] = None
        self.ui._draft_timer.stop()
        self.ui._preview_timer.stop()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.ui.close()
        self.ui.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        self.ui = None

    def tearDown(self):
        from voicepack_backend.ui_i18n import set_ui_language
        self._destroy()
        set_ui_language(self.old_language)
        evidence = os.environ.get("VOICEWT_AUTHOR_VISUAL_EVIDENCE")
        if evidence:
            directory = Path(evidence)
            directory.mkdir(parents=True, exist_ok=True)
            scale = re.sub(r"[^0-9.]", "", os.environ.get("QT_SCALE_FACTOR", "1"))
            (directory / (self._testMethodName + "_scale_" + scale + ".json")).write_text(
                json.dumps(self.geometry_records, ensure_ascii=False, indent=2), encoding="utf-8")

    def _check_horizontal_bounds(self, language, width):
        from PySide6.QtCore import QPoint
        from PySide6.QtWidgets import QPushButton, QWidget
        for page_index in range(3):
            self.ui._select_page(page_index)
            self._events()
            scroll = self.ui.pages.widget(page_index)
            body = scroll.widget()
            viewport = scroll.viewport()
            self.geometry_records.append({"language": language, "window_width": self.ui.width(),
                "page": page_index, "body_width": body.width(), "viewport_width": viewport.width(),
                "columns": self.ui._visual_columns, "splitter": self.ui.splitter.sizes(),
                "preview": [self.ui.preview.width(), self.ui.preview.height()],
                "oversized_children": [{"class": item.metaObject().className(), "name": item.objectName(),
                    "width": item.width(), "minimum_hint": item.minimumSizeHint().width(),
                    "text": item.text() if callable(getattr(item, "text", None)) else ""}
                    for item in body.findChildren(QWidget) if item.width() > viewport.width() + 1
                    or item.minimumSizeHint().width() > viewport.width() + 1]})
            self.assertLessEqual(body.width(), viewport.width() + 1,
                (language, width, page_index, body.width(), viewport.width()))
            for group in body.findChildren(type(self.ui.step_indicator), "authorGroup"):
                point = group.mapTo(body, QPoint())
                self.assertGreaterEqual(point.x(), 0)
                self.assertLessEqual(point.x() + group.width(), body.width() + 1,
                    (language, width, page_index, "group", point.x(), group.width(), body.width()))
            for button in body.findChildren(QPushButton):
                if button.isHidden():
                    continue
                point = button.mapTo(body, QPoint())
                self.assertGreaterEqual(point.x(), 0)
                self.assertLessEqual(point.x() + button.width(), body.width() + 1,
                    (language, width, page_index, button.text(), point.x(), button.width(), body.width()))
                self.assertLessEqual(button.fontMetrics().horizontalAdvance(button.text()), button.width(),
                    (language, width, page_index, button.text(), button.width()))
            for button in (self.ui.back, self.ui.cancel, self.ui.primary):
                point = button.mapTo(self.ui.centralWidget(), QPoint())
                self.assertGreaterEqual(point.x(), 0)
                self.assertLessEqual(point.x() + button.width(), self.ui.centralWidget().width())

    def test_three_steps_fields_and_original_controls_remain_available(self):
        from voicepack_backend.ui_i18n import tr
        self.assertEqual(3, self.ui.pages.count())
        self.assertEqual(3, len(self.ui.tabs))
        self.assertTrue(all(button.isCheckable() for button in self.ui.tabs))
        self.assertEqual(FORM_FIELDS, set(self.ui.fields))
        self.assertEqual(9, len(self.ui.languages))
        self.assertEqual(8, len(self.ui.tags))
        for name in ("apply_profile", "cover", "clear_cover", "audio", "random_preview", "player",
                     "add_related", "output", "choose_output", "mode", "info_bank", "cover_bank",
                     "file_list", "choose_banks", "remove_bank", "check_button", "report", "back", "cancel", "primary"):
            self.assertIsNotNone(getattr(self.ui, name))
        self.assertEqual(tr("保存资料"), self.ui.primary.text())
        self.assertEqual({"full", "split"}, {self.ui.mode.itemData(i) for i in range(self.ui.mode.count())})
        self.assertEqual(2, len(self.exporter.arguments))  # load + explicit defaults read only

    def test_compact_and_regular_windows_do_not_crop_groups_buttons_or_footer(self):
        for language in ("zh_CN", "en", "ja"):
            self._create(language)
            for width in (860, 1220):
                with self.subTest(language=language, width=width):
                    self.ui.resize(width, 720)
                    self._events()
                    self._check_horizontal_bounds(language, width)
        self.assertEqual(2, len(self.exporter.arguments))

    def test_responsive_columns_and_preview_height_preserve_content_and_manual_split(self):
        import copy
        self.ui.resize(1400, 780)
        self._events()
        self.ui._select_page(0)
        before_info = copy.deepcopy(self.ui._info())
        before_preview = copy.deepcopy(self.ui.preview.snapshot)
        self.ui.splitter.setSizes([900, 400])
        self.ui._update_visual_geometry()
        self._events()
        self.assertEqual(2, self.ui._visual_columns)
        wide_height = self.ui.preview.height()
        self.ui.splitter.setSizes([520, 780])
        self.ui._update_visual_geometry()
        self._events()
        self.assertEqual(1, self.ui._visual_columns)
        self.assertGreater(self.ui.preview.height(), wide_height)
        selected = self.ui.splitter.sizes()
        ratio = selected[0] / sum(selected)
        self.ui.resize(1600, 820)
        self._events()
        after = self.ui.splitter.sizes()
        self.assertAlmostEqual(ratio, after[0] / sum(after), delta=.035)
        self.assertEqual(before_info, self.ui._info())
        self.assertEqual(before_preview, self.ui.preview.snapshot)
        self.assertEqual(2, len(self.exporter.arguments))

    def test_small_step_animation_respects_motion_setting_and_does_not_take_focus(self):
        from unittest.mock import patch
        from PySide6.QtCore import QAbstractAnimation
        self.ui.fields["title"].setFocus()
        self._events()
        focus = self.app.focusWidget()
        with patch("voicepack_ui.author_adaptation_window.animations_enabled", return_value=False):
            self.ui._position_step_indicator(animate=True)
        self.assertEqual(QAbstractAnimation.State.Stopped, self.ui._step_animation.state())
        self.assertLessEqual(self.ui._step_animation.duration(), 180)
        self.ui._update_visual_geometry()
        self._events()
        self.assertIs(focus, self.app.focusWidget())
        self.assertEqual(2, len(self.exporter.arguments))


if __name__ == "__main__":
    unittest.main()
