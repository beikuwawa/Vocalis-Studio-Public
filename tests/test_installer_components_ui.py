"""Stage 4C: the component panel must agree with the installer's dependency closure, row for row.

The panel is a view over ``component_plan`` — it does not get its own copy of the graph, so the tests
below check three things at once: what the checkboxes say, what ``Installer`` would actually run, and
what the same selection produces on the command line. A divergence between any two of those is the
failure mode this milestone could introduce.

Also pinned: unticking a component that something kept depends on brings it back with a reason, an
install is never reduced to nothing, and a language switch or a re-render keeps the user's selection,
focus and scroll position.
"""

import ast
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QThread, Signal  # noqa: E402
from PySide6.QtGui import QCloseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from voicepack_backend import component_plan, setup_install
from voicepack_ui import installer_gui


def console_block(window, component):
    """The one output-window block that belongs to a component."""
    label = window.component_label(component)
    for block in window.console.toPlainText().split("\n\n"):
        if block.startswith("== %s ==" % label):
            return block
    raise AssertionError("no console block for %s" % component)


class _FakeCheckThread(QThread):
    """A CheckWorker stand-in that answers recheck() synchronously.

    The real worker hashes 187 gate files in a child process; the marker rows it emits first are
    plain booleans, so the quick half of the check is reproducible offline. It stays a QThread so
    closeEvent sees the same surface (isFinished, the three check signals).
    """

    quick = Signal(int, list)
    detailed = Signal(list)
    failed = Signal(str)
    finished = Signal()
    rows = ()
    missing = 0

    def start(self):
        self.quick.emit(type(self).missing, list(type(self).rows))


