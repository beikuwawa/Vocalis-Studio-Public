"""Qt + inert ZIP tests; no GSV/runtime package or model executes."""
import copy
import json
import os
import time
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QThreadPool, QUrl
from PySide6.QtWidgets import QApplication, QMessageBox

from tests import test_tool_packages as fixtures
from voicepack_backend import tool_packages as packages
from voicepack_backend.tool_paths import ToolPaths, override_tool_paths
from voicepack_ui.tool_packages_dialog import ToolPackagesDialog


class OptionalToolUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.case = fixtures.ToolPackageTests(methodName="runTest")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.paths = ToolPaths(self.case.root / "app")
        self.paths.tool_trust_path.parent.mkdir(parents=True, exist_ok=True)
        self.paths.tool_trust_path.write_text(json.dumps(self.case.index), encoding="utf-8")
        class Idle:
            _component_operation = False
            def has_active(self): return False
            def has_live_session(self): return False
        self.dialog = ToolPackagesDialog(paths=self.paths, manager=Idle())
        self.addCleanup(self.close_dialog)

    def wait(self, condition, timeout=5):
        end = time.monotonic() + timeout
        while not condition() and time.monotonic() < end:
            self.app.processEvents()
            time.sleep(.005)
        self.assertTrue(condition(), self.dialog.status.text())

    def close_dialog(self):
        self.dialog._cancel.set()
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        self.dialog.close()
        self.dialog.deleteLater()
        self.app.processEvents()

    def inspect(self):
        self.dialog.inspect_archive(self.case.archive)
        self.wait(lambda: not self.dialog._busy)

    def test_no_registry_preserves_inline_route_without_creating_directories(self):
        self.assertEqual(self.paths.gsv_root, self.paths.tool_dir / "gsv")
        self.assertFalse(self.paths.packages_root.exists())
        self.assertEqual(self.paths.runtime_python, self.paths.gsv_root / "runtime/python.exe")

    def test_registered_and_disabled_route_never_revives_inline_copy(self):
        result = self.case.install()
        self.assertEqual(self.paths.gsv_root, Path(result["root"]) / "gsv")
        packages.set_tool_enabled(self.case.packages, packages.GSV_TOOL_ID, False, trusted_sources=self.case.index)
        self.assertEqual(self.paths.gsv_root, self.paths.packages_root / "_disabled/gsv")
        self.assertFalse(self.paths.gsv_root.exists())

    def test_corrupt_optional_registry_is_unavailable_not_empty_inline(self):
        self.paths.packages_root.mkdir(parents=True)
        (self.paths.packages_root / "registry.json").write_text('{"schema_version":17}', encoding="utf-8")
        self.assertEqual(self.paths.gsv_root, self.paths.packages_root / "_disabled/gsv")
        self.assertIn("不可用", self.paths.optional_gsv_state()["reason"])

    def test_static_inspection_never_executes_or_registers(self):
        with patch("subprocess.Popen", side_effect=AssertionError("No package code execution")):
            self.inspect()
        self.assertTrue(self.dialog.install_button.isEnabled())
        self.assertIn("静态检查通过", self.dialog.status.text())
        self.assertFalse(self.paths.packages_root.exists())

    def test_unknown_source_stays_inspectable_but_cannot_install(self):
        self.dialog.trust = {"schema_version": 1, "packages": []}
        self.inspect()
        self.assertFalse(self.dialog.install_button.isEnabled())
        self.assertIn("未受信任", self.dialog.status.text())
        self.dialog.install_selected()
        self.assertFalse(self.paths.packages_root.exists())

    def test_confirmation_cancel_preserves_everything(self):
        self.inspect()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.dialog.install_selected()
        self.assertFalse(self.paths.packages_root.exists())

    def test_confirmed_install_and_logical_uninstall_use_same_backend(self):
        self.inspect()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.dialog.install_selected()
        self.wait(lambda: not self.dialog._busy)
        self.assertIn("已更新", self.dialog.status.text())
        self.assertEqual(self.dialog.tree.topLevelItemCount(), 1)
        self.dialog.tree.setCurrentItem(self.dialog.tree.topLevelItem(0))
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No):
            self.dialog.uninstall_selected()
        current = self.paths.gsv_root
        self.assertTrue(current.is_dir())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.dialog.uninstall_selected()
        self.wait(lambda: not self.dialog._busy)
        self.assertTrue(current.is_dir(), "Logical uninstall must retain component bytes")
        self.assertIn("_disabled", str(self.paths.gsv_root))

    def same_version_package(self):
        original = self.case.install()
        assets = dict(self.case.assets)
        assets["gsv/GPT_SoVITS/core.py"] = b"new inert same-version content\n"
        archive, new_index = self.case.make_package(assets=assets,
            path=self.case.root / "same-version-new-content.zip")
        index = {"schema_version": 1,
            "packages": self.case.index["packages"] + new_index["packages"]}
        self.paths.tool_trust_path.write_text(json.dumps(index), encoding="utf-8")
        return original, archive, index

    def test_same_version_second_confirmation_no_preserves_registration_and_receipt(self):
        original, archive, index = self.same_version_package()
        old_registry = (self.case.packages / packages.REGISTRY_NAME).read_bytes()
        with patch.object(packages, "_hash_stream", wraps=packages._hash_stream) as hashed:
            self.dialog.inspect_archive(archive)
            self.wait(lambda: not self.dialog._busy)
            with patch.object(QMessageBox, "question", side_effect=[
                    QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No]) as question:
                self.dialog.install_selected()
                self.wait(lambda: not self.dialog._busy and question.call_count == 2)
            self.assertEqual(hashed.call_count, 1,
                "same-version confirmation must reuse the inspected archive")
        self.assertIn("确认替换同版本内容", question.call_args_list[1].args[1])
        self.assertIn("已取消同版本替换", self.dialog.status.text())
        self.assertEqual((self.case.packages / packages.REGISTRY_NAME).read_bytes(), old_registry)
        self.assertEqual(self.case.status(index)["active"], original["package_id"])
        self.assertTrue(Path(original["root"]).is_dir())

    def test_same_version_second_confirmation_yes_reuses_hash_and_keeps_old_tree(self):
        original, archive, index = self.same_version_package()
        with patch.object(packages, "_hash_stream", wraps=packages._hash_stream) as hashed:
            self.dialog.inspect_archive(archive)
            self.wait(lambda: not self.dialog._busy)
            with patch.object(QMessageBox, "question", side_effect=[
                    QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Yes]) as question:
                self.dialog.install_selected()
                self.wait(lambda: not self.dialog._busy and self.dialog.tree.topLevelItemCount() == 2)
            self.assertEqual(question.call_count, 2)
            self.assertEqual(hashed.call_count, 1,
                "neither installation attempt may rescan the inspected archive")
        self.assertIn("确认替换同版本内容", question.call_args_list[1].args[1])
        status = self.case.status(index)
        self.assertNotEqual(status["active"], original["package_id"])
        self.assertEqual(len(status["installed_versions"]), 2)
        self.assertTrue(Path(original["root"]).is_dir())
        self.assertIn("已更新", self.dialog.status.text())

    @unittest.skipUnless(os.name == "nt", "native Windows archive sharing contract")
    def test_closing_dialog_releases_inspected_archive_write_lock(self):
        self.dialog.show()
        self.inspect()
        report = self.dialog._report
        with self.assertRaises(OSError):
            self.case.archive.open("r+b")
        self.dialog.close()
        self.app.processEvents()
        with self.case.archive.open("r+b"):
            pass
        self.assertIsNone(self.dialog._report)
        with self.assertRaises(packages.ToolPackageError):
            self.case.install(inspection=report)

    @unittest.skipUnless(os.name == "nt", "native Windows archive sharing contract")
    def test_new_inspection_releases_previous_archive_and_holds_current(self):
        self.inspect()
        old_report = self.dialog._report
        archive, index = self.case.make_package(version="new-selection")
        self.paths.tool_trust_path.write_text(json.dumps(index), encoding="utf-8")
        self.dialog.inspect_archive(archive)
        self.wait(lambda: not self.dialog._busy)
        with self.case.archive.open("r+b"):
            pass
        with self.assertRaises(OSError):
            archive.open("r+b")
        with self.assertRaises(packages.ToolPackageError):
            self.case.install(inspection=old_report)
        self.assertEqual(self.dialog._report["archive"], str(archive))

    def test_component_progress_uses_chinese_phase_labels(self):
        for phase, label in (("checking_archive", "校验中"), ("checked", "校验完成"),
                             ("extracting", "解压中"), ("checking_existing", "校验已发布内容"),
                             ("complete", "完成")):
            with self.subTest(phase=phase):
                self.dialog._progress({"phase": phase, "current_bytes": 100, "total_bytes": 200})
                self.assertIn(label, self.dialog.status.text())
                self.assertIn("100 / 200 字节", self.dialog.status.text())

    def test_active_task_guard_blocks_component_mutation(self):
        class Active:
            def has_active(self): return True
            def has_live_session(self): return False
        self.dialog.manager = Active()
        self.inspect()
        with patch.object(QMessageBox, "question", side_effect=AssertionError("Must reject before asking")):
            self.dialog.install_selected()
        self.assertIn("仍有任务", self.dialog.status.text())
        self.assertFalse(self.paths.packages_root.exists())

    def test_drag_routes_only_to_static_inspection(self):
        class Mime:
            def urls(inner): return [QUrl.fromLocalFile(str(self.case.archive))]
        class Drop:
            accepted = False
            def mimeData(inner): return Mime()
            def acceptProposedAction(inner): inner.accepted = True
        event = Drop()
        self.dialog.dropEvent(event)
        self.wait(lambda: not self.dialog._busy)
        self.assertTrue(event.accepted)
        self.assertFalse(self.paths.packages_root.exists())

    def test_readonly_completion_cannot_release_another_dialog_operation(self):
        class Manager:
            _component_operation = object()
            def has_active(self): return False
            def has_live_session(self): return False
        manager = self.dialog.manager = Manager()
        owner = manager._component_operation
        self.dialog._finished(None, "read-only inspection ended")
        self.assertIs(manager._component_operation, owner)
        self.assertFalse(self.dialog._guard_idle())

    def test_component_mutation_clears_only_pending_prewarm_and_owns_barrier(self):
        class Resident:
            pending_warm = {"old_component": True}
        class Manager:
            _component_operation = False
            _resident = Resident()
            def has_active(self): return False
            def has_live_session(self): return False
        manager = self.dialog.manager = Manager()
        self.dialog._start(lambda: {"ok": True}, lambda _: None, mutating=True)
        self.assertIs(manager._component_operation, self.dialog)
        self.assertIsNone(manager._resident.pending_warm)
        self.wait(lambda: not self.dialog._busy)
        self.assertFalse(manager._component_operation)

    def test_escape_and_done_wait_for_file_worker(self):
        release = threading.Event()
        self.dialog.show()
        self.dialog._start(lambda: release.wait(3), lambda _: None, mutating=True)
        try:
            self.dialog.reject()
            self.dialog.done(0)
            self.assertTrue(self.dialog.isVisible())
            self.assertIs(self.dialog.manager._component_operation, self.dialog)
            self.assertTrue(self.dialog._cancel.is_set())
        finally:
            release.set()
        self.wait(lambda: not self.dialog._busy)
        self.assertFalse(self.dialog.isVisible())
        self.assertFalse(self.dialog.manager._component_operation)

    def test_standalone_installer_inspects_but_cannot_change_registration(self):
        self.dialog.manager = None
        self.inspect()
        self.assertFalse(self.dialog.install_button.isEnabled())
        self.assertIn("仅静态检查", self.dialog.status.text())
        self.assertFalse(self.dialog._guard_idle())
        self.assertFalse(self.paths.packages_root.exists())

    def test_device_probe_cannot_execute_package_without_pinned_runtime(self):
        from voicepack_ui.device_controls import DeviceInventoryCoordinator, _busy
        self.case.install()
        probe=DeviceInventoryCoordinator()
        errors=[]
        probe.completed.connect(lambda k,r,e: errors.append(e))
        try:
            with override_tool_paths(self.paths), patch("voicepack_ui.device_controls.QProcess",side_effect=AssertionError("No executable allowed")):
                probe.request("v4")
                self.assertEqual(len(errors),1)
                self.assertIn("统一环境",errors[0])
            self.dialog.manager._component_operation=self.dialog
            self.assertTrue(_busy(self.dialog.manager))
        finally:
            self.dialog.manager._component_operation=False
            probe.shutdown()

    def test_inline_installer_cannot_probe_or_repair_registered_package(self):
        from voicepack_backend.setup_install import Installer, InstallError
        self.case.install()
        installer=Installer(self.paths.app_root)
        with patch("subprocess.run",side_effect=AssertionError("Must not execute old inline runtime")):
            with self.assertRaisesRegex(InstallError,"可选GSV注册记录"):
                installer.check()
            with self.assertRaisesRegex(InstallError,"可选GSV注册记录"):
                installer.plan()

    def test_missing_trust_record_does_not_launch_inert_runtime(self):
        from voicepack_backend.bundles import Bundle
        from voicepack_backend.tool_paths import require_optional_gsv_execution
        self.case.install()
        root = self.paths.gsv_root
        bundle = Bundle("fixture", root, root, self.case.root / "no-baseline.json")
        with override_tool_paths(self.paths), self.assertRaisesRegex(ValueError, "统一环境"):
            require_optional_gsv_execution(bundle, "inference", "v4")
        packages.set_tool_enabled(self.case.packages, packages.GSV_TOOL_ID, False, trusted_sources=self.case.index)
        with override_tool_paths(self.paths), self.assertRaisesRegex(ValueError, "禁用"):
            require_optional_gsv_execution(bundle, "inference", "v4")

    def test_registered_long_runtime_path_is_rejected_at_execution_gate(self):
        from voicepack_backend.bundles import Bundle
        from voicepack_backend.tool_paths import require_optional_gsv_runtime
        self.case.install()
        root = self.paths.gsv_root
        bundle = Bundle("fixture", root, root, self.case.root / "no-baseline.json")
        # Deliberately injected profile: this is a launch-boundary test, not a
        # claim that the fixture executable passed the real runtime pin.
        profile = SimpleNamespace(python=Path("C:/" + "x" * 247 + "/python.exe"))
        with override_tool_paths(self.paths), \
             patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=profile), \
             patch.object(ToolPaths, "_registered_runtime", return_value=profile), \
             self.assertRaisesRegex(ValueError, "260|较短"):
            require_optional_gsv_runtime(bundle)

    def test_registered_short_python_does_not_hide_long_native_dependency(self):
        from voicepack_backend.bundles import Bundle
        from voicepack_backend.tool_paths import require_optional_gsv_runtime
        self.case.install()
        root = self.paths.gsv_root
        bundle = Bundle("fixture", root, root, self.case.root / "no-baseline.json")
        profile = SimpleNamespace(python=Path("C:/python.exe"), directory=Path("C:/profile"),
                                  files={"runtime/" + "x" * 245 + ".dll": {}})
        with override_tool_paths(self.paths), \
             patch("voicepack_backend.runtime_profile.resolve_runtime", return_value=profile), \
             patch.object(ToolPaths, "_registered_runtime", return_value=profile), \
             self.assertRaisesRegex(ValueError, "260|较短"):
            require_optional_gsv_runtime(bundle)


if __name__ == "__main__":
    unittest.main()
