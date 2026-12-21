"""Scoped regressions for portable sessions, imported labels and land paths."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from voicepack_backend.annotations import AnnotationStore
from voicepack_backend.export_settings import (
    ExportSettingsStore, land_export_directories, land_export_path_candidates,
)
from voicepack_backend.inference_references import ReferenceSnapshots
from voicepack_backend.land_lyrics import load_default_land_template, parse_land_import
from voicepack_backend.land_voicepack import resolve_land_item_speakers
from voicepack_backend.storage import write_json
from voicepack_ui.inference_session import session_route
from voicepack_ui.project_store import ProjectDraft, ProjectStore


class SessionAndSourceCompatibility(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="vocalis 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_local_session_reuses_same_version_only(self):
        bundle = SimpleNamespace(runtime_python=sys.executable, source_root=self.root, local_source={})
        request = dict(project_id="p", speaker_id="s", gsv_version="v4",
                       device_selection={"mode": "cpu"})
        with patch("voicepack_backend.bundles.request_bundle", return_value=bundle), \
                patch("voicepack_backend.bundles.snapshot_identity", return_value="legacy"), \
                patch("voicepack_backend.bundles.request_runtime_identity", return_value="same-python"), \
                patch("voicepack_backend.resident_inference.local_adapter_fingerprint", return_value="native"):
            first = session_route(request)[0]
            self.assertEqual(first, session_route(request)[0])
            self.assertNotEqual(first, session_route(dict(request, gsv_version="v2ProPlus"))[0])
            bundle.source_root = self.root / "second"
            self.assertNotEqual(first, session_route(request)[0])

    def test_snapshot_refuses_changed_input_then_pins_main_and_auxiliary_audio(self):
        primary, auxiliary = self.root / "main.wav", self.root / "aux.wav"
        primary.write_bytes(b"primary")
        auxiliary.write_bytes(b"aux")
        request = dict(project_id="p", project_path=str(self.root), speaker_id="s",
                       inputs={"ref_audio_path": str(primary)},
                       parameters={"aux_ref_audio_paths": [str(auxiliary)]})
        store = ReferenceSnapshots()
        capture = store.capture(request)
        auxiliary.write_bytes(b"new auxiliary")
        with self.assertRaisesRegex(ValueError, "发生变化"):
            store.prepare(request, capture)
        frozen = store.prepare(request, store.capture(request))
        primary.write_bytes(b"later")
        auxiliary.write_bytes(b"later")
        self.assertEqual(Path(frozen["inputs"]["ref_audio_path"]).read_bytes(), b"primary")
        self.assertEqual(Path(frozen["parameters"]["aux_ref_audio_paths"][0]).read_bytes(), b"new auxiliary")

    def test_list_roundtrip_preserves_name_and_explicit_remapping(self):
        projects = ProjectStore(self.root / "recent.json")
        project = projects.create_project(ProjectDraft("air", "测试", self.root, "jp", ["甲"]))
        from voicepack_backend.training_drafts import TrainingDraftStore
        config = projects.load_project(project)
        drafts = TrainingDraftStore(project, config)
        drafts.save(drafts.load())
        speaker = config["speakers"][0]["id"]
        store = AnnotationStore(project, speaker)
        audio = self.root / "音频"
        audio.mkdir()
        (audio / "a.wav").write_bytes(b"one")
        (audio / "b.wav").write_bytes(b"two")
        old = self.root / "offline" / "b.wav"
        source = self.root / "in.list"
        line = "a.wav|甲|JP|呼号\\|一\\n次の行\n"
        source.write_text(line + f"{old}|甲|JP|二\n", encoding="utf-8")
        active = store.import_list(source, str(audio), confirmed_mapping=True)
        saved = store.read_revision(active["revision"])
        self.assertEqual(saved["rows"][0]["text"], "呼号|一\n次の行")
        self.assertEqual(Path(saved["rows"][1]["path"]), audio / "b.wav")
        self.assertFalse(any(row["reviewed"] for row in saved["rows"]))
        destination = self.root / "out.list"
        store.export_list(destination)
        self.assertEqual(destination.read_text("utf-8"), line + f"{audio / 'b.wav'}|甲|JP|二\n")

    def test_land_default_inferred_only_for_one_speaker(self):
        parsed = {"has_speaker_column": True, "items": [
            {"item_id": "first", "filename": "a.wav", "text": "测试"}]}
        config = {"speakers": [{"name": "甲", "id": "a"}]}
        self.assertEqual(resolve_land_item_speakers(parsed, config), {"first": "a"})
        config["speakers"].append({"name": "乙", "id": "b"})
        with self.assertRaisesRegex(ValueError, "默认说话人"):
            resolve_land_item_speakers(parsed, config)
        self.assertEqual(resolve_land_item_speakers(parsed, config, "b"), {"first": "b"})

    def test_land_fallback_workbook_is_readable(self):
        projects = ProjectStore(self.root / "recent.json")
        with patch("voicepack_ui.project_store.TEMPLATE_PATH", self.root / "absent.xlsx"):
            project = projects.create_project(ProjectDraft("land", "陆战", self.root, "zh", ["甲"], "later"))
        config = projects.load_project(project)
        workbook = project / config["lyrics"]["template_path"]
        self.assertEqual(len(parse_land_import(workbook)["items"]), len(load_default_land_template()["items"]))

    def test_existing_land_machine_roots_reused_without_duplicating_files(self):
        write_json(self.root / "info/project.json", dict(schema_version=2, layout_version=2, project_id="p",
                  category="land", name="test", speakers=[], language="zh", storage_profile="compact-v1"))
        root = self.root / "导出成品"
        for key in ("crew", "radio"):
            (root / key).mkdir(parents=True)
        settings, _ = ExportSettingsStore(self.root).ensure()
        self.assertEqual({path.name for path in root.iterdir()}, {"crew", "radio"})
        template = load_default_land_template()
        items = template["items"]
        store = {"groups": template["groups"], "items": {row["item_id"]: row for row in items}}
        with patch("voicepack_backend.land_voicepack.load_land_store", return_value=store):
            outputs = land_export_directories(self.root, settings, items)
            self.assertEqual({path.relative_to(root).parts[0] for path in outputs.values()}, {"crew", "radio"})
            (root / "无线电").mkdir()
            row = next(item for item in items if item["group_id"] == "situation")
            reads = land_export_path_candidates(self.root, settings, [row])[row["item_id"]]
            self.assertEqual(reads, tuple(root / key / "situation" / row["filename"]
                                          for key in ("无线电", "radio")))


if __name__ == "__main__":
    unittest.main()
