"""Real private mapping/WAV-header/watcher checks; no models, DSP or adoption."""
import copy
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

from PySide6.QtCore import QCoreApplication

from voicepack_backend.air_voicepack import ensure_air_language
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.land_voicepack import ensure_land_store
from voicepack_backend.product_context import export_paths
from voicepack_service.project_ops import ProjectOps, ProjectOpsError
from voicepack_backend.project_store import ProjectStore
from voicepack_service.recent_completion_ops import RecentCompletionOps

_APP = QCoreApplication.instance() or QCoreApplication([])


def pcm(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        output.writeframes(b"\xb0\x04" * 800)


class RecentCompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="recent completion 中文 空格 ")
        self.root = Path(self.temp.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.projects = ProjectOps(ProjectStore(self.root / "recent.json", settings_store=settings))
        self.ops = RecentCompletionOps(self.projects)
        self.events = []
        self.ops.bind_events(lambda op, value: self.events.append((op, copy.deepcopy(value))))

    def tearDown(self):
        jobs = [job for monitor in self.ops._monitors.values() for job in monitor._jobs.values()]
        self.ops.stop_all()
        self.wait(lambda: not self.ops._loads and all(job.finished_event.is_set() for job in jobs))
        _APP.processEvents()
        self.temp.cleanup()

    def wait(self, predicate):
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            _APP.processEvents()
            if predicate():
                return
            time.sleep(.005)
        self.fail("bounded private completion check did not finish")

    def project(self, name, category="air", workflow="tools", initialize=True):
        result = self.projects.create({"name": name, "parent_dir": str(self.root / "projects"),
            "category": category, "workflow": workflow, "language": "zh",
            "speakers": ["Fixture Speaker"] if workflow == "gsv" else [],
            "lyrics_mode": "later" if category == "land" and workflow == "gsv" else "", "layout_version": 2})
        project, config = Path(result["path"]), result["config"]
        rows = []
        if initialize:
            if category == "air":
                store = ensure_air_language(project, "zh")
                part = store["languages"]["zh"]
                rows = [dict(part["items"][key], item_id=key) for key in part["order"]]
            else:
                store = ensure_land_store(project, config["project_id"])
                rows = [dict(store["items"][key], item_id=key) for key in store["order"]]
        settings, _revision = ExportSettingsStore(project).load()
        paths = export_paths(project, settings, rows, config) if rows else {}
        return project, config, rows, paths

    def watch(self, *projects, generation=1, view="home"):
        return self.ops.watch({"view_id": view, "generation": generation,
            "entries": [{"path": str(project), "project_id": config["project_id"]} for project, config in projects]})

    def latest(self, project):
        return next((payload for _op, payload in reversed(self.events)
                     if payload["path"] == str(project)), {})

    def settled(self, project, completed=None):
        value = self.latest(project)
        return value and not value["checking"] and (completed is None or value.get("completed_count") == completed)

    def files(self, project):
        return {str(path.relative_to(project)): path.read_bytes() for path in project.rglob("*") if path.is_file()}

    def test_gsv_and_tools_exact_routes_are_read_only_and_do_not_change_opened(self):
        first, a, rows, paths = self.project("GSV", workflow="gsv")
        second, b, other_rows, other_paths = self.project("Tools")
        pcm(paths[rows[0]["item_id"]])
        # A valid same-name WAV outside the exact authoritative output is ignored.
        pcm(first / "unrelated" / rows[1]["filename"])
        pcm(other_paths[other_rows[0]["item_id"]])
        before_a, before_b = self.files(first), self.files(second)
        opened = copy.deepcopy(self.projects.opened)
        with patch("voicepack_backend.air_voicepack.ensure_air_language", side_effect=AssertionError("read must not initialize")), \
                patch.object(self.projects, "open", side_effect=AssertionError("watch must not open project")):
            self.watch((first, a), (second, b))
            self.wait(lambda: self.settled(first, 1) and self.settled(second, 1))
        self.assertEqual(self.latest(first)["total"], 65)
        self.assertEqual(self.latest(second)["total"], 65)
        self.assertEqual(self.projects.opened, opened)
        self.assertEqual(self.files(first), before_a)
        self.assertEqual(self.files(second), before_b)

    def test_real_header_watcher_updates_create_replace_and_delete(self):
        project, config, rows, paths = self.project("Watcher")
        target = paths[rows[0]["item_id"]]
        self.watch((project, config))
        self.wait(lambda: self.settled(project, 0))
        pcm(target)
        self.wait(lambda: self.settled(project, 1))
        target.write_bytes(b"not a WAV container")
        self.wait(lambda: self.settled(project, 0))
        pcm(target)
        self.wait(lambda: self.settled(project, 1))
        target.unlink()
        self.wait(lambda: self.settled(project, 0))
        self.assertEqual(self.latest(project)["state"], "ready")

    def test_publication_signal_ignores_initial_load_and_replay_but_not_equal_count_replacement(self):
        project, config, rows, paths = self.project("Signal")
        target = paths[rows[0]["item_id"]]
        pcm(target)
        self.watch((project, config))
        self.wait(lambda: self.settled(project, 1))
        self.assertFalse(any(p.get("publications_changed") for _, p in self.events))
        replacement = self.root / "replacement.wav"
        pcm(replacement)
        replacement.replace(target)
        self.wait(lambda: self.settled(project, 1) and self.latest(project).get("publications_changed"))
        self.watch((project, config), generation=2)
        self.assertEqual(self.latest(project)["generation"], 2)
        self.assertFalse(self.latest(project).get("publications_changed"))
        target.unlink()
        self.wait(lambda: self.settled(project, 0))
        self.assertTrue(self.latest(project)["publications_changed"])

    def test_land_uses_existing_group_mapping_without_initializing_or_adopting(self):
        project, config, rows, paths = self.project("Land", category="land")
        pcm(paths[rows[0]["item_id"]])
        before = self.files(project)
        with patch("voicepack_backend.land_voicepack.ensure_land_store", side_effect=AssertionError("read must not initialize")):
            self.watch((project, config))
            self.wait(lambda: self.settled(project, 1))
        self.assertEqual(self.latest(project)["total"], len(rows))
        self.assertEqual(self.files(project), before)

    def assert_uninitialized(self, project, config, expected):
        before = self.files(project)
        with patch("voicepack_backend.air_voicepack.ensure_air_language", side_effect=AssertionError("no default fill")), \
                patch("voicepack_backend.land_voicepack.ensure_land_store", side_effect=AssertionError("no default fill")):
            self.watch((project, config))
            self.wait(lambda: self.settled(project))
        result = self.latest(project)
        self.assertEqual(result["state"], expected)
        self.assertIsNone(result["total"])
        self.assertIsNone(result["completed_count"])
        if expected == "unknown":
            self.assertTrue(result["errors"]["context"])
        else:
            self.assertEqual(result["errors"], {})
        self.assertEqual(self.files(project), before)

    def test_uninitialized_authority_is_unknown_null_not_zero_over_zero(self):
        for category in ("air", "land"):
            with self.subTest(category=category):
                project, config, *_ = self.project(category, category, "gsv", initialize=False)
                self.assert_uninitialized(project, config, "unknown")

    def test_uninitialized_tools_report_empty_slots_with_or_without_mapping_file(self):
        from voicepack_backend.project_paths import project_descriptor_path

        for category in ("air", "land"):
            project, config, *_ = self.project(category, category, "tools", initialize=False)
            descriptor = project_descriptor_path(project)
            legacy = self.root / ("descriptor-only-" + category)
            dest = legacy / descriptor.relative_to(project)
            dest.parent.mkdir(parents=True)
            shutil.copy2(descriptor, dest)
            for path in (project, legacy):
                with self.subTest(category=category, path=path.name):
                    self.assert_uninitialized(path, config, "tool_uninitialized")

    def test_corrupt_land_tool_mapping_is_unknown(self):
        from voicepack_backend.land_voicepack import land_lyrics_path
        from voicepack_backend.storage import read_json, write_json

        for defect in ("unreadable", "incomplete", "wrong_owner"):
            with self.subTest(defect=defect):
                project, config, *_ = self.project(defect, "land", "tools", initialize=False)
                path = land_lyrics_path(project)
                if defect == "unreadable":
                    path.write_bytes(b"{")
                elif defect == "incomplete":
                    write_json(path, dict(read_json(path), initialized=True))
                else:
                    write_json(path, dict(read_json(path), project_id="another-project"))
                self.assert_uninitialized(project, config, "unknown")

    def test_stop_rejects_late_load_and_old_stop_does_not_stop_new_generation(self):
        from voicepack_service.recent_completion_ops import load_product_context
        project, config, _rows, _paths = self.project("Late context")
        entered, release = threading.Event(), threading.Event()
        def blocked(*args):
            entered.set()
            release.wait(timeout=5)
            return load_product_context(*args)
        with patch("voicepack_service.recent_completion_ops.load_product_context", side_effect=blocked):
            self.watch((project, config), generation=1)
            self.wait(entered.is_set)
            self.assertTrue(self.ops.stop({"view_id": "home", "generation": 1})["stopped"])
            count = len(self.events)
            release.set()
            self.wait(lambda: not self.ops._loads)
            self.assertEqual(len(self.events), count)
        self.watch((project, config), generation=2)
        self.assertFalse(self.ops.stop({"view_id": "home", "generation": 1})["stopped"])
        self.wait(lambda: self.settled(project, 0))
        self.assertEqual(self.latest(project)["generation"], 2)

    def test_same_id_copies_have_separate_actual_counts(self):
        project, config, rows, paths = self.project("Copy origin")
        pcm(paths[rows[0]["item_id"]])
        target = self.root / "Independent location 同ID"
        shutil.copytree(project, target)
        target_settings, _ = ExportSettingsStore(target).load()
        target_paths = export_paths(target, target_settings, rows, config)
        target_paths[rows[0]["item_id"]].unlink()
        before_original, before_copy = self.files(project), self.files(target)
        self.watch((project, config), (target, config))
        self.wait(lambda: self.settled(project, 1) and self.settled(target, 0))
        self.assertEqual(self.files(project), before_original)
        self.assertEqual(self.files(target), before_copy)

    def test_removing_and_restoring_one_target_keeps_other_watcher_and_count(self):
        a, ac, _, _ = self.project("First")
        b, bc, rows, paths = self.project("Other")
        pcm(paths[rows[0]["item_id"]])
        self.watch((a, ac), (b, bc))
        self.wait(lambda: self.settled(a, 0) and self.settled(b, 1))
        watcher = self.ops._monitors[b, bc["project_id"]]
        self.watch((b, bc), generation=2)
        self.assertTrue(self.settled(b, 1))
        self.watch((a, ac), (b, bc), generation=3)
        self.wait(lambda: self.settled(a, 0))
        self.assertIs(self.ops._monitors[b, bc["project_id"]], watcher)
        self.assertTrue(self.settled(b, 1))
        self.assertEqual(self.latest(b)["generation"], 3)

    @unittest.skipUnless(os.name == "nt", "Windows path casing")
    def test_results_keep_the_displayed_path_spelling(self):
        project, config, _, _ = self.project("MixedCase")
        displayed = project.with_name("MIXEDCASE")
        self.watch((displayed, config))
        self.wait(lambda: self.settled(displayed, 0))

    def test_bound_and_wrong_identity_do_not_write_or_select(self):
        project, config, _rows, _paths = self.project("Identity")
        with self.assertRaises(ProjectOpsError):
            self.ops.watch({"view_id": "home", "generation": 1, "entries": [{}] * 6})
        before = self.files(project)
        self.ops.watch({"view_id": "home", "generation": 2,
            "entries": [{"path": str(project), "project_id": "different-identity"}]})
        self.wait(lambda: self.latest(project).get("state") == "unknown")
        self.assertIsNone(self.latest(project)["total"])
        self.assertEqual(self.files(project), before)


if __name__ == "__main__":
    unittest.main()
