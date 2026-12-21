"""Stage 4B: the source-order panel turns a probe report into a confirmed selection file.

The panel edits in memory and only touches disk through one confirmed action, so the cases below
check three things: the tree shows what the report measured (including the difference between
"unreachable" and "never probed"), manual edits survive into the written document, and that document
is accepted by the frozen reader in ``source_selection`` without a single warning.

``installer_gui.ROOT`` is redirected at a temporary directory wherever a file could be written, so no
test here can leave anything in the real verification/install folder.
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from voicepack_backend import source_selection
from voicepack_ui import installer_gui

MIRROR = "https://hf-mirror.com/repo"
ORIGIN = "https://huggingface.co/repo"
NOW = datetime(2026, 10, 12, 12, 0, 0, tzinfo=timezone.utc)


def probe_result(url, channel, reachable=True, seconds=1.0, size=65536, status=206, error=None):
    return {"url": url, "channel": channel, "reachable": reachable, "answered": status is not None,
            "status": status, "range_ok": reachable, "bytes": size if reachable else 0,
            "seconds": seconds, "error": error}


def build_report(sets, channels=("direct", "proxy"), declared="both", generated=None):
    return {"schema_version": 1,
            "generated_at": (generated or NOW).isoformat(),
            "declared_environment": declared,
            "limits": {"byte_cap": 65536, "socket_timeout": 5.0, "item_deadline": 8.0,
                       "channels": list(channels)},
            "sets": sets, "summary": {"items": 0, "reachable": 0}}


def hf_set(rows, identity=(ORIGIN, MIRROR)):
    return {"set": "hf-whisper", "kind": "file", "file": "model.bin", "registered_size": 65536,
            "sites": "deployment.py publish_whisper", "identity": list(identity),
            "fingerprint": source_selection.set_fingerprint(list(identity)), "results": rows}


class PanelCase(unittest.TestCase):
    """A window whose ROOT is a throwaway directory, plus a report on disk to load."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="sources_ui_")
        self.root = Path(self.temporary.name)
        (self.root / "verification/install").mkdir(parents=True)
        self.patcher = patch.object(installer_gui, "ROOT", self.root)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.app = QApplication.instance() or QApplication([])
        with patch.object(installer_gui, "system_proxy_configured", return_value=False):
            self.window = installer_gui.LauncherWindow()
        self.addCleanup(self.window.close)

    def tearDown(self):
        self.temporary.cleanup()

    def write_report(self, report, name="probe-20261012-120000-1.json"):
        path = self.root / "verification/install" / name
        path.write_text(json.dumps(report, ensure_ascii=False), encoding="utf-8")
        return path

    def fast_mirror_report(self, channels=("direct", "proxy"), declared="both"):
        return build_report([hf_set([
            probe_result(ORIGIN + "/model.bin", "direct", seconds=5.0, status=None,
                         reachable=False, error="timed out"),
            probe_result(ORIGIN + "/model.bin", "proxy", seconds=2.0),
            probe_result(MIRROR + "/model.bin", "direct", seconds=0.5),
            probe_result(MIRROR + "/model.bin", "proxy", seconds=0.7)])], channels=channels,
            declared=declared)

    def select_row(self, identity, channel):
        for index in range(self.window.src_tree.topLevelItemCount()):
            parent = self.window.src_tree.topLevelItem(index)
            for child in range(parent.childCount()):
                item = parent.child(child)
                data = item.data(0, Qt.UserRole)
                if data.get("identity") == identity and data.get("channel") == channel:
                    self.window.src_tree.setCurrentItem(item)
                    return item
        raise AssertionError("row not found: %s %s" % (identity, channel))

    def rows(self):
        return self.window.source_sets[0]["rows"]


