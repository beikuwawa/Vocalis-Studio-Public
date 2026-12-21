"""Scoped manual-prepare contract without DSP, models, Qt or visible windows.

Project/Air authority and tiny source WAV are real isolated files. Remedy reads,
processing/confirmation and candidate validation use explicit boundary spies;
these tests prove routing/identity, not audio measurement or successful DSP.
"""
import copy
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_voicepack as air
from voicepack_backend.export_settings import export_defaults
from voicepack_backend.storage import file_hash, write_json
from voicepack_service.manual_ops import ManualOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class RecordingCoordinator:
    def __init__(self):
        self.pending, self.requests = {}, []

    def start(self, arguments):
        job_id = "recorded_job_" + str(len(self.requests) + 1)
        self.requests.append(copy.deepcopy(arguments))
        self.pending[job_id] = threading.Event()
        return job_id


class FixtureManualOps(ManualOps):
    """Only the remedy lookup is a fixture; ownership reads use real Air JSON."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.remedies = {}

    def _failures(self, *, failure_id=None, item_id=None):
        rows = self.remedies.get(str(self._project().resolve()), [])
        return [copy.deepcopy(row) for row in rows if (failure_id is None or row["failure_id"] == failure_id)
                and (item_id is None or row["item"]["item_id"] == item_id)]


class ManualPrepareContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="manual scope 中文 空格 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "项目 A"
        self.project.mkdir()
        self.config = {"schema_version": 1, "layout_version": 1, "project_id": "manual_project_a",
                       "category": "air", "workflow": "gsv", "name": "虚构", "language": "zh",
                       "speakers": [{"id": "owner_1", "name": "虚构一"}, {"id": "owner_2", "name": "虚构二"}]}
        write_json(self.project / "project.json", self.config)
        self.projects = ProjectOps()
        self.projects.opened = {"path": self.project, "config": self.config}
        self.coordinator = RecordingCoordinator()
        self.ops = FixtureManualOps(self.projects, coordinator=self.coordinator,
                                    settings_provider=export_defaults)
        self.events = []
        self.ops.bind_events(lambda op, payload: self.events.append((op, copy.deepcopy(payload))))
        self.source = self.project / "原始 音频.wav"
        with wave.open(str(self.source), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            stream.writeframes((1000).to_bytes(2, "little", signed=True) * 1600)
        store = air.ensure_air_language(self.project, "en", expected_project_id=self.config["project_id"])
        self.keys = store["languages"]["en"]["order"][:2]
        self.failures = []
        for number, key in enumerate(self.keys, 1):
            row = store["languages"]["en"]["items"][key]
            item = {"project_id": self.config["project_id"], "speaker_id": "owner_1", "item_id": key,
                    "trigger_id": key, "audio_id": "audio_" + str(number), "source_id": "source_" + str(number),
                    "task_id": "source_task_" + str(number), "sha256": file_hash(self.source),
                    "text_revision": row["text_revision"], "text": row["text"], "scope": "air",
                    "language": "en", "audio_path": str(self.source), "filename": row["filename"],
                    "duration": .2, "source_kind": "external"}
            row["current_audio"] = copy.deepcopy(item)
            self.failures.append({"failure_id": "failure_" + str(number), "project_id": self.config["project_id"],
                "speaker_id": "owner_1", "task_id": item["task_id"], "purpose": "prepare", "status": "pending",
                "remediable": True, "category": "unmeasurable_loudness", "error": "explicit test fixture",
                "settings": export_defaults(), "item": item})
        air.save_air_store(self.project, store)
        self.ops.remedies[str(self.project)] = copy.deepcopy(self.failures)
        self.context = {"project_id": self.config["project_id"], "project_path": str(self.project), "speaker_id": "owner_1",
                        "scope": "air", "language": "en", "item_id": self.keys[0], "generation": 4}

    def payload(self, **extra):
        return {"purpose": "prepare", "context": copy.deepcopy(self.context),
                "failure_id": "failure_1", **extra}

    def assert_code(self, code, function, payload):
        with self.assertRaises(ProjectOpsError) as caught:
            function(payload)
        self.assertEqual(caught.exception.code, code)

    def candidate(self):
        return {"item_id": self.keys[0], "preparation_id": "candidate_1", "status": "succeeded",
                "audio_path": str(self.root / "preview.wav"), "export_sha256": "a" * 64,
                "source_sha256": self.failures[0]["item"]["sha256"],
                "measurement": {"integrated_loudness_status": "unmeasurable", "accepted": False,
                                "integrated_lufs": None, "true_peak_dbtp": -1.2}}

    def preview(self):
        job = self.ops.preview_start(self.payload(gain_db=3.4, limiter_enabled=True))["job_id"]
        self.ops._on_finished(job, {"items": [self.candidate()]}, "")
        return job

    def test_legacy_export_target_without_destination_matches_job_and_frozen_language(self):
        failure = self.ops.remedies[str(self.project)][0]
        failure["purpose"] = "export"
        target = self.project / "exports" / "air" / "en" / failure["item"]["filename"]
        result = self.ops.targets({"failure_id": failure["failure_id"]})
        self.assertEqual(result["target"], str(target))
        arguments = self.ops._arguments(failure, gain=0, limiter=False, preview=False)
        self.assertEqual(arguments["destination"], str(target.parent))
        failure["item"]["filename"] = "foreign.wav"
        with self.assertRaises(ValueError):
            self.ops.targets({"failure_id": failure["failure_id"]})
        self.assertFalse(target.exists())

    def test_scoped_list_filters_before_limit_and_old_unscoped_still_works(self):
        self.ops.remedies[str(self.project)][0]["source_duration"] = .2
        self.ops.remedies[str(self.project)][0]["item"].pop("duration")
        foreign = [dict(self.failures[0], failure_id="foreign_" + str(index), speaker_id="owner_2")
                   for index in range(110)]
        self.ops.remedies[str(self.project)] = foreign + self.failures
        result = self.ops.list(self.payload())
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["items"][0]["failure_id"], "failure_1")
        self.assertEqual(result["items"][0]["text"], self.failures[0]["item"]["text"])
        self.assertEqual(result["items"][0]["duration"], .2)
        self.assertEqual(result["context"]["generation"], 4)
        legacy = self.ops.list({"purpose": "prepare"})
        self.assertEqual((legacy["count"], len(legacy["items"])), (112, 100))
        self.assertTrue(legacy["truncated"])

    def test_all_scoped_actions_reject_wrong_project_owner_language_item_or_purpose(self):
        for change in ({"project_id": "other"}, {"project_path": str(self.root / "another copy")},
                       {"speaker_id": "owner_2"}, {"language": "jp"},
                       {"item_id": self.keys[1]}, {"failure_ids": ["failure_2"]}):
            payload = self.payload()
            payload["context"].update(change)
            for action in (self.ops.details, self.ops.params_set, self.ops.preview_start,
                           self.ops.confirm, self.ops.prepare_confirm):
                self.assert_code("tools_manual_context_stale", action, payload)
        self.assert_code("tools_manual_context_stale", self.ops.details, self.payload(purpose="export"))
        self.assertEqual(self.coordinator.requests, [])
        self.config["workflow"] = "tools"
        self.config["speakers"][0]["role"] = "tool_audio_owner"
        self.assertEqual(self.ops.details(self.payload())["speaker_id"], "owner_1")
        invalid_owner = self.payload()
        invalid_owner["context"]["speaker_id"] = "owner_2"
        self.assert_code("tools_manual_context_stale", self.ops.list, invalid_owner)

    def test_real_source_revision_change_invalidates_pending_failure(self):
        before = self.source.read_bytes()
        store = air.load_air_store(self.project)
        store["languages"]["en"]["items"][self.keys[0]]["current_audio"]["audio_id"] = "new_revision"
        air.save_air_store(self.project, store)
        self.assertEqual(self.ops.list(self.payload())["items"], [])
        self.assert_code("tools_manual_context_stale", self.ops.details, self.payload())
        self.assertEqual(self.source.read_bytes(), before)

    def test_land_projection_uses_existing_land_item_and_owner_alias(self):
        self.config["category"] = "land"
        payload = self.payload()
        payload["context"].update(scope="land", language="")
        land_id = "a" * 24
        payload["context"]["item_id"] = land_id
        payload["context"]["owner_id"] = payload["context"].pop("speaker_id")
        failure = copy.deepcopy(self.failures[0])
        failure["item"].update(scope="land", group_id="fixture_group", land_slot_id=land_id,
                                item_id=land_id, trigger_id=land_id)
        self.ops.remedies[str(self.project)] = [failure]
        # Only the Land authority read is a spy; use its real row projector.
        store = {"project_id": self.config["project_id"], "items": {land_id: {
            "item_id": land_id, "filename": failure["item"]["filename"],
            "group_id": "fixture_group", "current_audio": copy.deepcopy(failure["item"])}}}
        with patch("voicepack_backend.land_voicepack.load_land_store", return_value=store) as reader:
            result = self.ops.list(payload)
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["context"]["speaker_id"], "owner_1")

    def test_legacy_unscoped_export_keeps_original_boundary(self):
        failure = copy.deepcopy(self.failures[0])
        failure["purpose"] = "export"
        self.ops.remedies[str(self.project)] = [failure]
        payload = {"purpose": "export", "failure_id": "failure_1", "gain_db": 0,
                   "limiter_enabled": False}
        job = self.ops.preview_start(payload)["job_id"]
        self.assertNotIn("operation", self.coordinator.requests[-1])
        self.ops._on_finished(job, {"items": [self.candidate()]}, "")
        with patch("voicepack_backend.audio_export.preview_mismatch_reason", return_value=""), \
             patch("voicepack_backend.audio_export.build_manual_confirmation", return_value={"fixture": True}) as confirmation:
            self.ops.export_start({"failure_id": "failure_1", "exception_confirmed": True})
        self.assertEqual(confirmation.call_count, 1)
        self.assertFalse(self.coordinator.requests[-1]["preview"])
        self.assertIn("manual_confirmation", self.coordinator.requests[-1])
        self.assertFalse(any(op == "tools.manual.prepared" for op, _ in self.events))

    def test_preview_is_single_request_and_events_keep_original_context_after_switch(self):
        job = self.ops.preview_start(self.payload(gain_db=-2, limiter_enabled=False))["job_id"]
        self.assertEqual(self.coordinator.requests[0]["operation"], "prepare")
        self.assertEqual(self.coordinator.requests[0]["manual_parameters"],
                         {"gain_db": -2.0, "limiter_enabled": False})
        self.assert_code("tools_manual_busy", self.ops.preview_start,
                         self.payload(gain_db=-2, limiter_enabled=False))
        second = self.root / "项目 B"
        second.mkdir()
        config = copy.deepcopy(self.config)
        config["project_id"] = "manual_project_b"
        write_json(second / "project.json", config)
        self.projects.opened = {"path": second, "config": config}
        self.ops._on_finished(job, {"items": [self.candidate()]}, "")
        event = self.events[-1][1]
        self.assertEqual(event["project_id"], "manual_project_a")
        self.assertEqual(event["project_path"], str(self.project))
        self.assertEqual(event["context_generation"], 4)
        self.assertEqual(event["preparation_id"], "candidate_1")
        other = self.payload()
        other["context"]["project_id"] = "manual_project_b"
        other["context"]["project_path"] = str(second)
        self.assertEqual(self.ops.state(other), {})
        self.assertFalse(list(second.glob("audio*")))

    def test_preview_context_candidate_and_generation_must_match_before_confirm(self):
        self.preview()
        with patch("voicepack_backend.audio_export.preview_mismatch_reason", return_value="") as checked:
            details = self.ops.details(self.payload())
            self.assertTrue(details["preview_ready"])
            payload = self.payload(exception_confirmed=True)
            self.assert_code("bad_params", self.ops.prepare_confirm, payload)
            payload["context"]["preparation_id"] = "wrong_candidate"
            self.assert_code("tools_manual_context_stale", self.ops.prepare_confirm, payload)
            payload["context"].update(preparation_id="candidate_1", generation=5)
            self.assert_code("tools_manual_context_stale", self.ops.prepare_confirm, payload)
            self.assertFalse(checked.called, "Context checks must precede original preview validation")
            payload["context"]["generation"] = 4
            response = self.ops.prepare_confirm(payload)
        self.assertEqual(response["status"], "started")
        self.assertEqual(self.coordinator.requests[-1]["operation"], "confirm_prepare")
        self.assertEqual(self.coordinator.requests[-1]["prepared_id"], "candidate_1")
        self.assertNotIn("manual_confirmation", self.coordinator.requests[-1])

    def test_confirm_ready_notification_has_frozen_identity_and_no_export(self):
        self.preview()
        payload = self.payload(exception_confirmed=True)
        payload["context"]["preparation_id"] = "candidate_1"
        with patch("voicepack_backend.audio_export.preview_mismatch_reason", return_value=""):
            job = self.ops.prepare_confirm(payload)["job_id"]
        ready = {**self.candidate(), "ready_status": "ready", "base_id": "base_1", "track_id": "base_1"}
        self.ops._on_finished(job, {"items": [ready], "failures": []}, "")
        notification = [value for op, value in self.events if op == "tools.manual.prepared"]
        self.assertEqual(len(notification), 1)
        value = notification[0]
        for field, expected in (("project_id", "manual_project_a"), ("speaker_id", "owner_1"),
                                ("language", "en"), ("item_id", self.keys[0]),
                                ("preparation_id", "candidate_1"), ("base_id", "base_1")):
            self.assertEqual(value[field], expected)
        self.assertEqual(value["source_identity"]["audio_id"], "audio_1")
        self.assertEqual(value["audio_sha256"], "a" * 64)
        self.assertNotIn("exported", value)
        self.assertTrue(all(row.get("operation") in ("prepare", "confirm_prepare")
                            for row in self.coordinator.requests))

    def test_cancel_is_scoped_and_cancelled_or_empty_confirmation_never_notifies_ready(self):
        first = self.ops.preview_start(self.payload(gain_db=0, limiter_enabled=False))["job_id"]
        second_payload = self.payload(failure_id="failure_2", gain_db=0, limiter_enabled=False)
        second_payload["context"]["item_id"] = self.keys[1]
        second = self.ops.preview_start(second_payload)["job_id"]
        self.assertTrue(self.ops.cancel(self.payload())["cancelled"])
        self.assertTrue(self.coordinator.pending[first].is_set())
        self.assertFalse(self.coordinator.pending[second].is_set())
        self.ops._on_finished(first, {"items": [self.candidate()]}, "")
        self.assertEqual(self.events[-1][1]["phase"], "cancelled")
        self.assertFalse(any(op == "tools.manual.prepared" for op, _ in self.events))
        self.ops._jobs["bad_confirm"] = {"failure": self.failures[0], "project": self.project,
            "context": self.ops._context(self.payload()), "preview": False, "operation": "confirm_prepare",
            "prepared_id": "candidate_1", "cancel": threading.Event()}
        self.ops._on_finished("bad_confirm", {"items": [], "failures": []}, "")
        self.assertEqual(self.events[-1][1]["phase"], "failed")
        self.assertFalse(any(op == "tools.manual.prepared" for op, _ in self.events))


if __name__ == "__main__":
    unittest.main()
