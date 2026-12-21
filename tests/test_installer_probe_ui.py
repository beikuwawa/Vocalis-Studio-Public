"""Stage 4A: the environment declaration and the read-only network probe in the launcher.

Two things are pinned here. First, the declaration is a preselection built from a read-only
``getproxies()`` and a warning when the user's choice disagrees with it — never a verdict about
which proxy software is installed. Second, the probe runs in a child process whose JSON events the
interface turns into rows, and cancelling kills that tree without the GUI waiting on anything.

No case here touches the network: the worker's Popen is faked and the event handlers are driven with
canned payloads shaped exactly like source_probe emits.
"""

import json
import os
import re
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QThread, Signal  # noqa: E402
from PySide6.QtGui import QCloseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from voicepack_ui import installer_gui

UI_ROOT = Path(installer_gui.__file__).resolve().parent


def item(set_name="legacy", channel="direct", url="https://hf-mirror.com/a.7z", reachable=True,
         answered=True, status=206, size=65536, seconds=1.28, completed=1, total=3, error=None):
    return {"phase": "probe_item", "set": set_name, "channel": channel, "url": url,
            "reachable": reachable, "answered": answered, "status": status, "bytes": size,
            "seconds": seconds, "completed": completed, "total": total, "error": error}


def json_line(payload):
    return json.dumps(payload, ensure_ascii=False)


class StubProcess:
    def __init__(self, lines=(), returncode=0):
        self.stdout = iter(lines)
        self._code = returncode
        self.polls = []
        self.pid = 4242

    def poll(self):
        self.polls.append(1)
        return None if len(self.polls) <= 1 else self._code

    def wait(self):
        return self._code

    def kill(self):
        pass


class StubPopen:
    """Captures the command and hands back canned output; no process is ever created."""

    def __init__(self, lines=()):
        self.lines = lines
        self.command = None

    def __call__(self, command, **kwargs):
        self.command = command
        self.kwargs = kwargs
        return StubProcess(self.lines)


class StubThread(QThread):
    """Stands in for ProbeWorker: same signal surface, no process, no thread body."""

    event = Signal(dict)
    finished_with = Signal(int, str)

    def __init__(self, channels=(), declared="both"):
        super().__init__()
        self.channels = tuple(channels)
        self.declared = declared
        self.process = None
        self.cancelled = False
        # Preserve the inherited Qt signal; this counter belongs only to the fixture.
        self.start_calls = 0

    def start(self, *args, **kwargs):
        self.start_calls += 1

    def cancel(self):
        self.cancelled = True


class WindowCase(unittest.TestCase):
    proxy_present = False

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with patch.object(installer_gui, "system_proxy_configured", return_value=self.proxy_present):
            self.window = installer_gui.LauncherWindow()

    def tearDown(self):
        self.window.close()
        self.app.processEvents()


