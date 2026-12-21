"""Packaging IPC projections using isolated JSON and explicit job spies.

No product audit, directory scan, FMOD build, author export, models or audio DSP
runs here. Coordinator results are fixtures, not real packaging acceptance.
"""
import copy
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.storage import write_json
from voicepack_service.pack_ops import PackOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class RecordingCoordinator:
    def __init__(self):
        self.requests, self.pending = [], {}

    def start(self, arguments):
        self.requests.append(copy.deepcopy(arguments))
        key = "pack_fixture_%s" % len(self.requests)
        self.pending[key] = threading.Event()
        return key


class FixturePackOps(PackOps):
    def _load_association(self):
        # Association disk validation is an existing backend's responsibility.
        self.fmod = self._empty_fmod()


class PackagingRestoreContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="packaging 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name) / "虚构 项目"
        self.project.mkdir()
        self.config = {"schema_version": 1, "project_id": "packaging_fixture",
                       "category": "air", "language": "zh", "workflow": "tools",
                       "name": "虚构", "speakers": []}
        write_json(self.project / "project.json", self.config)
        self.projects = ProjectOps()
        self.projects.opened = {"path": self.project, "config": self.config}
        self.coordinator = RecordingCoordinator()
        self.ops = FixturePackOps(self.projects, coordinator=self.coordinator)
        self.ops.open_session(str(self.project), project_id=self.config["project_id"])
        self.events = []
        self.ops.bind_events(lambda op, data: self.events.append((op, copy.deepcopy(data))))

    def scope(self, **extra):
        return {"project_id": self.config["project_id"], "project_path": str(self.project),
                "language": self.ops.session["language"], **extra}

    def assert_code(self, code, operation, *args, **kwargs):
        with self.assertRaises(ProjectOpsError) as caught:
            operation(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)

    def seed_audit(self):
        items = [{"item_id": "slot_%s" % i, "status": "ready" if i < 3 else "missing",
                  "section": "crew" if i < 35 else "information",
                  "category": "driver" if i < 35 else "information",
                  "trigger": "trigger_%s" % i, "filename": "trigger_%s.wav" % i,
                  "expected_path": str(self.project / "all" / ("trigger_%s.wav" % i)),
                  "current_path": "", "message": "aligned" if i < 3 else "missing_file"}
                 for i in range(70)]
        issues = copy.deepcopy(items[3:])
        issues.append({"status": "extra", "section": "", "category": "", "trigger": "extra",
                       "current_path": str(self.project / "all" / "extra.wav"), "message": "extra_file"})
        result = {"signature": "audit_fixture", "items": items, "issues": issues,
                  "total": 70, "ready": 3, "alignment_ok": False, "language": "zh",
                  "groups": [{"section": "crew", "category": "driver", "total": 35, "ready": 3}]}
        self.ops._apply_result("check_products", result)
        return result

    def test_air_active_language_is_shallow_and_preserves_descriptor(self):
        before = (self.project / "project.json").read_bytes()
        self.seed_audit()
        snapshot = self.ops.open_session(str(self.project), project_id=self.config["project_id"], language="en")
        self.assertEqual(snapshot["language"], "en")
        self.assertEqual(snapshot["project_id"], self.config["project_id"])
        self.assertEqual(self.config["language"], "zh")
        self.assertEqual(before, (self.project / "project.json").read_bytes())
        self.assertEqual(snapshot["audit"]["signature"], "")
        self.assertEqual(self.coordinator.requests, [])
        self.assert_code("bad_params", self.ops.open_session, str(self.project), language="all_ja")

    def test_land_ignores_air_language_override_and_does_not_make_container(self):
        self.ops.session = None
        self.config.update(category="land", language="自定义生成语种")
        snapshot = self.ops.open_session(str(self.project), language="en")
        self.assertEqual(snapshot["language"], "自定义生成语种")
        self.assertNotIn("languages", self.ops.session["config"])
        self.assertFalse(snapshot["external"]["applicable"])

    def test_same_context_is_read_only_but_busy_language_switch_rejected(self):
        self.seed_audit()
        job = self.ops.audit()
        self.assertEqual(self.ops.open_session(str(self.project))["audit"]["signature"], "audit_fixture")
        self.assert_code("pack_job_active", self.ops.open_session, str(self.project), language="jp")
        self.assertEqual(self.ops.session["language"], "zh")
        self.assertEqual(self.coordinator.requests[0]["operation"], "check_products")
        self.assertEqual(job["project_id"], self.config["project_id"])

    def test_rows_full_snapshot_paging_filters_and_stable_keys_no_rescan(self):
        self.seed_audit()
        self.assertEqual(len(self.ops.snapshot()["audit"]["issues"]), 40)
        first = self.ops.audit_rows(self.scope(expected_signature="audit_fixture", mode="all", limit=20))
        second = self.ops.audit_rows(self.scope(expected_signature="audit_fixture", mode="all", offset=20, limit=20))
        self.assertEqual((first["total"], first["matched"], first["issue_count"]), (71, 71, 68))
        self.assertEqual(len({row["row_key"] for row in first["items"] + second["items"]}), 40)
        self.assertEqual(first["items"][0]["row_key"], self.ops.audit_rows(
            self.scope(expected_signature="audit_fixture", mode="all", limit=1))["items"][0]["row_key"])
        radio = self.ops.audit_rows(self.scope(expected_signature="audit_fixture", mode="all",
            section="radio", category="information"))
        self.assertEqual(radio["matched"], 35)
        self.assertEqual(radio["items"][0]["section"], "information")
        self.assertEqual(radio["items"][0]["display_section"], "radio")
        issues = self.ops.audit_rows(self.scope(expected_signature="audit_fixture", offset=40))
        self.assertEqual((issues["total"], issues["returned"], issues["truncated"]), (68, 28, False))
        self.assertEqual(self.coordinator.requests, [])

    def test_rows_reject_stale_context_signature_and_unbounded_page(self):
        self.seed_audit()
        for extra in ({"language": "jp"}, {"project_id": "other"}, {"project_path": "other"},
                      {"expected_signature": "old"}):
            self.assert_code("pack_not_ready", self.ops.audit_rows,
                self.scope(expected_signature="audit_fixture", **extra) if "expected_signature" not in extra
                else self.scope(**extra))
        self.assert_code("bad_params", self.ops.audit_rows,
            self.scope(expected_signature="audit_fixture", limit=401))
        self.assert_code("bad_params", self.ops.audit_rows,
            self.scope(expected_signature="audit_fixture", offset=-1))

    def seed_distribution(self):
        result = {"input_signature": "distribution_fixture", "source_root": str(self.project / "all"),
                  "ok": True, "already_satisfied": False,
                  "issues": [{"code": "registered_export_conflict", "trigger_id": "trigger_4"}],
                  "targets": [{"name": "betty", "path": str(self.project / "betty"), "expected": 2,
                    "missing": [{"filename": "trigger_4.wav", "source_path": str(self.project / "all" / "trigger_4.wav"),
                                 "path": str(self.project / "betty" / "trigger_4.wav"), "trigger_id": "trigger_4"}],
                    "overwrites": [{"filename": "trigger_5.wav", "path": str(self.project / "betty" / "trigger_5.wav")}],
                    "unchanged": [], "extras": [{"filename": "unrelated.wav", "path": str(self.project / "betty" / "unrelated.wav")}]}]}
        self.ops._apply_result("preview_air_distribution", result)

    def test_distribution_details_use_frozen_plan_and_complete_paths(self):
        self.assertFalse(self.ops.snapshot()["external"]["available"])
        self.seed_distribution()
        result = self.ops.distribution_details(self.scope(expected_input_signature="distribution_fixture", limit=1))
        self.assertEqual((result["total"], result["returned"], result["truncated"]), (3, 1, True))
        self.assertEqual(result["items"][0]["source_path"], str(self.project / "all" / "trigger_4.wav"))
        self.assertEqual(result["targets"][0]["path"], str(self.project / "betty"))
        extra = self.ops.distribution_details(self.scope(expected_input_signature="distribution_fixture", kind="extras"))
        self.assertEqual(extra["items"][0]["filename"], "unrelated.wav")
        self.assertTrue(self.ops.snapshot()["external"]["available"])
        self.assertEqual(self.coordinator.requests, [])
        self.assert_code("pack_not_ready", self.ops.distribution_details,
            self.scope(expected_input_signature="old"))

    def test_external_confirmation_defaults_to_no_and_original_arguments_frozen(self):
        result = self.ops.external_preview(self.scope())
        self.assertEqual(self.coordinator.requests[-1]["operation"], "preview_external_products")
        self.ops._on_finished(result["job_id"], {"input_signature": "external_fixture", "ok": True,
            "receipts": [{"trigger_id": "trigger_4", "filename": "trigger_4.wav",
                          "path": str(self.project / "all" / "trigger_4.wav")}], "issues": []}, "")
        self.assertEqual(self.ops.snapshot()["external"]["receipt_count"], 1)
        self.assertFalse(self.ops.external_apply("external_fixture")["applied"])
        self.assertEqual(len(self.coordinator.requests), 1)
        self.assert_code("pack_not_ready", self.ops.external_apply, "old", confirmed=True)
        result = self.ops.external_apply("external_fixture", confirmed=True, payload=self.scope())
        request = self.coordinator.requests[-1]
        self.assertEqual((request["operation"], request["language"], request["expected_signature"]),
                         ("accept_external_products", "zh", "external_fixture"))
        self.assertEqual(request["config"]["language"], "zh")
        self.assert_code("pack_job_active", self.ops.external_apply, "external_fixture", confirmed=True)
        self.ops._on_finished(result["job_id"], {"status": "accepted", "accepted": 1}, "")
        self.assertEqual(self.coordinator.requests[-1]["operation"], "check_products")

    def test_external_preview_uses_active_language_and_cancel_keeps_state_idle(self):
        self.ops.open_session(str(self.project), language="en")
        self.assert_code("pack_not_ready", self.ops.external_preview, self.scope(language="zh"))
        job = self.ops.external_preview(self.scope())
        self.assertEqual(self.coordinator.requests[-1]["language"], "en")
        self.ops._on_finished(job["job_id"], {"cancelled": True}, "")
        self.assertEqual(self.ops.snapshot()["external"]["state"], "idle")
        self.assert_code("pack_not_ready", self.ops.external_apply, "anything", confirmed=True)

    def test_bank_candidates_only_successful_explicit_outputs_not_configured_locations(self):
        bank = str(self.project / "Bank.bank")
        self.ops._apply_result("fmod_build", {"status": "succeeded", "outputs": [bank, bank],
                                              "output_paths": [str(self.project / "configured") ]})
        expected = [{"path": bank, "relative_path": "Bank.bank"}]
        self.assertEqual(self.ops.snapshot()["completed_bank_candidates"], expected)
        self.assertEqual(self.ops.snapshot()["last_build"]["outputs"], [bank, bank])
        for result in ({"status": "failed", "outputs": [str(self.project / "other.bank")]},
                       {"status": "succeeded", "cancelled": True, "outputs": [str(self.project / "other.bank")]},
                       {"status": "succeeded", "output_paths": [str(self.project / "configured.bank")]},
                       {"status": "succeeded", "outputs": [bank, "relative.bank"]}):
            self.ops._apply_result("fmod_build", result)
            self.assertEqual(self.ops.snapshot()["completed_bank_candidates"], expected)

    def test_job_log_state_context_stays_with_locked_session_and_late_unknown_is_ignored(self):
        result = self.ops.audit()
        self.ops._on_message(result["job_id"], "fixture log")
        self.ops._on_progress(result["job_id"], 2, 3)
        self.ops._on_finished(result["job_id"], {"cancelled": True}, "")
        count = len(self.events)
        self.ops._on_finished(result["job_id"], {"signature": "late"}, "")
        self.assertEqual(len(self.events), count)
        for _, payload in self.events:
            self.assertEqual((payload["project_id"], payload["project_path"], payload["language"]),
                (self.config["project_id"], str(self.project), "zh"))

    def test_build_error_and_cancel_survive_last_job_event(self):
        for result, error, expected in (({}, "构建中断", "failed"), ({"cancelled": True}, "", "cancelled")):
            job = self.ops._start("fmod_build", {})
            self.ops._on_finished(job["job_id"], result, error)
            receipt = self.ops.snapshot()["last_build"]
            self.assertEqual((receipt["status"], receipt["message"]), (expected, error))
            self.assertFalse(self.ops.snapshot()["job"])

    def test_service_routes_use_added_payload_contract_without_starting_core(self):
        from voicepack_service import service_main
        connection = SimpleNamespace(sent=[], send=lambda value: connection.sent.append(value))
        self.seed_audit()
        envelope = {"type": "req", "id": "fixture_req", "op": "pack.audit.rows",
                    "payload": self.scope(expected_signature="audit_fixture", limit=1)}
        with patch.object(service_main, "_pack_ops", return_value=self.ops):
            service_main._dispatch_pack(connection, SimpleNamespace(), envelope)
        self.assertTrue(connection.sent[-1]["ok"])
        self.assertEqual(connection.sent[-1]["payload"]["returned"], 1)
        self.assertEqual(self.coordinator.requests, [])

    def seed_fmod(self):
        from voicepack_service.service_main import _ServiceState
        from voicepack_service.settings_ops import SettingsOps
        self.settings = SettingsOps(self.project.parent / "settings")
        self.a, self.b = (str(self.project.parent / name) for name in ("A.fspro", "B.fspro"))
        self.settings.save_general({"general": {"fmod_project": self.a}, "expected_revision": 0})
        self.service = _ServiceState()
        self.service.pack_ops, self.service.settings_ops = self.ops, self.settings
        self.service.default_fmod_project = self.a
        self.addCleanup(self.service.stop_heartbeat.set)
        self.ops._apply_result("check_products", {"signature": "audit", "alignment_ok": True})
        self.ops._apply_result("preview_air_distribution", {"input_signature": "roles", "already_satisfied": True})
        self.ops._group_gains = {}
        self.ops._apply_result("inspect_fmod", self.inspection(self.a))
        self.assertTrue(self.ops.snapshot()["can_build"])

    def inspection(self, path):
        from voicepack_backend.fmod import resolve_fmod_selection
        selection = resolve_fmod_selection(self.ops._association, {"fmod_project": path})
        return {"project_path": path, "selection": selection, "can_build": True,
                "asset_mapping": {"verified": True, "signature": path}}

    def save_defaults(self, **fields):
        from voicepack_service import service_main
        replies = []
        current = self.settings.get()
        service_main._dispatch_settings(SimpleNamespace(send=replies.append), self.service, {
            "id": "save", "op": "settings.save.general",
            "payload": {"general": fields, "ui_language": current["ui_language"],
                        "expected_revision": current["revision"]}})
        return replies[-1]["ok"]

    def test_global_project_change_refreshes_only_fmod_and_freezes_running_build(self):
        self.seed_fmod()
        self.assertTrue(self.save_defaults(fmod_project=self.b))
        self.assertFalse(self.ops.snapshot()["can_build"])
        self.assertEqual([r["operation"] for r in self.coordinator.requests], ["inspect_fmod"])
        self.assertEqual(self.coordinator.requests[-1]["saved_fmod"],
                         {"fmod_project": self.b, "fmod_executable": ""})
        self.assertEqual(self.coordinator.requests[-1]["audit"]["signature"], "audit")
        self.assertEqual(self.coordinator.requests[-1]["distribution_preview"]["input_signature"], "roles")
        self.ops._on_finished("pack_fixture_1", self.inspection(self.b), "")
        build = self.ops.build()
        self.assertTrue(self.save_defaults(fmod_project=self.a))
        self.assertEqual(self.coordinator.requests[-1]["fmod_selection"]["project_path"], self.b)
        self.ops._on_finished(build["job_id"], {"cancelled": True}, "")
        self.assertEqual(self.coordinator.requests[-1]["operation"], "inspect_fmod")
        self.assertEqual(self.coordinator.requests[-1]["saved_fmod"]["fmod_project"], self.a)
        self.ops._on_finished("pack_fixture_3", {}, "invalid A")
        self.assertFalse(self.ops.snapshot()["can_build"])
        self.assertEqual(self.ops.snapshot()["fmod"]["project_error"], "invalid A")
        self.assertFalse(self.ops._selection_arguments())

    def test_changed_settings_drop_late_inspection_and_invalidate_old_sync(self):
        self.seed_fmod()
        self.ops._mapping_signature = "sync-A"
        job = self.ops.inspect()
        self.assertTrue(self.save_defaults(fmod_project=self.b))
        self.ops._on_finished(job["job_id"], self.inspection(self.a), "")
        self.assertEqual(len(self.coordinator.requests), 2)
        self.assertNotEqual(self.ops.snapshot()["fmod"]["project_path"], self.a)
        self.assertFalse(self.ops.snapshot()["can_build"])
        self.ops._on_finished("pack_fixture_2", self.inspection(self.b), "")
        self.assertEqual(self.ops.snapshot()["fmod"]["project_path"], self.b)
        self.assert_code("pack_not_ready", self.ops.sync_apply, "sync-A")

    def test_explicit_association_survives_default_changes_and_invalid_saves(self):
        self.seed_fmod()
        self.assertFalse(self.save_defaults(fmod_project="relative.fspro"))
        self.assertTrue(self.save_defaults(fmod_project=self.a))
        self.assertEqual(self.coordinator.requests, [])
        self.ops.save_association(self.a, "", 0)
        self.assertNotIn("saved_fmod", self.coordinator.requests[-1])
        self.assertFalse(self.ops._selection_arguments())
        self.ops._on_finished("pack_fixture_1", self.inspection(self.a), "")
        self.assertTrue(self.save_defaults(fmod_project=self.b))
        self.assertEqual(len(self.coordinator.requests), 1)
        self.assertEqual(self.ops.snapshot()["fmod"]["selection_source"], "project")
        self.assertTrue(self.save_defaults(fmod_executable=str(self.project.parent / "FMOD Studio.exe")))
        self.assertEqual(len(self.coordinator.requests), 2)
        self.assertEqual(self.ops.snapshot()["fmod"]["project_path"], self.a)

    def test_settings_do_not_probe_a_previous_project_or_reuse_an_old_preview(self):
        self.seed_fmod()
        job = self.ops.sync_preview()
        self.assertTrue(self.save_defaults(fmod_project=self.b))
        self.ops._on_finished(job["job_id"], {"signature": "old", "can_synchronize": True}, "")
        self.ops._on_finished("pack_fixture_2", self.inspection(self.b), "")
        self.assert_code("pack_not_ready", self.ops.sync_apply, "old")
        self.projects.opened = {"path": self.project.parent / "other", "config": {"project_id": "other"}}
        self.assertTrue(self.save_defaults(fmod_project=self.a))
        self.assertEqual(len(self.coordinator.requests), 2)


if __name__ == "__main__":
    unittest.main()
