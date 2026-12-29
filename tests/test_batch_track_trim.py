"""Current-track comparison and frame-exact edging in the existing editor."""
import os
import tempfile
import threading
import unittest
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from tests import test_desk_land_revision as desk
from voicepack_backend import audio_edits, audio_tracks, land_voicepack
from voicepack_backend.audio_io import file_hash
from voicepack_service import production_batch as batch
from voicepack_service.project_ops import ProjectOpsError


def signal(path, width, channels, rate=48000, *, empty=False, short=False):
    # One isolated pop, soft consonants, a phrase with a long internal gap.
    window = rate // 100
    scale = 1 << (width * 8 - 1)

    def frames(amplitude, count):
        sample = int(scale * amplitude).to_bytes(width, "little", signed=True)
        opposite = int(-scale * amplitude).to_bytes(width, "little", signed=True)
        return (sample + opposite * (channels - 1)) * count

    if short or empty:
        data = frames(0, window * 4) + frames(0 if empty else .32, window * 9) + frames(0, window * (27 if empty else 4))
    else:
        edge = frames(.002, window * 11)
        body = frames(.25, window * 21)
        data = (frames(0, window * 3) + frames(.8, 1) + frames(0, window * 17 - 1)
                + edge + body + frames(0, window * 25) + body + edge + frames(0, window * 20))
    with wave.open(str(path), "wb") as audio:
        audio.setparams((channels, width, rate, 0, "NONE", ""))
        audio.writeframes(data)


class EdgeDetectionTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows denies unlink while a reader is closing")
    def test_cancel_as_playback_is_starting(self):
        with tempfile.TemporaryDirectory() as root:
            parent = Path(root)
            folder = parent / "comparison"
            folder.mkdir()
            original = parent / "current.wav"
            signal(original, 3, 1)
            snapshot = folder / "current.wav"
            snapshot.write_bytes(original.read_bytes())
            digest = file_hash(original)
            with snapshot.open("rb") as playback:
                close = threading.Timer(.11, playback.close)
                close.start()
                try:
                    batch._remove_paths(parent, [folder])
                finally:
                    close.join()
            self.assertFalse(folder.exists())
            self.assertEqual(file_hash(original), digest)

    def test_native_depth_phase_and_soft_edges(self):
        with tempfile.TemporaryDirectory() as directory:
            for width in (2, 3, 4):
                for channels in (1, 2):
                    with self.subTest(width=width, channels=channels):
                        path = Path(directory) / f"signal-{width}-{channels}.wav"
                        signal(path, width, channels)
                        start, end = audio_edits.trim_silence_range(path)
                        self.assertEqual((start, end), (15 * 480, 114 * 480))
                        state = audio_edits.new_edit_state(path)
                        # Remove 10 ms inside the pause first. Trimming cannot undo this edit.
                        edited = audio_edits.remove_selection(state, 55 * 480, 56 * 480)
                        before = path.with_suffix(".edit.wav")
                        audio_edits.write_edit_wave(path, edited, before)
                        kept = audio_edits.keep_selection(edited, *audio_edits.trim_silence_range(before))
                        self.assertEqual(kept["segments"], [[start, 55 * 480], [56 * 480, end]])
                        out = path.with_suffix(".out.wav")
                        audio_edits.write_edit_wave(path, kept, out)
                        original = audio_edits.read_pcm_wave(before)
                        actual = audio_edits.read_pcm_wave(out)
                        self.assertEqual(actual["pcm"], original["pcm"][start * channels * width:-start * channels * width])
                        self.assertEqual((actual["width"], actual["channels"], actual["rate"]), (width, channels, 48000))
                        self.assertIsNone(audio_edits.trim_silence_range(out))

    def test_silence_short_and_unreliable_are_noops(self):
        with tempfile.TemporaryDirectory() as directory:
            for field in ("short", "empty"):
                path = Path(directory) / (field + ".wav")
                signal(path, 3, 1, **{field: True})
                self.assertIsNone(audio_edits.trim_silence_range(path))
            path = Path(directory) / "noise.wav"
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, 44100, 0, "NONE", ""))
                audio.writeframes((b"\xff\x7f" + bytes(4408)) * 20)
            self.assertIsNone(audio_edits.trim_silence_range(path))

    def test_empty_air_and_land_are_the_same_absent_track(self):
        self.assertEqual(batch._track_revision(None, {}), batch._track_revision({}, {}))
        self.assertNotEqual(batch._track_revision(None, {}), batch._track_revision({"audio_id": "created"}, {}))

    def test_comparison_is_not_an_adoption_number(self):
        comparison = dict(number=batch.CURRENT_TRACK, path="readonly", score=None)
        self.assertLess(batch.CURRENT_TRACK, 0)
        request = SimpleNamespace(project_id="p", project_path="p", speaker_id="a",
            parameters={"items": [dict(item_id="k", filename="line.wav", text="test")],
                        "air_context": {"language": "en"}})
        row = batch._Batch("b", None, "air", request, [1, 2], Path("."), (),
                           current_track=comparison, completed=2, failures={2: "failed"},
                           candidates=[{"public": {"number": 1}}], status="ready")
        view = row.snapshot()
        self.assertEqual([view[k] for k in ("requested", "completed", "failed")], [2, 2, 1])
        self.assertEqual(view["candidates"], [{"number": 1}])
        self.assertEqual(view["current_track"], comparison)
        for number in (-1, 0, True):
            with self.assertRaises(ProjectOpsError):
                batch.ProductionBatchOps.adopt(SimpleNamespace(_batches={"b": row}),
                    "air", {"batch_id": "b", "number": number})


class DeskTrackEditTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Leave a GUI-capable application for widget tests in the same process.
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        case = desk.DeskLandRevisionTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case, self.project = case, case.project
        path = self.project.parent.parent / "padded.wav"
        signal(path, 3, 1)
        self._drop(case.call("add_file", path=str(path))["material"])
        self.item = self.current()
        self.track = audio_tracks.get_track(self.project, self.item)
        self.digest = file_hash(self.track["base_audio_path"])

    def _drop(self, material):
        target = self.case.call("target", **self.case.slot)["target"]
        self.case.call("commit", material_id=material["id"], target=target, confirm_overwrite=True)

    def current(self):
        return land_voicepack.land_audio_item(self.case.snapshot()["items"][self.case.key])

    def edit(self, op, track):
        return audio_tracks.commit_track_edit(self.project, self.item, track, op)

    def test_trim_undo_redo_restore_and_independent_gained_snapshot(self):
        t = self.track
        audio_tracks.set_track_gain(self.project, self.item, t["base_id"], -4.5, expected_edit_revision=0)
        trimmed = self.edit("trim_silence", t)
        self.assertEqual(trimmed["gain_db"], -4.5)
        self.assertEqual(trimmed["edit_revision"], 1)
        self.assertEqual(self.edit("trim_silence", trimmed), trimmed)
        directory = self.project.parent.parent / "comparison"
        directory.mkdir()
        group = SimpleNamespace(request=SimpleNamespace(project_path=self.project),
                                directory=directory, cancelled=threading.Event())
        comparison = batch._snapshot_current(group, self.item, trimmed)
        self.assertEqual(comparison["number"], -1)
        self.assertIsNone(comparison["score"])
        snapshot = Path(comparison["path"])
        self.assertEqual(snapshot.parent, directory)
        self.assertEqual(file_hash(snapshot), file_hash(trimmed["delivery_path"]))
        self.assertNotEqual(file_hash(snapshot), file_hash(trimmed["audio_path"]))
        before = self.edit("undo", trimmed)
        self.assertEqual(file_hash(before["audio_path"]), self.digest)
        again = self.edit("redo", before)
        self.assertEqual(again["export_sha256"], trimmed["export_sha256"])
        self.assertEqual(file_hash(snapshot), file_hash(again["delivery_path"]))
        restored = self.edit("restore", again)
        self.assertEqual(restored["export_sha256"], self.digest)
        self.assertEqual(file_hash(t["base_audio_path"]), self.digest)

    def race(self, action):
        # Only the interleaving is controlled. Both operations use real storage and rendering.
        entered, release = threading.Event(), threading.Event()
        real = audio_edits.trim_silence_range

        def delayed(path):
            result = real(path)
            entered.set()
            if not release.wait(15):
                raise TimeoutError("the editor held the writer lock across analysis")
            return result

        with patch.object(audio_edits, "trim_silence_range", delayed), ThreadPoolExecutor(1) as workers:
            pending = workers.submit(self.edit, "trim_silence", self.track)
            try:
                self.assertTrue(entered.wait(5))
                action()
            finally:
                release.set()
            return pending.result(timeout=12)

    def test_export_during_detection_publishes_only_the_frozen_version(self):
        from voicepack_backend.audio_export import export_record_is_current, get_export_record
        from voicepack_backend.export_settings import ExportSettingsStore

        settings = ExportSettingsStore(self.project).load()[0]
        folder = self.project / "export-race"

        def publish():
            result = audio_tracks.publish_track_items([self.item], folder, project_path=self.project,
                project_id=self.case.context["project_id"], speaker_id=self.item["speaker_id"],
                task_id=self.item["task_id"], settings=settings, track_records=[self.track],
                direct_track_export=True)
            self.assertEqual(result["stats"]["exported"], 1, result["failures"])
            receipt = get_export_record(self.project, self.item)
            self.assertTrue(export_record_is_current(receipt, self.item, settings, verify_file=True))

        new = self.race(publish)
        receipt = get_export_record(self.project, self.item)
        self.assertEqual(receipt["edit_revision"], self.track["edit_revision"])
        self.assertEqual(file_hash(receipt["audio_path"]), receipt["export_sha256"])
        self.assertEqual(receipt["current_clip_sha256"], self.track["export_sha256"])
        self.assertNotEqual(receipt["current_clip_sha256"], new["export_sha256"])
        self.assertFalse(export_record_is_current(receipt, self.item, settings, verify_file=True))
        with self.assertRaises(ValueError):
            with audio_tracks.track_publication_guard(self.project, self.item, self.track, direct_track_export=True):
                self.fail("stale export acquired publication rights")

    def test_competing_desk_return_wins(self):
        with self.assertRaises(ValueError):
            self.race(lambda: self._drop(self.case.external))
        latest = self.current()
        self.assertNotEqual(latest["audio_id"], self.item["audio_id"])
        self.assertEqual(audio_tracks.get_track(self.project, latest)["edit_revision"], 0)

    def test_concurrent_fader_is_preserved(self):
        def fader():
            audio_tracks.set_track_gain(self.project, self.item, self.track["base_id"], 2, expected_edit_revision=0)

        result = self.race(fader)
        self.assertEqual((result["gain_db"], result["edit_revision"]), (2, 1))
        latest = audio_tracks.get_track(self.project, self.item)
        self.assertEqual(latest["delivery_path"], result["delivery_path"])
        self.assertEqual(latest["delivery_specification"]["gain_db"], 2)

    def test_manual_crop_prevents_stale_trim(self):
        def crop():
            audio_tracks.commit_track_edit(self.project, self.item, self.track, "keep", (2400, 28800))

        with self.assertRaises(ValueError):
            self.race(crop)
        latest = audio_tracks.get_track(self.project, self.item)
        self.assertEqual(latest["edit_revision"], 1)
        self.assertEqual(latest["edit_state"]["segments"], [[2400, 28800]])

    def test_trim_refresh_keeps_terminal_notification_for_pending_replacement(self):
        from voicepack_backend.audio_processing_coordinator import AudioExportCoordinator
        from voicepack_backend.export_settings import export_defaults

        coordinator = AudioExportCoordinator(None)
        candidate = dict(self.item, audio_id="replacement", replace_current_only=True,
                         replace_prior_audio_id=self.item["audio_id"])
        received = []
        coordinator.preparation_changed.connect(lambda project, key, row: received.append(row))
        # Control completion order only. The editor commits real PCM and revision state.
        with patch.object(coordinator, "_drain"):
            job = coordinator.ensure_prepared(self.project, self.item["project_id"], candidate, export_defaults())
            trimmed = self.edit("trim_silence", self.track)
            coordinator.refresh_track(self.project, self.item, trimmed)
            coordinator._finished(job, error="target changed")
            self.app.processEvents()
        self.assertEqual([row["state"] for row in received], ["preparing", "ready", "error"])
        self.assertEqual(received[-1]["item"]["audio_id"], "replacement")
        self.assertEqual(received[-1]["job_id"], job)
        self.assertEqual(audio_tracks.get_track(self.project, self.item)["edit_revision"], 1)