class DeclarationTests(WindowCase):
    """Nothing configured in the system: the documented default stands, and 直连 agrees with it."""

    def test_no_system_proxy_preselects_the_documented_default(self):
        self.assertEqual(self.window.declared, "both")
        self.assertTrue(self.window.declare_buttons["both"].isChecked())

    def test_radios_follow_the_declaration(self):
        self.window.set_declaration("direct")
        self.assertEqual(self.window.declared, "direct")
        self.assertTrue(self.window.declare_buttons["direct"].isChecked())
        self.assertFalse(self.window.declare_buttons["both"].isChecked())

    def test_a_matching_declaration_shows_only_the_meaning(self):
        self.window.set_declaration("both")
        hint = self.window.declare_hint.text()
        self.assertIn("两条通道", hint)
        self.assertNotIn("注意", hint)

    def test_declaring_direct_without_a_system_proxy_is_not_flagged(self):
        self.window.set_declaration("direct")
        self.assertNotIn("注意", self.window.declare_hint.text())

    def test_declaring_proxy_without_a_system_proxy_warns(self):
        self.window.set_declaration("proxy")
        self.assertIn("没有配置代理", self.window.declare_hint.text())

    def test_the_other_channel_is_a_fallback_not_a_deletion(self):
        # Section 5.1: the declaration changes ranking priority, so the hint must promise the
        # unselected channel is kept. Losing that sentence would silently re-introduce the
        # "declared direct, direct all dead, install fails while the proxy was fine" trap.
        self.window.set_declaration("direct")
        self.assertIn("兜底", self.window.declare_hint.text())

    def test_declaration_selects_the_probe_channels(self):
        # pac 是发现式通道，不属于声明：每种声明都自动附带它，机器没配 AutoConfigURL 时
        # 由 probe_all 的发现式过滤安静缺席。
        self.assertEqual(installer_gui.DECLARATION_CHANNELS["direct"], ("direct", "pac"))
        self.assertEqual(installer_gui.DECLARATION_CHANNELS["proxy"], ("proxy", "pac"))
        self.assertEqual(installer_gui.DECLARATION_CHANNELS["both"], ("direct", "proxy", "pac"))

    def test_preselection_only_reads_the_system_configuration(self):
        # getproxies() 与 AutoConfigURL 都是只读：launcher 不写 ProxyHandler 默认值、环境变量
        # 或注册表。winreg 的封装只住在 proxy_channels 里，launcher 源面不出现它。
        source = launcher_source()
        self.assertIn("getproxies()", source)
        self.assertIn("pac_configured()", source)
        for forbidden in ("setproxies", "ProxyHandler", "NO_PROXY", "winreg"):
            self.assertNotIn(forbidden, source)


class ProxyConfiguredTests(WindowCase):
    """Same widget with a system proxy present: the preselection and the warnings flip.

    getproxies() is patched too, not just the boolean: the warning names the schemes read from
    it, so without this the case only passes on a machine that happens to have an http proxy
    configured right now.
    """

    proxy_present = True

    def setUp(self):
        configured = patch.object(installer_gui.urllib.request, "getproxies",
                                  return_value={"http": "http://127.0.0.1:26502",
                                                "https": "http://127.0.0.1:26502"})
        configured.start()
        self.addCleanup(configured.stop)
        super().setUp()

    def test_a_configured_proxy_preselects_proxy(self):
        self.assertEqual(self.window.declared, "proxy")
        self.assertTrue(self.window.declare_buttons["proxy"].isChecked())

    def test_declaring_direct_against_a_configured_proxy_warns(self):
        self.window.set_declaration("direct")
        self.assertIn("已配置代理", self.window.declare_hint.text())

    def test_the_warning_names_the_configured_schemes(self):
        self.window.set_declaration("direct")
        self.assertIn("http", self.window.declare_hint.text())

    def test_the_hint_is_rendered_in_the_current_language(self):
        self.window.set_declaration("direct")
        self.window.toggle_language()
        self.assertIn("system proxy is configured", self.window.declare_hint.text())
        self.assertEqual(self.window.declare_buttons["direct"].text(), "Direct")


