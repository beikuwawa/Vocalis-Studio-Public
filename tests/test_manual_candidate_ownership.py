"""Real WAV, desktop service entry points and candidate CAS (no model inference)."""
import copy
import math
import tempfile
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import audio_desk, audio_desk_tracks as desk, audio_state_migration
from voicepack_backend import audio_tracks as tracks, land_voicepack as land
from voicepack_backend.land_lyrics import load_default_land_template
from voicepack_backend.project_paths import audio_path
from voicepack_backend.storage import file_hash, write_json
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_service.land_ops import LandOps
from voicepack_service.project_ops import ProjectOpsError


class ManualCandidateTests(unittest.TestCase):
    def setUp(self):
        if not Path(get_tool_paths().export_ffmpeg).is_file():
            self.skipTest("requires the deployed export FFmpeg")
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.project = Path(root.name) / "P"
        self.project.mkdir()
        self.config = dict(project_id="qa", category="land", workflow="gsv", language="zh",
                           layout_version=1, schema_version=1, speakers=[dict(id="A", name="甲"),
                           dict(id="B", name="乙")], lyrics={"default_speaker_id": "B"})
        write_json(self.project / "project.json", self.config)
        audio_state_migration.ensure(self.project)
        template = load_default_land_template()
        family = next(f for f in template["families"] if len(f["member_ids"]) == 3)
        self.family = family["family_id"]
        self.a, self.b, self.blank = family["member_ids"]
        store = land.ensure_land_store(self.project, "qa", template, speaker_id="A", language="zh",
                                       item_speakers={self.a: "A", self.b: "B"})
        self.assertEqual(len(store["order"]), 1103)
        session = dict(path=self.project, config=self.config, speaker_id="A")
        self.ops = LandOps(SimpleNamespace(_require_session=lambda: session))
        self.wav = Path(root.name) / "external.wav"
        self.make_wav(self.wav, 3)
        self.material = audio_desk.new_record(self.project, self.wav)

    @staticmethod
    def make_wav(path, width):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as f:
            f.setparams((1, width, 48000, 0, "NONE", ""))
            f.writeframes(b"".join(int((1 << (8 * width - 4)) * math.sin(.05 * i)).to_bytes(
                width, "little", signed=True) for i in range(24000)))

    def snapshot(self):
        return land.load_land_store_raw(self.project, slot_keys=(self.a, self.b, self.blank))

    def current(self, key):
        return land.land_audio_item(self.snapshot()["items"][key])

    def target(self, key):
        return desk.slot(self.project, dict(item_id=key, speaker_id="A", language="zh", category="land"))[0]

    def put(self, key, material=None):
        return desk.commit(self.project, material or self.material, self.target(key), confirm_overwrite=True)

    def test_blank_default_and_explicit_binding_desk_copy_and_undo(self):
        sha = file_hash(self.wav)
        target, _ = self.put(self.a)
        source = desk.slot_material(self.project, target)
        audio_desk.modify(self.project, lambda rows: rows.update({source['id']: source}))
        self.put(self.blank, audio_desk.resolve_material(self.project, source["id"]))
        registered = self.current(self.blank)
        self.assertEqual((registered["speaker_id"], registered["source_speaker_id"], registered["text"]),
                         ("A", "B", ""))
        self.assertEqual(registered["metadata"]["desk_edit"]["source_track"]["audio_id"], target["audio_id"])
        self.assertFalse(self.snapshot()["items"][self.blank].get("speaker_bindings"))
        self.assertTrue(tracks.get_track(self.project, registered, verify_file=True))
        revision = self.snapshot()["revision"]
        land.update_land_text(self.project, self.b, "乙的台词", revision, speaker_id="B", language="zh")
        reply = self.ops.audio_copy(dict(item_id=self.b, source_item_id=self.a, expected_revision=self.snapshot()["revision"]))
        self.assertTrue(reply["committed"])
        copied = self.current(self.b)
        self.assertEqual(copied["copy_origin"]["speaker_id"], "A")
        self.assertEqual((copied["source_speaker_id"], copied["text"]), ("B", "乙的台词"))
        self.assertTrue(tracks.get_track(self.project, copied, verify_file=True))
        old = self.current(self.blank)
        with self.assertRaisesRegex(ValueError, "需确认覆盖"):
            desk.commit(self.project, self.material, self.target(self.blank), confirm_overwrite=False)
        self.put(self.blank)
        self.ops.audio_undo(dict(expected_revision=self.snapshot()["revision"]))
        self.assertEqual(self.current(self.blank)["audio_id"], old["audio_id"])
        self.assertTrue(tracks.get_track(self.project, old, verify_file=True))
        self.assertEqual(self.current(self.b), copied)
        self.assertEqual(file_hash(self.wav), sha)

    def test_allocation_gain_change_and_success(self):
        _, track = self.put(self.a)
        args = dict(family_id=self.family, mode="fill", source_item_ids=[self.a])
        first = self.ops.allocation_preview(args)
        tracks.set_track_gain(self.project, self.current(self.a), track["base_id"], -1.0)
        with self.assertRaises(ProjectOpsError) as caught:
            self.ops.allocation_apply(dict(args, expected_revision=first["revision"], preview_token=first["preview_token"]))
        self.assertEqual(caught.exception.code, "land_allocation_preview_stale")
        latest = self.ops.allocation_preview(args)
        result = self.ops.allocation_apply(dict(args, expected_revision=latest["revision"], preview_token=latest["preview_token"]))
        self.assertEqual(set(result["applied"]), {self.b, self.blank})
        for key in result["applied"]:
            audio = self.current(key)
            self.assertEqual((audio["source_speaker_id"], audio["copy_origin"]["item_id"]), ("B", self.a))
            self.assertTrue(tracks.get_track(self.project, audio, verify_file=True))

    def test_same_slot_text_change_during_real_preparation_does_not_publish(self):
        self.put(self.b)
        before = self.current(self.b)
        original = desk.prepare_audio_items

        def change(*args, **kwargs):
            # A second writer must not wait behind FFmpeg. Limit the wait so a
            # source-guard regression fails this test rather than deadlocking.
            revision = self.snapshot()["revision"]
            executor.submit(land.update_land_text, self.project, self.b, "新台词", revision,
                            speaker_id="B", language="zh").result(timeout=5)
            return original(*args, **kwargs)

        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(desk, "prepare_audio_items", change):
            with self.assertRaisesRegex(ValueError, "修订|台词"):
                self.put(self.b)
        row = self.snapshot()["items"][self.b]
        self.assertEqual(land.land_text_for(row, "B", "zh")["text"], "新台词")
        self.assertFalse(row.get("pending_generated_audio"))
        self.assertEqual(land.land_audio_item(row), before)
        self.assertTrue(tracks.get_track(self.project, before, verify_file=True))

    def test_binding_and_gain_are_not_the_audio_owner(self):
        target, track = self.put(self.blank)
        self.config["lyrics"]["default_speaker_id"] = "A"
        write_json(self.project / "project.json", self.config)
        with self.assertRaisesRegex(ValueError, "重新确认"):
            desk.commit(self.project, self.material, target, confirm_overwrite=True)
        current = self.current(self.blank)
        original = desk.prepare_audio_items

        def change(*args, **kwargs):
            tracks.set_track_gain(self.project, current, track["base_id"], 1.0)
            return original(*args, **kwargs)

        with patch.object(desk, "prepare_audio_items", change):
            with self.assertRaisesRegex(ValueError, "重新确认"):
                self.put(self.blank)
        self.assertEqual(self.current(self.blank), current)
        self.assertEqual(tracks.get_track(self.project, current)["gain_db"], 1.0)

    def generated_result(self):
        land.update_land_text(self.project, self.blank, "原台词", self.snapshot()["revision"], speaker_id="B", language="zh")
        store = land.load_land_store(self.project, speaker_id="B", default_speaker_id="B", language="zh")
        frozen = dict(land.freeze_land_item(store, self.blank), source_speaker_id="B", replace_current_only=True)
        request = dict(task_id="generated", kind="inference", project_id="qa", project_path=str(self.project),
                       speaker_id="B", gsv_version="v5turbo", inputs={},
                       parameters=dict(text_lang="all_zh", items=[frozen], land_context=dict(items=[copy.deepcopy(frozen)])))
        raw = audio_path(self.project, "B", "zh", "generated") / "generated" / "raw.wav"
        self.make_wav(raw, 2)
        inventory = dict(task_id="generated", project_id="qa", speaker_id="B", gsv_version="v5turbo",
                         checkpoint_protocol=1, land_context=request["parameters"]["land_context"],
                         items=[dict(item_id=self.blank, index=frozen["index"], text="原台词", status="succeeded",
                                     audio_path=str(raw), sha256=file_hash(raw))])
        return request, inventory

    def test_older_ai_cannot_replace_registered_desk_candidate(self):
        request, inventory = self.generated_result()
        original = desk.prepare_audio_items

        def late_result(*args, **kwargs):
            pending = self.snapshot()["items"][self.blank]["pending_generated_audio"]
            result = land.adopt_generated_result(self.project, request, inventory)
            self.assertEqual(result["apply_summary"]["conflicts"], [self.blank])
            self.assertEqual(self.snapshot()["items"][self.blank]["pending_generated_audio"], pending)
            return original(*args, **kwargs)

        with patch.object(desk, "prepare_audio_items", late_result):
            target, _ = self.put(self.blank)
        self.assertEqual(self.current(self.blank)["audio_id"], target["audio_id"])
        self.assertEqual(self.current(self.blank)["source_kind"], "external")

    def test_stale_generated_speaker_and_late_binding_change(self):
        request, inventory = self.generated_result()
        adopted = land.adopt_generated_result(self.project, request, inventory)
        pending = adopted["items"][self.blank]["pending_generated_audio"]
        self.config["lyrics"]["default_speaker_id"] = "A"
        write_json(self.project / "project.json", self.config)
        with self.assertRaisesRegex(ValueError, "台词来源已改变"):
            land.check_land_current_source(self.project, dict(pending, source_kind="external"))
        with self.assertRaisesRegex(ValueError, "台词来源已改变"):
            tracks.finish_generated_candidate(self.project, pending, commit=True)
        self.assertTrue(tracks.finish_generated_candidate(self.project, pending, commit=False))
        self.assertFalse(self.current(self.blank))



    def test_undo_silence_restores_previous_audio_without_reverting_later_lyrics(self):
        self.put(self.b)
        before = self.current(self.b)
        target = self.target(self.b)
        land.update_land_text(self.project, self.b, "已更新", self.snapshot()["revision"], speaker_id="B", language="zh")
        with self.assertRaisesRegex(ValueError, "重新确认"):
            desk.commit(self.project, self.material, target, confirm_overwrite=True)
        self.ops.audio_silence(dict(item_id=self.b, expected_revision=self.snapshot()["revision"]))
        self.assertEqual(self.current(self.b)["source_kind"], "silence")
        self.ops.audio_undo(dict(expected_revision=self.snapshot()["revision"]))
        row = self.snapshot()["items"][self.b]
        self.assertEqual(land.land_text_for(row, "B", "zh")["text"], "已更新")
        self.assertEqual(row["status"], "stale")
        self.assertEqual(self.current(self.b), before)
        frozen = tracks.get_track(self.project, before, verify_file=False)
        tracks.validate_track_record(self.project, frozen, before, _land_preview=True)
        with self.assertRaisesRegex(ValueError, "修订"):
            tracks.validate_track_record(self.project, frozen, before)
        with self.assertRaises(ValueError):
            tracks.validate_track_record(self.project, frozen, dict(before, audio_id="wrong"), _land_preview=True)
        self.assertTrue(tracks.get_track(self.project, before, verify_file=True))
        with self.assertRaisesRegex(ValueError, "修订"):
            land.check_land_current_source(self.project, before)

    def test_undo_rechecks_revision_after_loading_target_slots(self):
        self.put(self.a)
        expected = self.snapshot()["revision"]
        read = land._read
        changed = []

        def concurrent_write(*a, **kw):
            result = read(*a, **kw)
            if not changed and kw.get("slot_keys") == () and kw.get("latest_undo") == 1:
                changed.append(True)
                self.put(self.b)
            return result

        # Interleave a second writer after the read of the last operation,
        # before the narrower transaction reads its sources and target slots.
        with patch.object(land, "_read", concurrent_write):
            with self.assertRaisesRegex(ValueError, "修订"):
                land.undo_current_audio(self.project, expected)
        self.assertTrue(changed)
        self.assertTrue(self.current(self.a))
        self.assertTrue(self.current(self.b))
        land.undo_current_audio(self.project, self.snapshot()["revision"])
        self.assertTrue(self.current(self.a))
        self.assertFalse(self.current(self.b))

    def test_copy_conflict_then_sqlite_failure_preserves_target(self):
        from voicepack_backend import audio_state

        self.put(self.a)
        self.put(self.b)
        original = land._stage_source
        before = self.current(self.b)
        revision = self.snapshot()["revision"]

        def change(*args, **kwargs):
            executor.submit(land.update_land_text, self.project, self.blank, "第三个槽", revision,
                            speaker_id="B", language="zh").result(timeout=5)
            return original(*args, **kwargs)

        payload = dict(item_id=self.b, source_item_id=self.a, expected_revision=revision)
        with ThreadPoolExecutor(max_workers=1) as executor, patch.object(land, "_stage_source", change):
            with self.assertRaises(ProjectOpsError) as stale:
                self.ops.audio_copy(payload)
        self.assertEqual(stale.exception.code, "land_revision_stale")
        self.assertEqual(stale.exception.params["current"], self.snapshot()["revision"])
        self.assertEqual(self.current(self.b), before)
        payload["expected_revision"] = stale.exception.params["current"]
        snapshot = self.snapshot()
        with audio_state.transaction(self.project) as db:
            db.execute("""CREATE TRIGGER reject_track BEFORE INSERT ON audio_row
                          WHEN new.namespace='tracks' AND new.collection='records'
                          BEGIN SELECT RAISE(ABORT, 'qa write failure'); END""")
        with self.assertRaises(ProjectOpsError) as failed:
            self.ops.audio_copy(payload)
        self.assertIn("qa write failure", failed.exception.params["detail"])
        self.assertEqual(self.snapshot(), snapshot)
        self.assertTrue(tracks.get_track(self.project, before, verify_file=True))
        with audio_state.transaction(self.project) as db:
            db.execute("DROP TRIGGER reject_track")
        self.assertTrue(self.ops.audio_copy(payload)["committed"])
        self.assertEqual(self.current(self.b)["copy_origin"]["item_id"], self.a)
