"""Real desk RPC, Qt I/O and isolated land storage, including a cancelled replacement."""
import math
import tempfile
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QCoreApplication

from voicepack_backend import audio_desk_tracks, land_voicepack as land
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.audio_tracks import get_track
from voicepack_backend.project_paths import processing_path
from voicepack_backend.project_store import ProjectStore
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_service.ipc_framing import build_req
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOps
from voicepack_service.service_main import _ServiceState, _dispatch_audio_desk


class DeskLandRevisionTests(unittest.TestCase):
    def setUp(self):
        if not Path(get_tool_paths().export_ffmpeg).is_file():
            self.skipTest("未部署调度台 FFmpeg")
        self.app = QCoreApplication.instance() or QCoreApplication([])
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        settings = AppSettingsStore(root / "settings", legacy_directory=root / "legacy")
        self.state = _ServiceState()
        projects = ProjectOps(ProjectStore(root / "recent.json", settings_store=settings))
        self.state.project_ops = projects
        self.state.land_ops = LandOps(project_ops=projects, settings_store=settings)
        project = projects.create(dict(workflow="tools", category="land", name="Desk",
            parent_dir=str(root / "projects"), language="zh", speakers=[]))
        self.project = Path(project["path"])
        self.speaker = project["config"]["speakers"][0]["id"]
        self.context = dict(project_path=str(self.project), project_id=project["config"]["project_id"])
        page = self.state.land_ops.store_ensure({})
        self.key = page["items"][0]["item_id"]
        self.slot = dict(category="land", language="zh", item_id=self.key)
        saved = self.state.land_ops.text_set(dict(item_id=self.key, text="保留台词", expected_revision=page["revision"]))
        self.text_revision = saved["item"]["text_revision"]
        source = root / "source.wav"
        with wave.open(str(source), "wb") as audio:
            audio.setparams((1, 3, 48000, 0, "NONE", ""))
            audio.writeframes(b"".join(int(2000000 * math.sin(i * .05)).to_bytes(3, "little", signed=True)
                                       for i in range(24000)))
        target = self.call("target", **self.slot)["target"]
        self.external = self.call("add_file", path=str(source))["material"]
        self.call("commit", material_id=self.external["id"], target=target, confirm_overwrite=False)

    def call(self, action, *, success=True, **args):
        messages = []
        request = build_req(1, "desk.media." + action, {**self.context, **args})
        _dispatch_audio_desk(SimpleNamespace(send=messages.append), self.state, request)
        deadline = time.monotonic() + 10
        while not messages or messages[-1]["kind"] != "rep":
            if time.monotonic() > deadline:
                self.fail("desk reply timeout: " + action)
            self.app.processEvents()
            time.sleep(.003)
        reply = messages.pop()
        self.assertEqual(reply["ok"], success, reply["payload"].get("params"))
        self.events = [event["payload"] for event in messages if event["op"] == "land.audio.changed"]
        return reply["payload"]

    def snapshot(self):
        return land.load_land_store_raw(self.project, slot_keys=(self.key,))

    def check_event(self, current, material):
        self.assertEqual(len(self.events), 1)
        event = self.events[0]
        self.assertEqual(event["item_id"], self.key)
        self.assertEqual(event["material_id"], material["id"])
        self.assertEqual(event.get("revision"), current["revision"])
        self.assertTrue(event["targeted_land_update"])
        return event

    def check_success(self, material):
        current = self.snapshot()
        row = current["items"][self.key]
        event = self.check_event(current, material)
        self.assertEqual(event["state"], "ready")
        self.assertTrue(event["item"]["confirmed"])
        self.assertEqual(event["item"]["audio_id"], row["current_audio"]["audio_id"])
        self.assertFalse({"text", "text_revision", "source_speaker_id"} & event["item"].keys())
        lyrics = land.land_text_for(row, self.speaker, "zh")
        self.assertEqual((lyrics["text"], lyrics["text_revision"]), ("保留台词", self.text_revision))
        self.assertEqual(current["undo"][-1]["items"][0]["after_audio_id"], event["item"]["audio_id"])
        return event["audio_id"]

    def test_commit_and_overwrite_publish_only_committed_audio(self):
        original_id = self.check_success(self.external)
        material = self.call("add_track", **self.slot)["material"]
        self.call("overwrite", material_id=material["id"], confirm_overwrite=True,
                  operations=[dict(op="keep", start=0, end=12000)])
        self.assertNotEqual(self.check_success(material), original_id)

    def test_cancel_after_registration_updates_revision_without_replacing_track(self):
        before = self.snapshot()
        original = land.land_audio_item(before["items"][self.key])
        track = get_track(self.project, original)
        prepare = audio_desk_tracks.prepare_audio_items

        def deactivate(*args, **kwargs):
            self.state.desk_media.deactivate(self.context)
            return prepare(*args, **kwargs)

        target = self.call("target", **self.slot)["target"]
        with patch.object(audio_desk_tracks, "prepare_audio_items", deactivate):
            error = self.call("commit", success=False, material_id=self.external["id"],
                              target=target, confirm_overwrite=True)
        self.assertEqual(error["code"], "audio_desk_error")
        self.assertIn("取消", error["params"]["detail"])
        current = self.snapshot()
        row = current["items"][self.key]
        self.assertGreater(current["revision"], before["revision"])
        self.assertFalse(row.get("pending_generated_audio"))
        self.assertEqual(current["undo"], before["undo"])
        self.assertEqual(row["current_audio"]["audio_id"], original["audio_id"])
        self.assertEqual(get_track(self.project, original)["base_id"], track["base_id"])
        event = self.check_event(current, self.external)
        self.assertNotIn("item", event)
        self.assertNotEqual(event["state"], "ready")
        silent = self.state.land_ops.audio_silence(dict(item_id=self.key, expected_revision=event["revision"]))
        self.assertTrue(silent["committed"])
        self.assertEqual(silent["revision"], self.snapshot()["revision"])

    def test_overwrite_storage_failure_reports_rollback_revision(self):
        material = self.call("add_track", **self.slot)["material"]
        before = self.snapshot()
        jobs = processing_path(self.project, "jobs")
        held = jobs.with_name("jobs-held")
        jobs.rename(held)
        try:
            jobs.touch(exist_ok=False)
            error = self.call("overwrite", success=False, material_id=material["id"], confirm_overwrite=True,
                              operations=[dict(op="keep", start=0, end=12000)])
        finally:
            jobs.unlink(missing_ok=True)
            held.rename(jobs)
        self.assertEqual(error["code"], "audio_desk_error")
        self.assertIn("jobs", error["params"]["detail"])
        current = self.snapshot()
        self.assertGreater(current["revision"], before["revision"])
        self.assertFalse(current["items"][self.key].get("pending_generated_audio"))
        self.assertEqual(current["items"][self.key]["current_audio"], before["items"][self.key]["current_audio"])
        self.assertEqual(current["undo"], before["undo"])
        event = self.check_event(current, material)
        self.assertNotIn("item", event)
        self.assertEqual(event["state"], "error")
        silent = self.state.land_ops.audio_silence(dict(item_id=self.key, expected_revision=event["revision"]))
        self.assertTrue(silent["committed"])
        self.assertEqual(silent["revision"], self.snapshot()["revision"])

    def test_confirmation_expires_after_speaker_lyrics_change(self):
        target = self.call("target", **self.slot)["target"]
        saved = self.state.land_ops.text_set(dict(item_id=self.key, text="已改台词",
                                                    expected_revision=self.snapshot()["revision"]))
        before = self.snapshot()
        error = self.call("commit", success=False, material_id=self.external["id"],
                          target=target, confirm_overwrite=True)
        self.assertIn("重新确认", error["params"]["detail"])
        self.assertEqual(self.events, [])
        current = self.snapshot()
        self.assertEqual(current["revision"], before["revision"])
        self.assertEqual(current["items"][self.key], before["items"][self.key])
        self.assertEqual(self.call("target", **self.slot)["target"]["text_revision"],
                         saved["item"]["text_revision"])
