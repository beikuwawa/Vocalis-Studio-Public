"""Air languages share trigger names, never destination files or active receipts."""
from pathlib import Path
import struct
import tempfile
import threading
import unittest
import wave

from tests.test_project_layout_resources import normalized_fixture
from voicepack_backend import air_distribution, air_voicepack, compact_migration, packaging_jobs
from voicepack_backend.export_settings import ExportSettingsStore, export_directory, resolve_export_root
from voicepack_backend.project_paths import (ProjectPaths, audio_path, lyrics_directory,
    owned_generated_path, project_record, read_project_descriptor)
from voicepack_backend.project_store import ProjectDraft, ProjectStore
from voicepack_backend.storage import file_hash, write_json


def pcm(path, value):
    path.parent.mkdir(exist_ok=True, parents=True)
    with wave.open(str(path), "wb") as audio:
        audio.setparams((1, 2, 48000, 0, "NONE", ""))
        audio.writeframes(struct.pack("<hh", value, -value) * 64)


class AirRussianDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.cancel = threading.Event()

    def test_layout2_russian_roles_and_compaction_do_not_alias_other_languages(self):
        root = self.root / "L2"
        config = normalized_fixture(root)
        paths = ProjectPaths(root, config)
        for role in ("generated", "tracks", "clips"):
            self.assertEqual(paths.audio("s1", "ru", role), audio_path(root, "s1", "ru", role))
        raw = paths.audio("s1", "ru", "generated") / "qa" / "item.wav"
        self.assertEqual(owned_generated_path(root, "s1", raw, "qa"), raw)
        with self.assertRaises(ValueError):
            owned_generated_path(root, "s1", raw, "qa", language="en")
        self.assertEqual(lyrics_directory(root, "ru").name, "ru")

        settings, _ = ExportSettingsStore(root).load()
        records = {}
        for index, language in enumerate(("zh", "ru"), 1):
            destination = export_directory(root, config, settings, language=language, air=True) / "vws_ahead.wav"
            pcm(destination, index)
            key = f"air:{language}:vws_ahead"
            records[key] = dict(project_id="p1", speaker_id="s1", status="succeeded", trigger_id="vws_ahead",
                                filename=destination.name, audio_path=str(destination), export_sha256=file_hash(destination))
        write_json(project_record(root, "audio_exports.json"), {"records": records})
        plan = compact_migration.plan_compact(root)
        mapped = {r["destination"] for r in plan["files"] if r["role"] == "registered_export"}
        output = resolve_export_root(root, settings).relative_to(root)
        self.assertEqual(mapped, {(output / "all/vws_ahead.wav").as_posix(),
                                  (output / "ru/all/vws_ahead.wav").as_posix()})

    def test_compact_primary_and_three_other_languages_are_independent(self):
        project = ProjectStore(self.root / "recent.json").create_project(
            ProjectDraft(category="air", name="A", parent_dir=self.root, language="zh", speakers=["甲"]))
        config = read_project_descriptor(project)
        settings, _ = ExportSettingsStore(project).load()
        root = resolve_export_root(project, settings)
        paths = {}
        for index, code in enumerate(("zh", "jp", "en", "ru"), 1):
            state = air_voicepack.ensure_air_language(project, code, config["project_id"])
            rows = state["languages"][code]
            source = export_directory(project, dict(config, language=code), settings, language=code, air=True)
            paths[code] = source
            self.assertEqual(source, (root if code == "zh" else root / code) / "all")
            for pos, item in enumerate(rows["order"]):
                pcm(source / rows["items"][item]["filename"], 1000 * index + pos)

        def job(operation, language):
            args = dict(project_path=str(project), config=dict(config, language=language), language=language)
            return packaging_jobs.run_packaging_job(operation, args, self.cancel, lambda _: None)

        for code, source in paths.items():
            with self.subTest(language=code):
                plan = job("preview_air_distribution", code)
                self.assertTrue(plan["ok"], plan["issues"][:1])
                self.assertEqual(Path(plan["source_root"]), source)
                result = air_distribution.distribute_air_exports(project, language=code, preview=plan,
                    expected_input_signature=plan["input_signature"], allow_external=True, directory_authority=True)
                self.assertEqual(result["status"], "completed")
                audit = job("check_products", code)
                self.assertEqual(audit["ready"], 65)
                self.assertFalse(audit["issues"], audit["issues"][:1])
                selected = packaging_jobs._asset_products(project, audit)[1]
                self.assertEqual(len(selected), 164)
                for item in selected:
                    self.assertEqual(Path(item["expected_path"]).parent.parent, source.parent)
                for target in plan["targets"]:
                    for row in plan["sets"][target["name"]]:
                        actual = source.parent / target["name"] / row["filename"]
                        self.assertEqual(actual.read_bytes(), (source / row["source_filename"]).read_bytes())

        # The primary audit must not count sibling files, even if the primary
        # copy disappears. Other misplaced output should still be diagnosed.
        (paths["zh"] / "vws_ahead.wav").unlink()
        unexpected = root / "unexpected" / "vws_ahead.wav"
        pcm(unexpected, 2)
        audit = job("check_products", "zh")
        self.assertEqual(audit["ready"], 64)
        misplaced = [(r.get("item_id"), r["current_path"]) for r in audit["issues"] if r["status"] == "misplaced"]
        self.assertCountEqual(misplaced, [("vws_ahead", str(unexpected)), (None, str(unexpected))])
        self.assertNotIn(str(paths["ru"]), audit["watch_paths"])
        self.assertEqual(job("check_products", "ru")["ready"], 65)
