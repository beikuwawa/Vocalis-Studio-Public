"""Only migration owner gate/index callback, not a real project migration.

ProjectStore/ProjectOps and tiny source/target/copy directories are real. Model
manager, audio work, writer activity and release states are explicit fakes.
No copy engine, GUI, training, model or DSP is executed by either callback.
"""
import copy
import json
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_store import ProjectStore
from voicepack_service.project_ops import ProjectOps, ProjectOpsError
from voicepack_service.service_main import _ServiceState, _guard_project_migration, _commit_project_migration


class HeldTraining:
    def __init__(self, manager):
        self._task_manager = manager

    @property
    def task_manager(self):
        raise AssertionError("Migration callbacks must not access a lazy manager property")


class FakeManager:
    def __init__(self):
        self.active = set()
        self.live = False
        self.release_closes = False
        self.releases = 0
        self.rebinds = []
        self._resident = SimpleNamespace(pending_warm=None)

    def has_active(self, root):
        return Path(root).resolve() in self.active

    def has_live_session(self):
        return self.live

    def release_inference_session(self):
        self.releases += 1
        if self.release_closes:
            self.live = False
            self._resident.pending_warm = None

    def rebind_project_location(self, source, target, identity):
        self.rebinds.append((Path(source), Path(target), identity))


class MigrationCallbackTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="migration gate 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        settings = AppSettingsStore(self.root / "settings", legacy_directory=self.root / "legacy")
        self.projects = ProjectOps(ProjectStore(self.root / "recent.json", settings_store=settings))
        created = self.projects.create({"name": "Source fixture", "parent_dir": str(self.root / "projects"),
            "category": "air", "workflow": "gsv", "language": "zh", "speakers": ["Fixture Speaker"],
            "layout_version": 2})
        self.source, self.config = Path(created["path"]), created["config"]
        self.target, self.third = self.root / "Published target", self.root / "Third same ID"
        shutil.copytree(self.source, self.target)
        shutil.copytree(self.source, self.third)
        self.projects.store.record_opened(self.third, config=self.config)
        self.state = _ServiceState()
        self.state.project_ops = self.projects
        self.journal = self.root / "private_published_fixture.json"
        self.journal.write_text(json.dumps({"migration_id": "fixture_migration", "status": "published_index_pending"}), encoding="utf-8")
        self.result = {"source": str(self.source), "destination": str(self.target),
            "project_id": self.config["project_id"], "migration_id": "fixture_migration", "journal": str(self.journal)}

    def files(self):
        return {str(path.relative_to(self.root)): path.read_bytes()
            for directory in (self.source, self.target, self.third)
            for path in directory.rglob("*") if path.is_file()}

    def busy(self, call):
        with self.assertRaises(ProjectOpsError) as caught:
            call()
        self.assertEqual(caught.exception.code, "project_busy")

    def manager(self):
        manager = FakeManager()
        self.state.training_ops = HeldTraining(manager)
        return manager

    def test_no_held_manager_does_not_lazy_initialize_on_guard_or_commit(self):
        before = self.files()
        with patch("voicepack_service.service_main._training_ops", side_effect=AssertionError("no lazy training factory")), \
                patch.object(self.projects, "open", side_effect=AssertionError("no project.open fallback")):
            _guard_project_migration(self.state, self.source)
            committed = _commit_project_migration(self.state, self.result)
        self.assertIsNone(self.state.training_ops)
        self.assertEqual(committed["path"], str(self.target))
        self.assertEqual(self.files(), before)
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["status"], "completed")

    def test_source_and_current_model_work_each_block_before_release(self):
        current = self.root / "Current unrelated project"
        current.mkdir()
        self.projects.opened = {"path": current, "config": {"project_id": "current-id"}}
        manager = self.manager()
        for busy_root in (self.source, current):
            with self.subTest(root=busy_root):
                manager.active = {busy_root.resolve()}
                self.busy(lambda: _guard_project_migration(self.state, self.source))
                self.assertEqual(manager.releases, 0)

    def test_source_and_current_audio_work_each_block_without_new_coordinator(self):
        current = self.root / "Current audio project"
        current.mkdir()
        self.projects.opened = {"path": current, "config": {"project_id": "current-id"}}
        for root in (self.source, current):
            with self.subTest(root=root):
                queries = []
                def has_work(path):
                    queries.append(Path(path))
                    return Path(path) == root.resolve()
                self.state.land_ops = SimpleNamespace(_completion_context=None, _completion_jobs={},
                    _coordinator=SimpleNamespace(has_project_work=has_work))
                self.busy(lambda: _guard_project_migration(self.state, self.source))
                self.assertIn(root.resolve(), queries)
                self.assertIsNone(self.state.training_ops)

    def test_existing_writer_reference_pack_author_and_manual_activity_block(self):
        cases = (
            ("lyrics", lambda state: setattr(state.project_ops, "_lyrics_runner", SimpleNamespace(running=lambda: True))),
            ("annotation", lambda state: setattr(state, "annotation_review_ops", SimpleNamespace(_runner=SimpleNamespace(running=lambda: True)))),
            ("cards", lambda state: setattr(state, "flow_ops", SimpleNamespace(_cards_inspection=SimpleNamespace(running=lambda: True)))),
            ("reference", lambda state: setattr(state, "reference_asr_ops", SimpleNamespace(running=lambda: True))),
            ("pack", lambda state: setattr(state, "pack_ops", SimpleNamespace(session={"path": self.source}, _jobs={"fake": {}}))),
            ("author", lambda state: setattr(state, "author_ops", SimpleNamespace(session={"path": self.source}, _jobs={"fake": {}}))),
            ("manual", lambda state: setattr(state, "tools_ops", SimpleNamespace(_manual_ops=SimpleNamespace(_jobs={"fake": {"project": self.source}})))),
        )
        for label, set_busy in cases:
            with self.subTest(owner=label):
                state = _ServiceState()
                state.project_ops = SimpleNamespace(opened=self.projects.opened, _lyrics_runner=None)
                set_busy(state)
                self.busy(lambda: _guard_project_migration(state, self.source))
                self.assertIsNone(state.training_ops)

    def test_completion_stop_waits_for_existing_read_job_to_finish(self):
        class Observer:
            def __init__(self, source):
                self._completion_context = {"project_path": str(source)}
                self._completion_jobs = {"pending": {}}
                self._coordinator = None
                self.stops = 0
            def _completion_stop(self):
                self.stops += 1
                self._completion_context = None
        observer = Observer(self.source)
        self.state.air_audio_ops = observer
        self.busy(lambda: _guard_project_migration(self.state, self.source))
        self.assertEqual(observer.stops, 1)
        observer._completion_jobs.clear()  # Explicit fake termination, not a real IO fault.
        _guard_project_migration(self.state, self.source)

    def test_idle_live_release_rejects_until_actual_live_flag_disappears(self):
        manager = self.manager()
        manager.live = True
        self.busy(lambda: _guard_project_migration(self.state, self.source))
        self.assertEqual(manager.releases, 1)
        self.assertTrue(manager.live)
        manager.live = False  # Explicit fake process-tree completion.
        _guard_project_migration(self.state, self.source)
        self.assertEqual(manager.releases, 1)
        manager.live, manager.release_closes = True, True
        _guard_project_migration(self.state, self.source)
        self.assertEqual(manager.releases, 2)
        self.assertFalse(manager.live)

    def test_exact_source_target_commit_order_ignores_other_same_id_location(self):
        from voicepack_backend.project_migration import mark_migration_indexed
        before, events = self.files(), []
        manager = self.manager()
        manager.rebind_project_location = lambda *args: events.append(("rebind", *args))
        original_relocated = self.projects.store.relocated
        def relocated(*args):
            events.append(("relocated", *args))
            return original_relocated(*args)
        def indexed(result):
            events.append(("indexed", result["migration_id"]))
            return mark_migration_indexed(result)
        with patch.object(self.projects, "open", side_effect=AssertionError("no ordinary-open hook")), \
                patch.object(self.projects.store, "locations_for_id", side_effect=AssertionError("do not expand to third copy")), \
                patch.object(self.projects.store, "relocated", side_effect=relocated), \
                patch("voicepack_backend.project_migration.mark_migration_indexed", side_effect=indexed):
            committed = _commit_project_migration(self.state, self.result)
        self.assertEqual([event[0] for event in events], ["rebind", "relocated", "indexed"])
        self.assertEqual(events[0][1:], (self.source.resolve(), self.target.resolve(), self.config["project_id"]))
        self.assertEqual(events[1][1:], events[0][1:])
        self.assertEqual(committed["path"], str(self.target))
        self.assertEqual(self.projects.opened["path"], self.target)
        self.assertEqual(self.files(), before)

    def test_rollback_uses_reverse_exact_pair_without_marking_indexed(self):
        manager = self.manager()
        before = self.files()
        result = {**self.result, "source": str(self.target), "destination": str(self.source), "rollback": True}
        with patch("voicepack_backend.project_migration.mark_migration_indexed", side_effect=AssertionError("rollback must not mark")):
            _commit_project_migration(self.state, result)
        self.assertEqual(manager.rebinds, [(self.target.resolve(), self.source.resolve(), self.config["project_id"])])
        self.assertEqual(self.projects.opened["path"], self.source)
        self.assertEqual(self.files(), before)
        self.assertEqual(json.loads(self.journal.read_text(encoding="utf-8"))["status"], "published_index_pending")

    def test_index_failure_keeps_published_files_without_open_or_recopy(self):
        manager = self.manager()
        before, opened = self.files(), copy.deepcopy(self.projects.opened)
        original_journal = self.journal.read_bytes()
        with patch.object(self.projects.store, "relocated", side_effect=OSError("explicit fake index failure")), \
                patch.object(self.projects, "open", side_effect=AssertionError("no hidden project.open")), \
                patch("voicepack_backend.project_migration.mark_migration_indexed", side_effect=AssertionError("not indexed")), \
                patch("shutil.copytree", side_effect=AssertionError("no hidden recopy")), \
                patch("voicepack_backend.project_migration.execute_migration", side_effect=AssertionError("no copy engine")):
            with self.assertRaises(OSError):
                _commit_project_migration(self.state, self.result)
        self.assertEqual(manager.rebinds, [(self.source.resolve(), self.target.resolve(), self.config["project_id"])])
        self.assertEqual(self.projects.opened, opened)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.journal.read_bytes(), original_journal)

    def test_published_identity_mismatch_is_rejected_before_rebind(self):
        manager = self.manager()
        before = self.files()
        with patch.object(self.projects.store, "relocated", side_effect=AssertionError("wrong identity cannot register")):
            with self.assertRaises(ValueError):
                _commit_project_migration(self.state, {**self.result, "project_id": "different-id"})
        self.assertEqual(manager.rebinds, [])
        self.assertEqual(self.files(), before)


if __name__ == "__main__":
    unittest.main()