class ComponentPanelCase(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        with patch.object(installer_gui, "system_proxy_configured", return_value=False):
            self.window = installer_gui.LauncherWindow()
        self.addCleanup(self.window.close)

    def item(self, name):
        for index in range(self.window.cmp_tree.topLevelItemCount()):
            item = self.window.cmp_tree.topLevelItem(index)
            if item.data(0, Qt.UserRole) == name:
                return item
        raise AssertionError("no row for %s" % name)

    def checked(self):
        return tuple(name for name in component_plan.COMPONENTS
                     if self.item(name).checkState(0) == Qt.Checked)

    def uncheck(self, name):
        self.item(name).setCheckState(0, Qt.Unchecked)

    def check(self, name):
        self.item(name).setCheckState(0, Qt.Checked)


class StructureTests(ComponentPanelCase):
    def test_the_tab_exists_with_one_row_per_component(self):
        self.assertEqual(self.window.tabs.count(), 2)
        self.assertEqual(self.window.tabs.tabText(1), "组件选择")
        self.assertEqual(self.window.cmp_tree.topLevelItemCount(), len(component_plan.COMPONENTS))
        self.assertEqual([self.window.cmp_tree.topLevelItem(index).data(0, Qt.UserRole)
                          for index in range(self.window.cmp_tree.topLevelItemCount())],
                         list(component_plan.COMPONENTS))

    def test_everything_starts_checked_and_no_argument_is_added(self):
        # The default state of the panel must be today's behaviour, byte for byte.
        self.assertEqual(self.checked(), component_plan.COMPONENTS)
        self.assertEqual(self.window.component_arguments(), [])
        self.assertEqual(self.window.install_arguments(), [])

    def test_the_pinned_sizes_come_from_the_backend_constants(self):
        sizes = component_plan.pinned_bytes()
        self.assertEqual(self.item("legacy").text(2), self.window.size_text(sizes["legacy"]))
        self.assertIn("GiB", self.item("legacy").text(2))

    def test_a_component_with_no_pinned_total_says_so_instead_of_showing_nothing(self):
        self.assertEqual(self.item("v5_source").text(2), self.window.text("size_unknown"))
        self.assertEqual(self.item("ffmpeg").text(2), self.window.text("size_unknown"))

    def test_the_partial_total_is_labelled_as_partial(self):
        # v5_runtime's number excludes whatever pip resolves on the index; showing it unlabelled
        # would read as a budget.
        self.assertIn(self.window.text("cmp_size_partial"), self.item("v5_runtime").text(2))

    def test_the_note_column_carries_the_dependency_reason_when_pulled_back(self):
        self.window.apply_component_preset("v5")
        self.uncheck("legacy")
        note = self.item("legacy").text(4)
        self.assertIn("自动带上", note)
        self.assertIn(self.window.component_label("shared"), note)


class PresetTests(ComponentPanelCase):
    def test_each_preset_selects_exactly_its_components(self):
        for key, components in component_plan.PRESETS.items():
            self.window.apply_component_preset(key)
            self.assertEqual(self.window.component_selected, tuple(components), key)
            self.assertEqual(self.checked(), tuple(components), key)

    def test_full_preset_is_identical_to_the_default(self):
        self.window.apply_component_preset("v5")
        self.window.apply_component_preset("full")
        self.assertEqual(self.window.component_arguments(), [])
        self.assertIn("完全一致", self.window.cmp_status.text())

    def test_legacy_v5_preset_is_an_alias_for_the_complete_model_install(self):
        self.window.apply_component_preset("v5")
        note = self.window.cmp_status.text().splitlines()[0]
        self.assertIn("四款模型一起安装", note)
        self.assertTrue(self.window.cmp_preset_buttons["v5"].isHidden())
        self.assertTrue(self.window.cmp_preset_buttons["legacy"].isHidden())

    def test_presets_are_translated(self):
        self.window.toggle_language()
        self.assertEqual(self.window.cmp_preset_buttons["v5"].text(), "V5 preset (all four)")
        self.window.apply_component_preset("v5")
        self.assertIn("all four", self.window.cmp_status.text())

    def test_a_preset_needs_no_dependency_explanations(self):
        # PRESETS are closed under DEPENDENCIES; if one ever stops being closed, the panel would
        # silently re-check a box the preset appeared to leave off.
        for key, components in component_plan.PRESETS.items():
            self.window.apply_component_preset(key)
            self.assertEqual(self.window.component_added, {}, key)


class ClosureTests(ComponentPanelCase):
    def test_unchecking_legacy_keeps_it_because_shared_needs_it(self):
        self.uncheck("legacy")
        self.assertEqual(self.item("legacy").checkState(0), Qt.Checked)
        self.assertIn("离不开它", self.window.cmp_status.text())
        self.assertIn(self.window.component_label("shared"), self.window.cmp_status.text())

    def test_unchecking_whisper_really_drops_it(self):
        self.uncheck("whisper")
        self.assertEqual(self.item("whisper").checkState(0), Qt.Unchecked)
        self.assertEqual(self.window.component_arguments(),
                         ["--only", "legacy,shared,v5_source,v5_runtime,v5_models,ffmpeg"])

    def test_unchecking_a_v5_component_keeps_its_prerequisites(self):
        self.uncheck("v5_models")
        self.assertEqual(self.window.component_selected, component_plan.COMPONENTS)
        self.assertEqual(self.item("v5_models").checkState(0), Qt.Checked)

    def test_unchecking_shared_names_every_v5_entry_that_needs_it(self):
        self.uncheck("shared")
        note = self.window.cmp_status.text().splitlines()[0]
        self.assertEqual(self.item("shared").checkState(0), Qt.Checked)
        for name in ("v5_runtime", "v5_models"):
            self.assertIn(self.window.component_label(name), note)

    def test_the_selection_never_becomes_empty(self):
        for name in component_plan.COMPONENTS:
            self.uncheck(name)
        self.assertEqual(len(self.window.component_selected), 1)
        self.assertIn("至少保留一个组件", self.window.cmp_status.text())
        self.assertEqual(self.window.install_arguments(), ["--only", self.window.component_selected[0]])

    def test_rechecking_a_dropped_component_restores_the_default(self):
        self.uncheck("ffmpeg")
        self.assertEqual(len(self.window.component_selected), len(component_plan.COMPONENTS) - 1)
        self.check("ffmpeg")
        self.assertEqual(self.window.component_arguments(), [])

    def test_checking_v5_models_pulls_shared_and_legacy_into_the_closure(self):
        for name in component_plan.COMPONENTS:
            self.uncheck(name)
        # The guard above keeps one component alive, so this is the honest state: ffmpeg survived
        # the emptying, and ticking V5 weights adds the shared base models and the legacy tree.
        self.check("v5_models")
        self.assertEqual(self.window.component_selected, component_plan.MODEL_COMPONENTS + ("ffmpeg",))
        self.assertEqual(self.window.component_arguments(),
                         ["--only", "legacy,shared,v5_source,v5_runtime,v5_models,ffmpeg"])


class CommandLineAgreementTests(ComponentPanelCase):
    """The panel and setup_install must not hold two different ideas of one selection."""

    def cli_selection(self, arguments):
        """Feed the panel's own arguments back through the CLI parser and resolve them there."""
        only = arguments[arguments.index("--only") + 1] if "--only" in arguments else None
        requested = setup_install._requested_components([only] if only else [], [], False)
        return only, component_plan.resolve(requested)[0]

    def test_the_default_panel_state_matches_the_default_cli(self):
        only, selected = self.cli_selection(self.window.install_arguments())
        self.assertIsNone(only)
        self.assertEqual(selected, component_plan.COMPONENTS)

    def test_the_v5_preset_matches_the_cli_for_the_same_components(self):
        self.window.apply_component_preset("v5")
        only, selected = self.cli_selection(self.window.component_arguments())
        self.assertEqual(selected, component_plan.PRESETS["v5"])
        self.assertIsNone(only, "the compatibility preset is the complete default installation")

    def test_a_single_drop_matches_the_cli_skip(self):
        self.uncheck("whisper")
        _only, from_panel = self.cli_selection(self.window.component_arguments())
        from_cli = component_plan.resolve(setup_install._requested_components([], [], True))[0]
        self.assertEqual(from_panel, from_cli)

    def test_the_installer_produces_the_same_selection_as_the_panel(self):
        import tempfile
        from pathlib import Path
        self.window.apply_component_preset("v5")
        self.uncheck("whisper")
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            (root / "main.py").write_text("pass\n", encoding="utf-8")
            arguments = self.window.component_arguments()
            only = arguments[arguments.index("--only") + 1].split(",")
            installer = setup_install.Installer(root, components=only)
        self.assertEqual(installer.components, self.window.component_selected)


class RenderingTests(ComponentPanelCase):
    def test_rows_are_updated_in_place_and_keep_their_identity(self):
        # Rows are created once and edited afterwards. Rebuilding the tree would drop the user's
        # selection and scroll position (AGENTS.md: 保持滚动、焦点及编辑状态) — and measured under
        # the mutation it is worse than untidy: this case fails on its own, and with the whole
        # module running it aborts the test process (0xC0000005), because the item still emitting
        # the itemChanged signal has been deleted underneath Qt.
        before = [self.window.cmp_tree.topLevelItem(index) for index in
                  range(self.window.cmp_tree.topLevelItemCount())]
        self.window.cmp_tree.setCurrentItem(before[0])
        self.window.apply_component_preset("legacy")
        after = [self.window.cmp_tree.topLevelItem(index) for index in
                 range(self.window.cmp_tree.topLevelItemCount())]
        self.assertEqual([id(item) for item in before], [id(item) for item in after])
        self.assertIs(self.window.cmp_tree.currentItem(), before[0])

    def test_a_language_switch_keeps_the_selection_and_renders_the_labels(self):
        self.window.apply_component_preset("v5")
        self.window.toggle_language()
        self.assertEqual(self.checked(), component_plan.PRESETS["v5"])
        self.assertEqual(self.window.cmp_tree.topLevelItem(0).text(1), "Pro Plus / V4 core runtime")
        self.window.toggle_language()
        self.assertEqual(self.window.cmp_tree.topLevelItem(0).text(1), "旧 GSV 运行时")

    def test_the_check_result_fills_the_state_column(self):
        self.window.on_detailed([{"component": "legacy", "status": "installed"},
                                 {"component": "whisper", "status": "missing"}])
        self.assertEqual(self.item("legacy").text(3), self.window.text("cmp_state_installed"))
        self.assertEqual(self.item("whisper").text(3), self.window.text("cmp_state_missing"))
        self.assertEqual(self.item("ffmpeg").text(3), self.window.text("cmp_state_unknown"))

    def test_a_recheck_clears_the_previous_state(self):
        self.window.on_detailed([{"component": "legacy", "status": "installed"}])
        with patch.object(installer_gui, "CheckWorker") as worker:
            self.window.recheck()
        self.assertTrue(worker.return_value.start.called)
        self.window.stop_check()
        self.assertEqual(self.window.component_states, {})
        self.assertEqual(self.item("legacy").text(3), self.window.text("cmp_state_unknown"))

    def test_the_apply_flag_and_the_selection_travel_together(self):
        self.window.src_apply_check.setChecked(True)
        self.window.apply_component_preset("legacy")
        self.assertEqual(self.window.install_arguments(),
                         ["--use-probe"])


class InstallCommandTests(ComponentPanelCase):
    """The decision has to reach the child process, not just the window's own state."""

    def command_of(self, arguments):
        fake = _FakePopen()
        with patch.object(installer_gui.subprocess, "Popen", fake):
            installer_gui.InstallWorker(arguments).run()
        return fake.command

    def test_the_component_selection_is_passed_to_setup_install(self):
        self.window.apply_component_preset("full")
        self.uncheck("whisper")
        command = self.command_of(self.window.install_arguments())
        self.assertEqual(command[command.index("-m") + 1], "voicepack_backend.setup_install")
        index = command.index("--only")
        self.assertEqual(command[index + 1], "legacy,shared,v5_source,v5_runtime,v5_models,ffmpeg")

    def test_the_default_state_adds_nothing_at_all(self):
        command = self.command_of(self.window.install_arguments())
        self.assertNotIn("--only", command)
        self.assertNotIn("--use-probe", command)
        self.assertIn("--yes", command)

    def test_both_decisions_appear_in_one_command(self):
        self.window.src_apply_check.setChecked(True)
        self.uncheck("whisper")
        command = self.command_of(self.window.install_arguments())
        self.assertIn("--use-probe", command)
        self.assertIn("--only", command)


class _FakePopen:
    def __init__(self):
        self.command = None

    def __call__(self, command, **_kwargs):
        self.command = command
        return _FinishedProcess()


class _FinishedProcess:
    stdout = ()

    def wait(self):
        return 0


class MarkerStateTests(ComponentPanelCase):
    """P3 #11 / #12③: the quick marker set has to decide every block it can name.

    v5_language was the one block that stayed 等待中 after a recheck: the marker for its manifest
    existed only in the full-verify table, so nothing ever set the state, and even when
    ``touch(state="missing")`` did fire (plan() verdict, verify failure) the renderer had no branch
    for it and printed an empty block body.
    """

    def rows(self, absent=()):
        return [(label, label not in absent) for label, _relative in installer_gui.MARKERS]

    def recheck_with(self, absent=()):
        _FakeCheckThread.rows = self.rows(absent)
        _FakeCheckThread.missing = len(absent)
        with patch.object(installer_gui, "CheckWorker", _FakeCheckThread):
            self.window.recheck()
        self.window.stop_check()

    def test_the_language_marker_is_a_quick_check_marker(self):
        # The marker exists, is labelled, and is not a no-receipt component (it has a per-file
        # manifest, which is exactly what the marker points at).
        labels = [label for label, _relative in installer_gui.MARKERS]
        self.assertIn("language resources", labels)
        self.assertIn("language resources", installer_gui.MARKER_LABEL)
        self.assertNotIn("v5_language", installer_gui.NO_RECEIPT)

    def test_a_recheck_leaves_the_language_block_ready_not_waiting(self):
        self.recheck_with()
        block = console_block(self.window, "v5_language")
        self.assertIn(self.window.text("item_done"), block)
        self.assertNotIn(self.window.text("item_pending"), block)

    def test_a_recheck_marks_the_language_block_missing_when_the_manifest_is_absent(self):
        self.recheck_with(absent=("language resources",))
        block = console_block(self.window, "v5_language")
        self.assertIn(self.window.text("item_missing"), block)
        self.assertNotIn(self.window.text("item_pending"), block)

    def test_a_missing_block_renders_in_both_languages_and_is_not_empty(self):
        self.window.touch("whisper", state="missing")
        self.assertIn(self.window.text("item_missing"), console_block(self.window, "whisper"))
        self.window.lang = "en"
        self.window.refresh_console()
        block = console_block(self.window, "whisper")
        self.assertIn("missing (installer can fetch)", block)
        # Before the branch existed a missing block was a header and nothing under it.
        self.assertGreater(len(block.splitlines()), 1)
        self.window.lang = "zh"
        self.window.refresh_console()


class InstallEventTests(ComponentPanelCase):
    """P3 #10 + #15: every install event has an owner, and the leftovers are still printed.

    Three holes were closed at once: ``low_space`` matched no branch (its fields sit at the top
    level, so the ``detail.phase`` branch could not see it), the nested extraction failures were
    swallowed by that same branch without printing ``error``/``failures``/``tail``, and the chain
    ended without an ``else`` so anything new simply vanished.
    """

    def feed(self, event):
        self.window.on_event(event)
        return self.window.console.toPlainText()

    def nested(self, phase, **fields):
        """后端把解压/验收类事件包在 component_progress.detail 里（setup_install._progress）。"""
        return {"phase": "component_progress", "detail": dict(phase=phase, **fields)}

    def test_a_skipped_runtime_dll_is_announced_with_its_count_and_names(self):
        # 上一版这条分支挂在顶层 phase 上，而事件实际嵌在 detail.phase 里 —— 于是它永远不
        # 触发，而且没有任何用例能发现。三条断言把层级、数量、名字都钉住。
        text = self.feed(self.nested("extract_redundant_skipped", count=10,
                                     files=["b/runtime/Lib/site-packages/sklearn/.libs/vcomp140.dll",
                                            "b/runtime/vcruntime140.dll"]))
        self.assertIn("[skip]", text)
        self.assertIn("10", text)
        self.assertIn("vcomp140.dll", text)
        self.window.lang = "en"
        self.assertIn("the system already provides", self.feed(self.nested(
            "extract_redundant_skipped", count=1, files=["b/x/vcomp140.dll"])))
        self.window.lang = "zh"

    def test_a_blocked_file_is_announced_as_skipped_and_recorded(self):
        text = self.feed(self.nested("extract_denied_skipped", count=1,
                                     files=["b/runtime/Lib/site-packages/torch_directml/DirectML.dll"]))
        self.assertIn("[skip]", text)
        self.assertIn("av-skipped.json", text)
        self.assertIn("DirectML.dll", text)

    def test_a_degraded_package_is_announced_instead_of_vanishing(self):
        text = self.feed(self.nested("runtime_import_degraded", names=["torch_directml"],
                                     results={"torch_directml": "ImportError: DLL load failed"}))
        self.assertIn("[warn]", text)
        self.assertIn("torch_directml", text)
        self.window.lang = "en"
        self.assertIn("degraded", self.feed(self.nested(
            "runtime_import_degraded", names=["torch_directml"], results={})))
        self.window.lang = "zh"

    def test_low_space_is_a_localised_warning_with_the_same_unit_as_progress(self):
        event = {"phase": "low_space", "free": 12 * 1024 ** 3, "suggested": 60 * 1024 ** 3,
                 "message": "可用空间低于建议值，安装继续"}
        text = self.feed(event)
        self.assertIn("[warn]", text)
        self.assertIn("12.00 GiB", text)
        self.assertIn("60.00 GiB", text)
        self.window.lang = "en"
        self.assertIn("the install continues", self.feed(event))
        self.window.lang = "zh"
        # 后端那句硬编码中文不进控制台：GUI 自己按当前语言渲染。
        self.assertNotIn("可用空间低于建议值，安装继续", self.window.console.toPlainText())
        # 空间不足不阻断：既没有 FAIL 标记，也没把组件打成失败态。
        self.assertNotIn("[FAIL]", text)

    def test_nested_extraction_failure_renders_error_and_every_group(self):
        text = self.feed({"phase": "component_progress", "component": "legacy", "detail": {
            "phase": "extract_parallel_failed", "error": "7za refused to start",
            "failures": [["block3", 1], ["block8", 2]]}})
        self.assertIn("7za refused to start", text)
        self.assertIn("group block3 rc=1", text)
        self.assertIn("group block8 rc=2", text)
        self.assertIn("parallel failed", console_block(self.window, "legacy"))

    def test_a_failed_extract_group_prints_its_tail_on_one_line(self):
        text = self.feed({"phase": "component_progress", "component": "legacy", "detail": {
            "phase": "extract_group", "group": "block8", "members": 4, "completed": 3,
            "total": 9, "returncode": 2, "tail": "System resources exhausted\ntry -ms=4k"}})
        self.assertIn("group block8 rc=2", text)
        self.assertIn("System resources exhausted | try -ms=4k", text)
        self.assertEqual(text.count("\ntry -ms=4k"), 0)

    def test_a_long_tail_keeps_its_last_line_instead_of_its_first(self):
        # 7za 的失败原因是【最后】那几行，前面全是进度噪音。老写法压平后从头截 300 个字符，
        # 于是把唯一的诊断信息整条切掉，控制台只剩一串没用的 Processing 行 —— 诊断价值归零。
        noise = "\n".join("Processing block%d segment %d files" % (index, index)
                          for index in range(1, 20))
        tail = noise + "\nERROR: 系统资源不足。请释放一些内存后重试。"
        self.assertGreater(len(tail), 300, "fixture must actually overflow the limit")
        text = self.feed({"phase": "component_progress", "component": "legacy", "detail": {
            "phase": "extract_group", "group": "block8", "completed": 3, "total": 9,
            "returncode": 2, "tail": tail}})
        printed = [line for line in text.splitlines() if "ERROR" in line]
        self.assertEqual(len(printed), 1)
        self.assertIn("ERROR: 系统资源不足", printed[0])
        # 溢出时丢的是【头部】噪音，整条尾巴仍占一行、仍受长度上限约束。
        self.assertNotIn("Processing block1 segment 1 files", printed[0])
        self.assertLessEqual(len(printed[0].strip()), 300)

    def test_the_tail_flattener_keeps_the_last_line_when_it_is_alone_too_long(self):
        self.assertEqual(installer_gui.tail_text(""), "")
        self.assertEqual(installer_gui.tail_text("   \n\n "), "")
        self.assertEqual(installer_gui.tail_text("a\nb\nc", limit=300), "a | b | c")
        huge = "x" * 500 + " FATAL"
        kept = installer_gui.tail_text("noise\n" + huge, limit=300)
        self.assertEqual(len(kept), 300)
        self.assertTrue(kept.endswith(" FATAL"), kept[-20:])

    def test_an_unknown_phase_falls_back_to_one_raw_line(self):
        text = self.feed({"phase": "legacy_hash_reused", "files": 187})
        self.assertIn("[legacy_hash_reused]", text)
        self.assertIn('"files": 187', text)
        self.assertEqual(text.count("[legacy_hash_reused]"), 1)

    def test_the_worker_error_phase_reaches_the_console(self):
        # InstallWorker emits {"phase": "error"} when it cannot even start the child process.
        self.assertIn("[error]", self.feed({"phase": "error", "message": "no venv python"}))

    def test_both_text_tables_carry_the_new_keys(self):
        # A key missing from one table silently renders the raw English id in that language.
        for key in ("low_space", "item_missing"):
            self.assertIn(key, installer_gui.ZH)
            self.assertIn(key, installer_gui.EN)
        for placeholder in ("{free}", "{suggested}"):
            self.assertIn(placeholder, installer_gui.ZH["low_space"])
            self.assertIn(placeholder, installer_gui.EN["low_space"])


class ClosingRaceTests(ComponentPanelCase):
    """P3 #12②: closing the window cuts the workers off from the widgets.

    Killing the child and waiting for the thread is not enough - events queued before the wait
    still get delivered afterwards, while the controls are being torn down. So every slot that
    writes a widget checks ``_closing``, and closeEvent additionally disconnects each worker
    signal it owns.
    """

    def test_close_event_disconnects_the_worker_signals(self):
        seen, closed = [], []
        worker = installer_gui.InstallWorker([])
        # 和 install() 里一样的两条连接，只是不走 start()。
        worker.event.connect(lambda payload: seen.append(payload))
        worker.finished_with.connect(lambda code: closed.append(code))
        self.window.workers.append(worker)
        self.window.closeEvent(QCloseEvent())
        # 标志位再放回去：这一条只验「信号已断开」这一层防线。
        self.window._closing = False
        worker.event.emit({"phase": "text", "message": "delivered after the window closed"})
        worker.finished_with.emit(0)
        self.assertEqual(seen, [])
        self.assertEqual(closed, [])
        self.window._closing = True

    def test_a_late_result_after_close_starts_no_second_worker(self):
        with patch.object(installer_gui, "CheckWorker") as factory:
            self.window.closeEvent(QCloseEvent())
            self.window.on_install_done(0)
            self.window.on_quick(0, [])
            self.window.on_event({"phase": "step_started", "component": "legacy"})
            self.window.refresh_console()
        self.assertFalse(factory.called)

    def test_every_widget_touching_slot_opens_with_the_guard(self):
        # 漏掉任何一处都仍有竞态，所以这里按名字逐个守，并且守的是【形状】而不是出现过的关键字：
        # 老写法在「def 起 14 行」的窗口里 grep `if self._closing:`，写成 `if self._closing: pass`
        # 也照样绿，而且窗口宽度本身会被一次无关的重排误伤。
        # 这里改用 ast：解析出函数节点，取【文档字符串之后】的第一条语句，要求它是
        # `if self._closing:` + 单一 `return`、且没有 else 分支。代价是每条用例要解析一次整个模块
        # （本机几十毫秒，纯静态、不碰 Qt），换来的是"守卫在一切控件写入之前"这个真正的性质
        # —— 它是函数体的第一条语句，所以后面无论插入多少写控件的代码都排在它之后。
        tree = ast.parse(Path(installer_gui.__file__).read_text(encoding="utf-8"))
        guarded = ("on_event", "on_install_done", "recheck", "on_quick", "on_detailed",
                   "on_check_failed", "tick_check", "on_verify_event", "on_verify_done",
                   "on_probe_event", "on_probe_done", "refresh_components", "update_buttons",
                   "log_line", "refresh_console")
        for name in guarded:
            nodes = [node for node in ast.walk(tree)
                     if isinstance(node, ast.FunctionDef) and node.name == name]
            self.assertEqual(len(nodes), 1, name)
            body = list(nodes[0].body)
            if (body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                body = body[1:]  # 跳过文档字符串：它不写控件
            self.assertTrue(body, name)
            guard = body[0]
            self.assertIsInstance(guard, ast.If, name)
            self.assertEqual(ast.unparse(guard.test), "self._closing", name)
            self.assertEqual(len(guard.body), 1, name)
            self.assertIsInstance(guard.body[0], ast.Return, name)
            self.assertEqual(guard.orelse, [], name)

    def test_the_dead_component_arguments_builder_is_gone(self):
        # #13: a second definition of the same method, shadowed by the later one and already
        # promising "returns empty until milestone 4C" - the call site bound the real builder, so
        # the stale copy only ever misled a reader.
        source = Path(installer_gui.__file__).read_text(encoding="utf-8")
        self.assertEqual(source.count("def component_arguments(self)"), 1)
        self.assertNotIn("里程碑 4C 落地；在那之前", source)


class GuiEventLogTests(unittest.TestCase):
    """界面侧事件日志：默认（unittest）不写、可按环境变量强制开，且每行落盘可解析。

    这份日志的存在理由是"窗口一没就什么都查不到"（launcher 关窗先 kill_tree 掉安装子进程，
    报告永远停在 running）。所以它必须：文件名符合 GUI_LOG_GLOB、写一行就能立刻读到
    （flush，不是缓冲）、并且默认不往仓库里写。
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="gui_log_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for item in (patch.object(installer_gui, "ROOT", self.root),
                     patch.object(installer_gui, "_GUI_LOG_HANDLE", None)):
            item.start()
            self.addCleanup(item.stop)

    def logs(self):
        return sorted((self.root / installer_gui.GUI_LOG_DIR).glob(installer_gui.GUI_LOG_GLOB))

    def test_an_enabled_log_writes_one_parsable_line_per_event(self):
        with patch.dict(os.environ, {"VOICEWT_GUI_EVENT_LOG": "1"}):
            installer_gui.gui_log("launcher_start", pid=4242)
            installer_gui.gui_log("worker_event", source="install", event={"phase": "x"})
        files = self.logs()
        self.assertEqual(len(files), 1)
        lines = [json.loads(line) for line in files[0].read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["kind"] for row in lines], ["launcher_start", "worker_event"])
        self.assertEqual(lines[0]["pid"], 4242)

    def test_the_environment_switch_turns_it_off(self):
        with patch.dict(os.environ, {"VOICEWT_GUI_EVENT_LOG": "0"}):
            self.assertFalse(installer_gui.gui_log_enabled())
            installer_gui.gui_log("launcher_start", pid=1)
        self.assertEqual(self.logs(), [])

    def test_unittest_processes_do_not_write_the_repository(self):
        # 没有环境变量时，测试进程默认不写——否则每次构造窗口都在仓库里留一份日志。
        self.assertFalse(installer_gui.gui_log_enabled())
        installer_gui.gui_log("launcher_start", pid=1)
        self.assertEqual(self.logs(), [])

    def test_an_unserialisable_value_does_not_break_the_log(self):
        # 事件里出现不可序列化的对象时，日志要写下去而不是抛异常把界面带走。
        with patch.dict(os.environ, {"VOICEWT_GUI_EVENT_LOG": "1"}):
            installer_gui.gui_log("worker_event", event={"obj": object()})
        lines = [json.loads(line) for line in self.logs()[0].read_text(encoding="utf-8").splitlines()]
        self.assertEqual(lines[0]["kind"], "worker_event")
        self.assertIn("object object", lines[0]["event"]["obj"])


if __name__ == "__main__":
    unittest.main()
