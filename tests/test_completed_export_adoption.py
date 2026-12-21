"""Tiny real WAV adoption fixtures, no GSV, FFmpeg execution or audio DSP."""
import copy
import tempfile
import unittest
import wave
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.air_voicepack import ensure_air_language, register_air_external_source
from voicepack_backend.audio_tracks import commit_track_edit, validate_track_record
from voicepack_backend.audio_export import _task_reference_paths, item_export_key
from voicepack_backend.export_settings import (export_defaults, export_directory,
    land_export_directories)
from voicepack_backend.land_audio import adopt_completed_export, adopt_locked_land_source
from voicepack_backend.land_voicepack import (ensure_land_store, _regular_file,
    register_land_source, land_audio_item)
from voicepack_backend.storage import file_hash, write_json
from voicepack_backend.project_paths import project_record
from voicepack_backend.tool_paths import override_tool_paths


class CompletedExportAdoptionTests(unittest.TestCase):
    def test_exact_directory_adoption_preserves_bytes_edits_and_normal_import_gate(self):
        with tempfile.TemporaryDirectory(prefix="completed export 中文 ") as directory, ExitStack() as stack:
            root = Path(directory)
            stack.enter_context(override_tool_paths(root / "app"))
            ffmpeg = root / "app/tool/ffmpeg/ffmpeg.exe"
            ffmpeg.parent.mkdir(parents=True)
            ffmpeg.write_bytes(b"identity fixture only; never executed")
            for function in ("voicepack_backend.audio_processing.process_audio",
                             "voicepack_backend.manual_audio_processing.process_manual_audio",
                             "voicepack_backend.manual_audio_processing._scan"):
                stack.enter_context(patch(function, side_effect=AssertionError("unexpected DSP/measurement")))
            settings = export_defaults()
            for category, workflow in (("land", "tools"), ("air", "tools"), ("land", "gsv"), ("air", "gsv")):
                with self.subTest(category=category, workflow=workflow):
                    project = root / (category + workflow + " 项目")
                    project.mkdir()
                    config = {"schema_version": 1, "layout_version": 1, "project_id": category + "_project",
                        "category": category, "name": "fixture", "language": "zh", "workflow": workflow,
                        "speakers": [{"id": "speaker1", "name": "fixture"}]}
                    write_json(project / "project.json", config)
                    if category == "land":
                        store = ensure_land_store(project, config["project_id"])
                        key = store["order"][0]
                        row = store["items"][key]
                        destination = land_export_directories(project, settings, [row])[key]
                    else:
                        store = ensure_air_language(project, "zh", config["project_id"])
                        key = store["languages"]["zh"]["order"][0]
                        row = store["languages"]["zh"]["items"][key]
                        destination = export_directory(project, config, settings, language="zh", air=True)
                    destination.mkdir(parents=True)
                    source = destination / row["filename"]
                    with wave.open(str(source), "wb") as audio:
                        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                        audio.writeframes((1200).to_bytes(2, "little", signed=True) * 1600)
                    original = source.read_bytes()
                    complete = {"state": "completed", "path": str(source), "fingerprint": _regular_file(source)[1]}
                    bad = dict(complete, fingerprint=[0] * 5)
                    with self.assertRaisesRegex(ValueError, "文件身份"):
                        adopt_completed_export(project, row, bad, settings, config, speaker_id="speaker1")
                    wrong = root / row["filename"]
                    wrong.write_bytes(original)
                    with self.assertRaisesRegex(ValueError, "路径"):
                        adopt_completed_export(project, row,
                            dict(complete, path=str(wrong), fingerprint=_regular_file(wrong)[1]),
                            settings, config, speaker_id="speaker1")
                    if category == "land" and workflow == "tools":
                        with wave.open(str(source), "wb") as audio:
                            audio.setparams((1, 3, 8000, 0, "NONE", "not compressed"))
                            audio.writeframes(b"\x00\x10\x00" * 1600)
                        unsupported = dict(complete, fingerprint=_regular_file(source)[1])
                        with self.assertRaisesRegex(ValueError, "不支持的WAV规格"):
                            adopt_completed_export(project, row, unsupported, settings, config, speaker_id="speaker1")
                        source.write_bytes(original)
                        complete["fingerprint"] = _regular_file(source)[1]
                    result = adopt_completed_export(project, copy.deepcopy(row), complete, settings, config,
                        speaker_id="speaker1", expected_revision=store.get("revision"))
                    track, item = result["track"], result["item"]
                    self.assertEqual(Path(track["base_audio_path"]).read_bytes(), original)
                    self.assertEqual(source.read_bytes(), original)
                    self.assertEqual(track["measurement"]["processing_mode"], "existing_export")
                    self.assertIsNone(track["measurement"]["target_met"])
                    self.assertIsNone(track["measurement"]["integrated_lufs"])
                    self.assertEqual(validate_track_record(project, track, item), track)
                    self.assertIn(source.resolve(), _task_reference_paths(item))
                    self.assertNotIn(source.resolve(), _task_reference_paths(item, registered_source=True))
                    row = (result["store"]["items"][key] if category == "land" else
                           result["store"]["languages"]["zh"]["items"][key])
                    again = adopt_completed_export(project, row, complete, settings, config, speaker_id="speaker1")
                    self.assertEqual(again["track"]["base_id"], track["base_id"])
                    # Selecting the unchanged original never flattens saved edits.
                    edited = commit_track_edit(project, item, track, "keep", (200, 1200))
                    unchanged = adopt_completed_export(project, row, complete, settings, config, speaker_id="speaker1")
                    self.assertEqual(unchanged["track"]["base_id"], edited["base_id"])
                    self.assertEqual(unchanged["track"]["edit_revision"], 1)
                    self.assertEqual(validate_track_record(project, edited, item)["edit_revision"], 1)
                    # Publishing one's own clip changes the directory fingerprint
                    # but must retain the original edit base rather than flatten.
                    source.write_bytes(Path(edited["audio_path"]).read_bytes())
                    own = dict(complete, fingerprint=_regular_file(source)[1])
                    same_clip = adopt_completed_export(project, row, own, settings, config, speaker_id="speaker1")
                    self.assertEqual(same_clip["track"]["base_id"], edited["base_id"])
                    self.assertEqual(same_clip["track"]["edit_revision"], 1)
                    # A publishing-record fixture proves a format-only output
                    # (stereo/16kHz instead of mono/8kHz) still belongs to this
                    # native clip. No converter or real final export is run.
                    with wave.open(str(source), "wb") as audio:
                        audio.setparams((2, 2, 16000, 0, "NONE", "not compressed"))
                        audio.writeframes((1200).to_bytes(2, "little", signed=True) * 2 * 2000)
                    converted_sha = file_hash(source)
                    self.assertNotEqual(converted_sha, edited["export_sha256"])
                    publication = dict(copy.deepcopy(edited), kind="audio_track_export", status="succeeded",
                        preview=False, audio_path=str(source), export_sha256=converted_sha,
                        current_clip_sha256=edited["export_sha256"],
                        delivery_specification={"sample_rate": 16000, "channels": 2})
                    write_json(project_record(project, "audio_exports.json"), {"schema_version": 1, "revision": 1,
                        "records": {item_export_key(item): publication}})
                    converted = dict(complete, fingerprint=_regular_file(source)[1])
                    same_export = adopt_completed_export(project, row, converted, settings, config, speaker_id="speaker1")
                    self.assertEqual(same_export["track"]["base_id"], edited["base_id"])
                    self.assertEqual(same_export["track"]["edit_revision"], 1)
                    self.assertEqual(same_export["track"]["edit_state"], edited["edit_state"])
                    # A truly replaced external file becomes a new base under
                    # CAS, with the saved prior base/edit history still retained.
                    with wave.open(str(source), "wb") as audio:
                        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
                        audio.writeframes((1800).to_bytes(2, "little", signed=True) * 1200)
                    replaced = dict(complete, fingerprint=_regular_file(source)[1])
                    result = adopt_completed_export(project, row, replaced, settings, config, speaker_id="speaker1")
                    self.assertNotEqual(result["track"]["base_id"], edited["base_id"])
                    self.assertEqual(result["track"]["previous_base_id"], edited["base_id"])
                    self.assertEqual(result["track"]["edit_revision"], 0)
                    self.assertEqual(Path(edited["base_audio_path"]).read_bytes(), original)
                    # An ordinary external source without the reserved checked
                    # proof retains the normal automatic-processing requirement.
                    if category == "land":
                        second = store["order"][1]
                        normal = register_land_source(project, second, wrong, "external", "speaker1", result["store"]["revision"])
                        normal_item = land_audio_item(normal["items"][second])
                    else:
                        second = store["languages"]["zh"]["order"][1]
                        ordinary_row = store["languages"]["zh"]["items"][second]
                        normal = register_air_external_source(project, second, wrong, "speaker1", language="zh",
                            expected_text_revision=ordinary_row["text_revision"], expected_audio_id="")
                        normal_item = normal["external_summary"]["item"]
                    with self.assertRaisesRegex(ValueError, "外部音频未登记"):
                        adopt_locked_land_source(project, normal_item, settings, ffmpeg)
                    self.assertIn(wrong.resolve(), _task_reference_paths(normal_item, registered_source=True))
                    self.assertEqual(file_hash(source), result["track"]["base_sha256"])


if __name__ == "__main__":
    unittest.main()