class ProbeEventTests(WindowCase):
    def feed(self, *events):
        for event in events:
            self.window.on_probe_event(event)

    def test_each_candidate_set_gets_its_own_row(self):
        self.window.probe["running"] = True
        self.feed({"phase": "probe_start", "set": "legacy", "kind": "file", "items": 6},
                  item(total=6), item(total=6, channel="proxy", completed=2, reachable=False,
                       error="HTTP 429"))
        text = self.window.console.toPlainText()
        self.assertIn("旧 GSV 归档", text)
        self.assertIn("ok=1/6", text)
        self.assertIn("429", text)

    def test_item_row_shows_channel_host_and_throughput(self):
        line = self.window.probe_item_line(item(seconds=2.0))
        self.assertIn("direct", line)
        self.assertIn("hf-mirror.com/a.7z", line)
        self.assertIn("32 KB/s", line)

    def test_a_zero_second_sample_is_never_turned_into_an_infinite_rate(self):
        self.assertEqual(self.window.rate_text({"bytes": 100, "seconds": 0}), "")
        self.assertEqual(self.window.rate_text({"bytes": 0, "seconds": 1.0}), "")

    def test_the_report_path_is_kept_and_shown_afterwards(self):
        self.window.probe["running"] = False
        self.feed({"phase": "probe_start", "set": "nltk", "kind": "file", "items": 2},
                  {"phase": "probe_report", "path": "verification/install/probe-1.json",
                   "items": 2, "reachable": 1, "seconds": 3.4})
        self.assertEqual(self.window.probe["report"], "verification/install/probe-1.json")
        self.assertIn("probe-1.json", self.window.console.toPlainText())

    def test_completion_summary_says_speed_and_reachability_not_content(self):
        self.window.probe.update({"running": True, "total": 50, "reachable": 33, "done": 50,
                                  "bytes_read": 2097152, "seconds": 121.6})
        self.window.on_probe_done(0, "verification/install/probe-1.json")
        summary = self.window.log.text()
        self.assertIn("33/50", summary)
        self.assertIn("2.0 MB", summary)
        self.assertIn("SHA-256", summary)

    def test_done_restores_the_buttons_it_disabled(self):
        self.window.probe["running"] = True
        self.window.on_probe_done(0, "")
        for button in (self.window.probe_button, self.window.recheck_button, self.window.verify_button):
            self.assertTrue(button.isEnabled(), button.text())
        self.assertFalse(self.window.probe_cancel_button.isEnabled())

    def test_a_failing_probe_is_reported_as_a_failure(self):
        self.window.probe["running"] = True
        self.window.on_probe_done(1, "")
        self.assertIn("退出码 1", self.window.log.text())

    def test_status_line_is_redrawn_in_the_new_language_with_live_numbers(self):
        self.window.probe.update({"running": True, "done": 7, "total": 25})
        self.window.state = {"kind": "probing", "n": 0, "component": "", "stage": ""}
        self.window.toggle_language()
        self.assertIn("Network probe: 7/25", self.window.status.text())

    def test_unreachable_sources_count_but_do_not_break_the_run(self):
        self.window.probe.update({"running": True, "sets": {}, "order": [], "total": 2})
        self.feed({"phase": "probe_start", "set": "ffmpeg", "kind": "file", "items": 2,
                   "file": "ffmpeg.zip"},
                  item(set_name="ffmpeg", total=2, reachable=False, answered=False, status=None,
                       size=0, error="timed out"),
                  item(set_name="ffmpeg", total=2, reachable=False, status=200, size=0,
                       error="ignored Range (200)"))
        self.assertEqual(self.window.probe["reachable"], 0)
        self.assertEqual(self.window.probe_row("ffmpeg")["ok"], 0)

    def test_six_single_sources_do_not_collapse_into_one_row(self):
        # Found by the real end-to-end run: every single source reports set="single", and keying the
        # rows by that name folded six records into one, showing "15/20" for a 25-item probe.
        for index in range(6):
            self.feed({"phase": "probe_start", "set": "single", "kind": "single_file",
                       "file": "asset%d.zip" % index, "items": 1})
        for _index in range(6):
            self.feed(item(set_name="single", total=1, completed=1))
        self.assertEqual(len(self.window.probe["order"]), 6)
        self.assertEqual(self.window.probe["total"], 6)
        self.assertIn("asset3.zip", self.window.console.toPlainText())

    def test_row_accounting_adds_up_to_the_real_probe_plan(self):
        # The registry comes from the production constants, so this pins the GUI's arithmetic to the
        # same plan the child process will actually run.
        from voicepack_backend import source_probe
        plan = source_probe.probe_plan()
        for entry in plan:
            urls = entry.get("probe_urls") or [entry["url"]]
            self.window.on_probe_event({"phase": "probe_start", "set": entry["set"],
                                        "kind": entry["kind"], "file": entry["file"],
                                        "items": len(urls)})
            for completed in range(1, len(urls) + 1):
                self.window.on_probe_event(item(set_name=entry["set"], total=len(urls),
                                                completed=completed))
        self.assertEqual(self.window.probe["total"], source_probe.plan_items(("direct",)))
        self.assertEqual(self.window.probe["done"], source_probe.plan_items(("direct",)))
        self.assertEqual(len(self.window.probe["order"]), len(plan))