class LoadingTests(PanelCase):
    def test_panel_starts_empty_and_locked(self):
        self.assertEqual(self.window.source_sets, [])
        self.assertFalse(self.window.src_buttons["src_write"].isEnabled())
        self.assertFalse(self.window.src_buttons["src_move_up"].isEnabled())
        self.assertIn("还没有探测结果", self.window.src_status.text())

    def test_loading_a_report_fills_one_row_per_source_and_channel(self):
        path = self.write_report(self.fast_mirror_report())
        self.assertTrue(self.window.load_probe_report(path))
        # 每个身份占 VALID_CHANNELS 三行；pac 未出现在报告里时显示「未探测」而不是缺席。
        self.assertEqual([row["channel"] for row in self.rows()],
                         ["direct", "proxy", "pac", "direct", "proxy", "pac"])
        text = self.window.src_tree.topLevelItem(0).child(0).text(0)
        self.assertEqual(text, "hf-whisper")
        self.assertIn("个候选集合", self.window.src_status.text())

    def test_the_measured_order_is_applied_not_the_report_order(self):
        path = self.write_report(self.fast_mirror_report())
        self.window.load_probe_report(path)
        self.assertEqual(self.window.source_sets[0]["order"], [MIRROR, ORIGIN])

    def test_unreachable_and_unprobed_are_different_cells(self):
        path = self.write_report(self.fast_mirror_report(channels=("direct",), declared="direct"))
        self.window.load_probe_report(path)
        cells = {(row["identity"], row["channel"]): row for row in self.rows()}
        self.assertIn("不可达", self.window._source_row_text(
            self.window.source_sets[0], cells[(ORIGIN, "direct")], False)[4])
        self.assertEqual(self.window._source_row_text(
            self.window.source_sets[0], cells[(MIRROR, "proxy")], False)[4], "未探测")

    def test_a_missing_file_is_reported_not_raised(self):
        self.assertFalse(self.window.load_probe_report(self.root / "absent.json"))
        self.assertIn("No such file", self.window.src_status.text())

    def test_a_file_that_is_not_json_is_reported_not_raised(self):
        path = self.root / "verification/install/probe-broken.json"
        path.write_text("{oops", encoding="utf-8")
        self.assertFalse(self.window.load_probe_report(path))
        self.assertIn("[warn]", self.window.src_status.text())

    def test_the_report_is_read_only(self):
        path = self.write_report(self.fast_mirror_report())
        before = path.read_bytes()
        self.window.load_probe_report(path)
        self.assertEqual(path.read_bytes(), before)

    def test_a_stale_report_says_the_downloaders_would_ignore_it(self):
        # The reader drops a selection file older than 7 days; the panel must say the same thing
        # before the user spends time arranging an order that will never be read.
        old = datetime.now(timezone.utc) - timedelta(days=20)
        path = self.write_report(build_report([hf_set([probe_result(MIRROR + "/model.bin", "direct")])],
                                              channels=("direct",), declared="direct", generated=old))
        self.window.load_probe_report(path)
        self.assertIn("超过 7 天", self.window.src_status.text())

    def test_reload_takes_the_newest_report_by_name_time(self):
        self.write_report(self.fast_mirror_report(), name="probe-20261012-110000-1.json")
        newest = self.write_report(self.fast_mirror_report(), name="probe-20261012-120000-2.json")
        os.utime(str(self.root / "verification/install/probe-20261012-110000-1.json"), (1, 1))
        os.utime(str(newest), (5, 5))
        self.window.reload_latest_report()
        self.assertEqual(self.window.source_report["path"], str(newest))

    def test_a_stale_fingerprint_warns_instead_of_filling_an_empty_row(self):
        # Also pins the status line: an empty panel used to fall back to "还没有探测结果", which hid
        # the reason every set had been refused.
        broken = hf_set([probe_result(MIRROR + "/model.bin", "direct")])
        broken["fingerprint"] = "a" * 64
        path = self.write_report(build_report([broken], channels=("direct",), declared="direct"))
        self.assertTrue(self.window.load_probe_report(path))
        self.assertEqual(self.window.source_sets, [])
        self.assertIn("identity 与指纹不一致", self.window.src_status.text())


class EditingTests(PanelCase):
    def loaded(self):
        self.window.load_probe_report(self.write_report(self.fast_mirror_report()))

    def test_moving_a_source_up_swaps_it_and_renumbers(self):
        self.loaded()
        self.select_row(ORIGIN, "direct")
        self.window.move_source_up()
        self.assertEqual(self.window.source_sets[0]["order"], [ORIGIN, MIRROR])
        ranks = {row["identity"]: row["rank"] for row in self.rows()}
        self.assertEqual(ranks, {ORIGIN: 0, MIRROR: 1})

    def test_moving_past_the_end_is_a_no_op(self):
        self.loaded()
        self.select_row(MIRROR, "direct")
        self.window.move_source_up()
        self.window.move_source_up()
        self.assertEqual(self.window.source_sets[0]["order"], [MIRROR, ORIGIN])

    def test_choosing_a_channel_repins_that_source(self):
        self.loaded()
        self.select_row(MIRROR, "proxy")
        self.window.use_row_channel()
        self.assertEqual(self.window.source_sets[0]["channels"][MIRROR], "proxy")
        preferred = [row for row in self.rows() if row["preferred"] and row["identity"] == MIRROR]
        self.assertEqual([row["channel"] for row in preferred], ["proxy"])

    def test_choosing_an_unprobed_channel_says_so(self):
        self.window.load_probe_report(self.write_report(
            self.fast_mirror_report(channels=("direct",))))
        self.select_row(MIRROR, "proxy")
        self.window.use_row_channel()
        self.assertIn("该通道本次未探测", self.window.src_status.text())

    def test_reset_restores_the_probe_order(self):
        self.loaded()
        self.select_row(ORIGIN, "direct")
        self.window.move_source_up()
        self.window.reset_source_order()
        self.assertEqual(self.window.source_sets[0]["order"], [MIRROR, ORIGIN])
        self.assertIn("已恢复", self.window.src_status.text())

    def test_edits_need_a_selected_row(self):
        self.loaded()
        self.window.src_tree.setCurrentItem(self.window.src_tree.topLevelItem(0))
        self.window.move_source_up()
        self.assertIn("先在右侧选中一个候选行", self.window.src_status.text())


