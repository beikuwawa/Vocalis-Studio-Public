"""Only the service location gate; small paths and explicit fake task owners."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.service_main import _ServiceState, _rebind_project_location


class LocationGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="位置 夹具 ")
        self.addCleanup(temporary.cleanup)
        self.old = Path(temporary.name) / "原位置"
        self.target = Path(temporary.name) / "新位置"
        self.old.mkdir()
        self.target.mkdir()
        self.state = _ServiceState()
        self.state.project_ops = SimpleNamespace(store=SimpleNamespace(locations_for_id=lambda _: [self.old]))
        self.config = {"project_id": "fixture-id", "workflow": "gsv"}

    def manager(self, *, active=False):
        calls = []
        manager = SimpleNamespace(records=lambda: [], has_active=lambda _: active,
            rebind_project_location=lambda *args: calls.append(args))
        self.state.training_ops = SimpleNamespace(_task_manager=manager)
        return calls

    def test_tools_location_never_creates_training_manager(self):
        _rebind_project_location(self.state, self.target, {**self.config, "workflow": "tools"})
        self.assertIsNone(self.state.training_ops)

    def test_existing_manager_is_rebound_only_after_idle_checks(self):
        calls = self.manager()
        _rebind_project_location(self.state, self.target, self.config)
        self.assertEqual(calls, [(self.old.resolve(), self.target.resolve(), "fixture-id")])

    def test_active_model_task_does_not_change_catalog(self):
        calls = self.manager(active=True)
        with self.assertRaises(ProjectOpsError) as error:
            _rebind_project_location(self.state, self.target, self.config)
        self.assertEqual(error.exception.code, "project_busy")
        self.assertEqual(calls, [])

    def test_tools_audio_busy_does_not_bypass_gate(self):
        self.state.land_ops = SimpleNamespace(_coordinator=SimpleNamespace(has_project_work=lambda p: p == self.old.resolve()))
        with self.assertRaises(ProjectOpsError) as error:
            _rebind_project_location(self.state, self.target, {**self.config, "workflow": "tools"})
        self.assertEqual(error.exception.code, "project_busy")
        self.assertIsNone(self.state.training_ops)

    def test_existing_author_job_keeps_its_owner(self):
        calls = self.manager()
        self.state.author_ops = SimpleNamespace(session={"path": self.old}, _jobs={"job": "save"})
        with self.assertRaises(ProjectOpsError):
            _rebind_project_location(self.state, self.target, self.config)
        self.assertEqual(calls, [])

    def test_manual_preparation_keeps_frozen_project_owner(self):
        self.state.tools_ops = SimpleNamespace(_manual_ops=SimpleNamespace(_jobs={"fixture": {"project": self.old}}))
        with self.assertRaises(ProjectOpsError):
            _rebind_project_location(self.state, self.target, {**self.config, "workflow": "tools"})


if __name__ == "__main__":
    unittest.main()
