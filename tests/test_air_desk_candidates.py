"""Real SQLite/FFmpeg/desk callbacks. No speech model is loaded."""
import math
import os
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tests.test_project_layout_resources import normalized_fixture
from voicepack_backend import air_voicepack as air, audio_state_migration, audio_desk_tracks as desk
from voicepack_backend import audio_tracks as tracks
from voicepack_backend.project_paths import audio_path
from voicepack_backend.storage import file_hash, write_json
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_service.desk_media_ops import DeskMediaOps
from voicepack_service.land_ops import _audio_waveform_work


class AirDeskTests(unittest.TestCase):
    def setUp(self):
        if not Path(get_tool_paths().export_ffmpeg).is_file():
            self.skipTest("requires deployed FFmpeg")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.project = self.root / "P"
        self.config = normalized_fixture(self.project)
        self.config.update(workflow="gsv", speakers=[dict(id="s1", name="甲"), dict(id="s2", name="乙")])
        self.key = "vws_ahead"
        self.media = DeskMediaOps(SimpleNamespace(opened=dict(path=self.project, config=self.config)))
        self.initialize()
        self.wav = self.root / "desk.wav"
        self.make_wave(self.wav, 3)
        self.material = self.call("add_file", path=str(self.wav))["material"]

    def initialize(self):
        write_json(self.project / "project.json", self.config)
        audio_state_migration.ensure(self.project)
        store = air.ensure_air_language(self.project, "zh", expected_project_id="p1")
        self.other = next(k for k in store["languages"]["zh"]["order"] if k != self.key)

    @staticmethod
    def make_wave(path, width):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as f:
            f.setparams((1, width, 48000, 0, "NONE", ""))
            f.writeframes(b"".join(int((1 << (8 * width - 4)) * math.sin(.05 * i)).to_bytes(
                width, "little", signed=True) for i in range(24000)))

    def call(self, action, **data):
        return self.media.run("desk.media." + action,
            dict(data, project_id="p1", project_path=str(self.project)))

    def row(self, key=None):
        key = key or self.key
        return air.load_air_store(self.project, language="zh", slot_ids=(key,))["languages"]["zh"]["items"][key]

    def target(self, key=None, speaker="s1"):
        return self.call("target", item_id=key or self.key, speaker_id=speaker, category="air", language="zh")["target"]

    def put(self, target=None, material=None):
        return self.call("commit", material_id=(material or self.material)["id"], target=target or self.target(),
                         confirm_overwrite=True)["target"]

    def test_another_slot_can_commit_during_real_audio_processing(self):
        prepare = desk.prepare_audio_items

        def change(*args, **kwargs):
            executor.submit(air.update_air_text, self.project, self.other, "另一条").result(timeout=2)
            return prepare(*args, **kwargs)

        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(desk, "prepare_audio_items", change):
            target = self.put()
        self.assertEqual(self.row()["current_audio"]["audio_id"], target["audio_id"])
        self.assertEqual(self.row(self.other)["text"], "另一条")

    def test_readonly_playback_after_text_edit_verifies_clip_not_freshness(self):
        self.put()
        air.update_air_text(self.project, self.key, "改过的台词")
        item = air.air_audio_item(self.row())
        track = tracks.get_track(self.project, item, verify_file=True)
        with patch.dict(os.environ, VOCALIS_PEAKS_CACHE=str(self.root / "peaks")):
            view = _audio_waveform_work(self.project, dict(key="qa:" + item["audio_id"], path=track["audio_path"],
                track = track, item=item, sha256=track["export_sha256"], specification=track["clip_specification"]), None)
        self.assertEqual(view.get("duration_ms"), 500, view.get("detail"))
        with self.assertRaisesRegex(ValueError, "修订"):
            tracks.validate_track_record(self.project, track, item)
        with self.assertRaises(ValueError):
            tracks.validate_track_record(self.project, track, dict(item, audio_id="wrong"), _land_preview=True)

    def test_other_owner_blank_desk_track_retains_auditable_origin(self):
        target = self.put()
        source = self.call("add_track", **target)["material"]
        air.update_air_text(self.project, self.other, "")
        self.put(self.target(self.other, "s2"), source)
        item = air.air_audio_item(self.row(self.other))
        self.assertEqual(item["text"], "")
        self.assertEqual(item["speaker_id"], "s2")
        self.assertEqual(item["metadata"]["desk_edit"]["source_track"]["speaker_id"], "s1")
        self.assertEqual(item["metadata"]["desk_edit"]["source_track"]["audio_id"], target["audio_id"])

    def test_formal_file_appearing_during_audio_processing_is_not_adopted(self):
        prepare = desk.prepare_audio_items
        path = Path(air.draft_all_boundary(self.project, self.row(), "zh")["path"])

        def change(*args, **kwargs):
            self.make_wave(path, 2)
            return prepare(*args, **kwargs)

        with patch.object(desk, "prepare_audio_items", change):
            with self.assertRaisesRegex(ValueError, "成品"):
                self.put()
        self.assertTrue(path.is_file())
        self.assertFalse(self.row().get("current_audio"))
        self.assertFalse(self.row().get("pending_generated_audio"))


    def test_inflight_edit_and_gain_changes_reject_old_publication(self):
        self.put()
        before = air.air_audio_item(self.row())
        original = tracks.get_track(self.project, before)
        prepare = desk.prepare_audio_items
        for change in ("gain", "trim", "line"):

            def alter(*args, **kwargs):
                if change == "gain":
                    tracks.set_track_gain(self.project, before, original["base_id"], 1.0)
                elif change == "trim":
                    tracks.commit_track_edit(self.project, before, tracks.get_track(self.project, before),
                                             "keep", [100, 15000])
                else:
                    air.update_air_text(self.project, self.key, "保留我的新台词")
                return prepare(*args, **kwargs)

            with self.subTest(change=change), patch.object(desk, "prepare_audio_items", alter):
                with self.assertRaisesRegex(ValueError, "改变|变更"):
                    self.put()
                self.assertEqual(self.row()["current_audio"]["audio_id"], before["audio_id"])
                self.assertFalse(self.row().get("pending_generated_audio"))
                self.assertEqual(tracks.get_track(self.project, before)["gain_db"], 1.0)
        changed = tracks.get_track(self.project, before, verify_file=True)
        self.assertEqual(changed["edit_revision"], original["edit_revision"] + 1)
        self.assertEqual(self.row()["text"], "保留我的新台词")

    def test_cancelled_desk_publication_preserves_clip_then_allows_retry(self):
        initial = self.put()
        prepare = desk.prepare_audio_items

        def cancel(*args, **kwargs):
            self.assertTrue(self.row().get("pending_generated_audio"))
            self.media.deactivate(dict(project_id="p1", project_path=str(self.project)))
            return prepare(*args, **kwargs)

        with patch.object(desk, "prepare_audio_items", cancel):
            with self.assertRaisesRegex(ValueError, "取消"):
                self.put()
        self.assertFalse(self.row().get("pending_generated_audio"))
        self.assertEqual(self.target(), initial)
        self.assertNotEqual(self.put()["audio_id"], initial["audio_id"])

    def test_old_ai_result_cannot_claim_pending_desk_candidate(self):
        self.put()
        store = air.load_air_store(self.project)
        snap = air.freeze_air_items(store, [self.key], overwrite=True)[0]
        target = self.target()
        snap.update(replace_current_only=True, prior_track=[target["base_id"], target["edit_revision"]],
                    prior_gain_db=target["gain_db"])
        raw = audio_path(self.project, "s1", "zh", "generated") / "qa" / "raw.wav"
        self.make_wave(raw, 2)
        common = dict(task_id="qa", project_id="p1", speaker_id="s1", gsv_version="v4")
        request = dict(common, project_path=str(self.project), parameters={"items": [snap]})
        result = dict(common, items=[dict(item_id=self.key, status="succeeded",
                                        audio_path=str(raw), sha256=file_hash(raw))])
        prepare = desk.prepare_audio_items

        def delayed(*args, **kwargs):
            summary = air.apply_air_task_result(self.project, request, result)["apply_summary"]
            self.assertEqual(summary["conflicts"], [self.key])
            self.assertEqual(summary["adopted"], [])
            return prepare(*args, **kwargs)

        with patch.object(desk, "prepare_audio_items", delayed):
            saved = self.put()
        self.assertEqual(self.row()["current_audio"]["audio_id"], saved["audio_id"])
        self.assertFalse(self.row().get("pending_generated_audio"))

    def test_tools_preserve_internal_ownership(self):
        self.config.update(workflow="tools", speakers=[dict(id="s1", name="工具", role="tool_audio_owner")])
        write_json(self.project / "project.json", self.config)
        with self.assertRaisesRegex(ValueError, "归属"):
            self.target(speaker="s2")
        target = self.put()
        self.assertEqual(target["speaker_id"], "s1")
        self.assertEqual(self.row()["current_audio"]["audio_id"], target["audio_id"])

    def test_unchanged_formal_file_keeps_original_boundary(self):
        path = Path(air.draft_all_boundary(self.project, self.row(), "zh")["path"])
        self.make_wave(path, 2)
        expected = air.draft_all_boundary(self.project, self.row(), "zh")
        self.put()
        actual = self.row()["current_audio"]["metadata"]
        self.assertEqual(actual["draft_all_boundary"], expected)
        self.assertEqual(actual["completion_observed"], expected)

    def test_newer_desk_draft_survives_old_overwrite_result(self):
        target = self.put()
        material = self.call("add_track", **target)["material"]
        operations = [dict(op="keep", start=0, end=10000)]
        prepare = desk.prepare_audio_items

        def change(*args, **kwargs):
            self.call("draft", material_id=material["id"], editor_state={"operations": operations})
            return prepare(*args, **kwargs)

        with patch.object(desk, "prepare_audio_items", change):
            self.call("overwrite", material_id=material["id"], expected_source=material["source"],
                      confirm_overwrite=True)
        after = next(x for x in self.call("list")["materials"] if x["id"] == material["id"])
        self.assertEqual(after["operations"], operations)


    def test_registered_import_only_replaces_an_unchanged_draft_destination(self):
        old = self.put()

        def register(previous):
            row = self.row()
            result = air.register_air_external_source(self.project, self.key, self.wav, "s2",
                expected_text_revision=row["text_revision"], expected_audio_id=previous["audio_id"],
                expected_track=[previous["base_id"], previous["edit_revision"]],
                expected_gain_db=previous["gain_db"], metadata=dict(production_draft=True, text=row["text"]))
            return result["external_summary"]["item"]
        before = register(old)
        path = Path(before["metadata"]["draft_all_boundary"]["path"])
        self.make_wave(path, 2)
        with self.assertRaisesRegex(ValueError, "成品"):
            desk._prepare(self.project, self.target(speaker="s2"), before, None)
        self.assertFalse(self.row().get("pending_generated_audio"))
        self.assertEqual(self.row()["current_audio"]["audio_id"], old["audio_id"])
        after = register(old)
        desk._prepare(self.project, self.target(speaker="s2"), after, None)
        self.assertEqual(self.row()["current_audio"]["audio_id"], after["audio_id"])