class WritingTests(PanelCase):
    def loaded(self):
        self.window.load_probe_report(self.write_report(self.fast_mirror_report()))

    def test_writing_is_confirmed_and_lands_on_the_contract_path(self):
        self.loaded()
        target = self.root / installer_gui.SELECTION_RELATIVE
        self.assertFalse(target.exists())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.window.write_selection_file()
        self.assertTrue(target.is_file())
        document = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(document["schema_version"], source_selection.SCHEMA_VERSION)
        key = source_selection.set_fingerprint([ORIGIN, MIRROR])
        self.assertEqual(document["selections"][key]["order"], [MIRROR, ORIGIN])
        self.assertEqual(document["selections"][key]["channels"][MIRROR], "direct")

    def test_declining_the_confirm_writes_nothing(self):
        self.loaded()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            self.window.write_selection_file()
        self.assertFalse((self.root / installer_gui.SELECTION_RELATIVE).exists())
        self.assertIn("未写入", self.window.log.text())

    def test_the_written_file_is_accepted_by_the_reader_with_no_warning(self):
        # The downloaders read the file through source_selection.load(); a warning there means the
        # panel produced something they will partly ignore, which is the failure this test exists for.
        self.loaded()
        self.select_row(MIRROR, "proxy")
        self.window.use_row_channel()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.window.write_selection_file()
        target = self.root / installer_gui.SELECTION_RELATIVE
        messages = []
        # now is left to the real clock: the panel stamps created_at with the real time, so reading
        # it back with a fixed fixture date would trip the contract's "future timestamp" rule.
        selection = source_selection.load(target, warn=messages.append)
        self.assertEqual(messages, [])
        self.assertEqual(selection.order_for([ORIGIN, MIRROR]), [MIRROR, ORIGIN])
        self.assertEqual(selection.channel_for(MIRROR + "/model.bin"), "proxy")
        self.assertEqual(selection.unmatched({source_selection.set_fingerprint([ORIGIN, MIRROR])}), [])

    def test_a_deactivated_selection_leaves_the_default_order_alone(self):
        self.loaded()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.window.write_selection_file()
        source_selection.deactivate()
        self.assertEqual(source_selection.reorder([ORIGIN, MIRROR]), [ORIGIN, MIRROR])
        self.assertIsNone(source_selection.active_opener())

    def test_the_written_summary_separates_reordering_from_channel_pinning(self):
        # One set changes the try order, the other keeps it and only fixes the transport; saying
        # "N sets differ from the built-in order" would overstate the second case.
        stays = "https://example.test/stable/repo"
        second = {"set": "ffmpeg", "kind": "file", "file": "ffmpeg.zip", "registered_size": 65536,
                  "sites": "deploy_ffmpeg.py download_archive", "identity": [stays],
                  "fingerprint": source_selection.set_fingerprint([stays]),
                  "results": [probe_result(stays, "direct", seconds=0.4),
                              probe_result(stays, "proxy", seconds=3.0)]}
        fixture = build_report([hf_set([
            probe_result(ORIGIN + "/model.bin", "direct", seconds=4.0),
            probe_result(ORIGIN + "/model.bin", "proxy", seconds=3.0),
            probe_result(MIRROR + "/model.bin", "direct", seconds=0.5),
            probe_result(MIRROR + "/model.bin", "proxy", seconds=5.0)]), second])
        self.window.load_probe_report(self.write_report(fixture))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.window.write_selection_file()
        text = self.window.src_status.text()
        self.assertIn("2 个集合", text)
        self.assertIn("1 个改了尝试顺序", text)

    def test_the_install_flag_follows_the_checkbox(self):
        self.assertEqual(self.window.install_arguments(), [])
        self.window.src_apply_check.setChecked(True)
        self.assertEqual(self.window.install_arguments(), ["--use-probe"])

    def test_the_apply_checkbox_is_off_by_default(self):
        # Turning the selection on silently would change an install nobody asked to change.
        self.assertFalse(self.window.src_apply_check.isChecked())