class ProbeWorkerTests(unittest.TestCase):
    def command_of(self, lines=()):
        fake = StubPopen(lines)
        with patch.object(installer_gui.subprocess, "Popen", fake):
            worker = installer_gui.ProbeWorker(("direct",), "direct")
            worker.run()
        return fake.command, worker

    def test_command_runs_the_probe_module_with_channels_and_declaration(self):
        command, _worker = self.command_of()
        self.assertEqual(command[-4:], ["--channels", "direct", "--declared-environment", "direct"])
        self.assertIn("-m", command)
        self.assertEqual(command[command.index("-m") + 1], "voicepack_backend.source_probe")

    def test_both_channels_are_passed_as_two_flags(self):
        fake = StubPopen()
        with patch.object(installer_gui.subprocess, "Popen", fake):
            installer_gui.ProbeWorker(("direct", "proxy"), "both").run()
        self.assertEqual(fake.command.count("--channels"), 2)
        self.assertEqual([value for index, value in enumerate(fake.command)
                          if fake.command[index - 1] == "--channels"], ["direct", "proxy"])
        self.assertEqual(fake.command[-2:], ["--declared-environment", "both"])

    def test_events_are_replayed_row_by_row(self):
        lines = [json_line({"phase": "probe_start", "set": "legacy", "items": 1}),
                 json_line(item(total=1)),
                 "报告：verification/install/probe-9.json"]
        fake = StubPopen(lines)
        seen, done = [], []
        with patch.object(installer_gui.subprocess, "Popen", fake):
            worker = installer_gui.ProbeWorker(("direct",), "direct")
            worker.event.connect(seen.append)
            worker.finished_with.connect(lambda code, report: done.append((code, report)))
            worker.run()
        self.assertEqual([event["phase"] for event in seen], ["probe_start", "probe_item"])
        self.assertEqual(done, [(0, "verification/install/probe-9.json")])

    def test_a_malformed_line_becomes_text_instead_of_stopping_the_run(self):
        fake = StubPopen(["{not json", json_line(item(total=1))])
        seen = []
        with patch.object(installer_gui.subprocess, "Popen", fake):
            worker = installer_gui.ProbeWorker(("direct",), "direct")
            worker.event.connect(seen.append)
            worker.run()
        self.assertEqual(seen[0]["phase"], "text")
        self.assertEqual(seen[1]["phase"], "probe_item")

    def test_missing_interpreter_is_reported_without_spawning_anything(self):
        with patch.object(installer_gui.Path, "is_file", return_value=False):
            fake = StubPopen()
            with patch.object(installer_gui.subprocess, "Popen", fake):
                worker = installer_gui.ProbeWorker(("direct",), "direct")
                seen, done = [], []
                worker.event.connect(seen.append)
                worker.finished_with.connect(lambda code, report: done.append((code, report)))
                worker.run()
        self.assertEqual(fake.command, None)
        self.assertEqual(done, [(1, "")])
        self.assertEqual(seen[0]["phase"], "error")


class ProbeControlTests(unittest.TestCase):
    """run_probe / cancel_probe wiring, with the worker itself stubbed out."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.created = []

        def factory(channels, declared):
            stub = StubThread(channels, declared)
            self.created.append(stub)
            return stub

        patcher = patch.object(installer_gui, "ProbeWorker", factory)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.window = installer_gui.LauncherWindow()
        self.window.set_declaration("direct")

    @property
    def stub(self):
        return self.created[-1]

    def tearDown(self):
        self.window.close()
        self.app.processEvents()

    def test_run_probe_locks_the_other_actions_and_unlocks_cancel(self):
        self.window.run_probe()
        self.assertTrue(self.window.probe["running"])
        self.assertFalse(self.window.probe_button.isEnabled())
        self.assertFalse(self.window.recheck_button.isEnabled())
        self.assertFalse(self.window.install_button.isEnabled())
        self.assertTrue(self.window.probe_cancel_button.isEnabled())
        self.assertEqual(self.stub.channels, ("direct", "pac"))

    def test_clicking_probe_twice_does_not_start_a_second_reader(self):
        self.window.run_probe()
        self.window.run_probe()
        self.assertEqual(len(self.created), 1)
        self.assertIn("网络检测正在进行", self.window.log.text())

    def test_cancel_marks_and_kills_without_waiting(self):
        self.window.run_probe()
        self.window.cancel_probe()
        self.assertTrue(self.window.probe["cancelled"])
        self.assertTrue(self.stub.cancelled)
        self.assertFalse(self.window.probe_cancel_button.isEnabled())

    def test_the_cancelled_run_says_so_and_keeps_no_report(self):
        self.window.probe.update({"running": True, "cancelled": True, "done": 3, "total": 25})
        self.window.on_probe_done(0, "")
        self.assertIn("已取消", self.window.log.text())
        self.assertEqual(self.window.probe["report"], "")

    def test_close_event_kills_the_probe_tree(self):
        self.window.run_probe()
        self.stub.process = StubProcess()
        killed = []
        with patch.object(installer_gui.LauncherWindow, "kill_tree",
                          staticmethod(lambda process: killed.append(process))):
            self.window.closeEvent(QCloseEvent())
        self.assertEqual(killed, [self.stub.process])


class SourceGuardTests(unittest.TestCase):
    """Two traps this machine already proved, held out by a check instead of by memory."""

    def test_the_launcher_never_waits_synchronously_for_a_deleted_object(self):
        # waitForDeleted() blocks the GUI thread, which AGENTS.md forbids; teardown is async.
        self.assertNotIn("waitForDeleted", launcher_source())

    def test_no_argumentless_disconnect_outside_the_signal_level_form(self):
        # PySide6 6.7.3 raises TypeError for QObject.disconnect() with no arguments, in every shape.
        # The per-signal `channel.disconnect()` inside a teardown loop is the sanctioned form, so that
        # one receiver name is allowed and any other bare call is an offender.
        roots = [UI_ROOT, UI_ROOT.parent / "voicepack_backend"]
        offenders = []
        for root in roots:
            for path in sorted(root.glob("*.py")):
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if re.search(r"\.disconnect\(\s*\)", line) and "channel.disconnect()" not in line:
                        offenders.append("%s:%d %s" % (path.name, number, line.strip()))
        self.assertEqual(offenders, [])

    def test_the_probe_block_renders_in_the_current_language_on_the_next_refresh(self):
        # Existing contract for the console: a language switch rewrites the controls but leaves
        # printed history as it was; the status blocks are rebuilt on the next refresh, in the new
        # language. Asserting an immediate rewrite here would silently change that behaviour.
        with patch.object(installer_gui, "system_proxy_configured", return_value=False):
            window = installer_gui.LauncherWindow()
        try:
            window.probe["running"] = True
            window.on_probe_event({"phase": "probe_start", "set": "nltk", "kind": "file", "items": 2})
            window.on_probe_event(item(set_name="nltk", total=2))
            self.assertIn("NLTK 语言包", window.console.toPlainText())
            window.toggle_language()
            window.refresh_console()
            self.assertIn("NLTK language pack", window.console.toPlainText())
        finally:
            window.close()


def launcher_source():
    return Path(installer_gui.__file__).read_text(encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