class ProbeHandoffTests(PanelCase):
    def test_a_finished_probe_fills_the_panel_without_writing_anything(self):
        path = self.write_report(self.fast_mirror_report())
        report = json.loads(path.read_text(encoding="utf-8"))
        window = self.window
        window.probe.update({"running": True, "report": str(path), "total": 4, "reachable": 3,
                             "bytes_read": 262144, "seconds": 8.2})
        for entry in report["sets"]:
            urls = [row["url"] for row in entry["results"]]
            window.on_probe_event({"phase": "probe_start", "set": entry["set"],
                                  "kind": entry["kind"], "file": entry["file"], "items": len(urls)})
            for completed, url in enumerate(urls, 1):
                row = dict(entry["results"][completed - 1])
                window.on_probe_event({**row, "phase": "probe_item", "set": entry["set"],
                                       "completed": completed, "total": len(urls)})
        window.on_probe_done(0, str(path))
        self.assertEqual(window.source_sets[0]["order"], [MIRROR, ORIGIN])
        self.assertEqual(window.tabs.currentIndex(), 0)
        self.assertFalse((self.root / installer_gui.SELECTION_RELATIVE).exists())


class PacDeclarationTests(unittest.TestCase):
    """PAC 模式必须被「看见」：预选声明、一句提示、通道文案，外加声明→通道映射本身。

    全部通过注入驱动（system_proxy_configured / pac_configured 都打桩），
    不依赖本机真实的注册表代理状态。
    """

    def setUp(self):
        self.app = QApplication.instance() or QApplication([])

    def window(self, proxy, pac):
        # 打在底层两个读取上而不是 mock 掉 system_proxy_configured 本身：
        # 这样「getproxies 看不见 PAC、pac_configured 补上」的真实集成路径会被走到。
        getproxies_patch = patch.object(installer_gui.urllib.request, "getproxies",
                                        return_value={"http": "http://x:1"} if proxy else {})
        pac_patch = patch.object(installer_gui.proxy_channels, "pac_configured", return_value=pac)
        with getproxies_patch, pac_patch:
            window = installer_gui.LauncherWindow()
        self.addCleanup(window.close)
        return window

    def test_every_declaration_probes_pac_on_top_of_itself(self):
        # pac 是发现式通道，不属于声明：三种声明都自动附带；机器没配时由后端安静缺席。
        self.assertEqual(installer_gui.DECLARATION_CHANNELS,
                         {"direct": ("direct", "pac"), "proxy": ("proxy", "pac"),
                          "both": ("direct", "proxy", "pac")})

    def test_pac_mode_is_seen_by_the_hint_and_preselects_proxy(self):
        # 修正前的行为：getproxies() 读不到 AutoConfigURL → 默认落 both，且两条 mismatch
        # 提示都不命中——Watt 正常工作而界面说所有源不可达，用户看不到任何提示。
        window = self.window(proxy=False, pac=True)
        self.assertTrue(window.pac_present)
        self.assertEqual(window.declared, "proxy")
        self.assertIn("PAC", window.declare_hint.text())

    def test_without_pac_nothing_changes(self):
        window = self.window(proxy=False, pac=False)
        self.assertFalse(window.pac_present)
        self.assertEqual(window.declared, "both")
        self.assertNotIn("PAC", window.declare_hint.text())

    def test_the_pac_channel_label_is_translated(self):
        window = self.window(proxy=False, pac=False)
        self.assertEqual(window.channel_label("pac"), "PAC 代理")
        window.toggle_language()
        self.assertEqual(window.channel_label("pac"), "pac")

    def test_both_text_tables_carry_the_new_keys(self):
        for key in ("channel_pac", "declare_pac_found"):
            self.assertIn(key, installer_gui.ZH)
            self.assertIn(key, installer_gui.EN)
        self.assertIn("PAC", installer_gui.ZH["declare_pac_found"])
        self.assertIn("pac", installer_gui.EN["channel_pac"])


if __name__ == "__main__":
    unittest.main()
