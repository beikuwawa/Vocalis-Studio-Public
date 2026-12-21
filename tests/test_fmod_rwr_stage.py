"""Synthetic, no-FMOD contract tests for the opt-in RWR copy."""
from pathlib import Path
import re
import threading
import unittest
import wave
from unittest.mock import patch
import xml.etree.ElementTree as ET

from tests import test_packaging_distribution as vocalis_fixture
from tests import test_packaging_fmod as fmod_fixture
from voicepack_backend import fmod, fmod_rwr as rwr, packaging_jobs
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.air_voicepack import save_air_store


class RwrStageTests(unittest.TestCase):
    def setUp(self):
        self.vocalis = vocalis_fixture.PackagingDistributionTests()
        self.vocalis.setUp()
        self.addCleanup(self.vocalis.doCleanups)
        self.fmod = fmod_fixture.PackagingFmodTests()
        self.fmod.setUp()
        self.addCleanup(self.fmod.doCleanups)
        self.project = self.vocalis.project
        self.template = self.fmod.project
        self.parent = self.fmod.root / "独立试制"
        self.parent.mkdir()
        self.root = self.fmod.engine
        self.metadata = self.root / "Metadata"
        self.destinations = []
        self.original = {}
        self.proxies = []
        self._setup_example()

    @staticmethod
    def props(**values):
        return "".join(f'<property name="{name}"><value>{value}</value></property>'
                       for name, value in values.items())

    @staticmethod
    def obj(kind, identifier, *children):
        return f'<object class="{kind}" id="{identifier}">' + "".join(children) + "</object>"

    @staticmethod
    def rel(name, *ids):
        return f'<relationship name="{name}">' + "".join(f"<destination>{i}</destination>" for i in ids) + '</relationship>'

    def put(self, relative, data):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def xml(self, sub, guid, *objects):
        body = ('<?xml version="1.0" encoding="utf-8"?>\n'
                '<objects serializationModel="Studio.02.02.00">\n<!-- preserve byte-for-byte -->\n'
                + "\n".join(objects) + "\n</objects>\n")
        return self.put("Metadata/" + sub + "/" + guid + ".xml", body.encode("utf-8"))

    def _setup_example(self):
        related = []
        for ix, (slot, parameter, name, audio, voice, beep_id, beep, proxy, preset, parameter_id) in enumerate(rwr.ROUTES):
            saved = self.vocalis.air["languages"]["zh"]["items"][slot]
            saved["filename"] = ("已审核跟踪.wav", "已审核导弹.wav")[ix]
            out = self.vocalis.all_root / saved["filename"]
            with wave.open(str(out), "wb") as wav:
                wav.setparams((1, 2, (44100, 48000)[ix], 0, "NONE", "not compressed"))
                wav.writeframes(b"\x01\x00" * (22050, 48000)[ix])
            self.destinations.append((out, name, audio))
            self.xml("AudioFile", audio, self.obj("AudioFile", audio,
                self.props(assetPath=name, length="0.9", frequencyInKHz=47, channelCount=1)))
            self.xml("AudioFile", beep_id, self.obj("AudioFile", beep_id,
                self.props(assetPath="gui/" + name, length="0.45", frequencyInKHz="44.1", channelCount=2)))
            self.put("Assets/" + name, b"old extra voice")
            self.put("Assets/gui/" + name, b"OggS original fixture, not parsed or converted")
            self.xml("ParameterPreset", preset,
                    self.obj("ParameterPreset", preset, self.props(name=parameter), self.rel("parameter", parameter_id)),
                    self.obj("GameParameter", parameter_id, self.props(initialValue=0)))
            start, length = ((0.95, 0.05), (0.5, 0.5))[ix]
            related.extend([self.obj("SingleSound", voice, self.props(start=start, length=length, looping="true"),
                                     self.rel("audioFile", audio)),
                            self.obj("SingleSound", beep, self.props(looping="true"), self.rel("audioFile", beep_id)),
                            self.obj("ParameterProxy", proxy, self.rel("modules", beep, voice),
                                     self.rel("preset", parameter_id))])
            self.proxies.append(proxy)
        save_air_store(self.project, self.vocalis.air)
        self.radar = self.xml("Event", rwr.RADAR,
            self.obj("Event", rwr.RADAR, self.props(name="alarm_radar"), self.rel("groupTracks", rwr.EXTRA_TRACK)),
            self.obj("GroupTrack", rwr.EXTRA_TRACK,
                     self.rel("modules", *(x[4] for x in rwr.ROUTES)), self.rel("mixerGroup", rwr.EXTRA_MIXER)),
            self.obj("EventMixerGroup", rwr.EXTRA_MIXER, self.rel("output", rwr.RADAR_BUS)),
            *related)
        self.standalone = self.xml("Event", rwr.STANDALONE,
            self.obj("Event", rwr.STANDALONE, self.props(name="alarm_launch_detected"), self.rel("timeline", "timeline-fixture")),
            self.obj("Timeline", "timeline-fixture", self.rel("modules", rwr.STANDALONE_BEEP)),
            self.obj("SingleSound", rwr.STANDALONE_BEEP, self.props(looping="true"), self.rel("audioFile", rwr.ROUTES[1][5])))
        self.excluded = self.put("Build/sound/aircraft_gui.bank", b"old bank")
        self.unrelated = self.put("Assets/vws/example.wav", b"unrelated")
        self.snapshot = {path.relative_to(self.root): path.read_bytes()
                         for path in self.root.rglob("*") if path.is_file()}

    def test_preview_reads_authoritative_slot_paths_not_basename(self):
        plan = rwr.run_rwr(self.project, self.template)
        self.assertIsNone(plan["prepared_project"])
        self.assertEqual([Path(row["source"]) for row in plan["tracks"]], [x[0] for x in self.destinations])
        self.assertEqual([row["parameter"] for row in plan["tracks"]], ["track", "launch"])
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_publish_isolated_copy_preserves_beeps_and_only_patches_audio_cells(self):
        with patch.object(fmod.subprocess, "Popen") as process:
            result = rwr.run_rwr(self.project, self.template, staging_parent=self.parent)
            process.assert_not_called()
        staged = Path(result["prepared_project"]).parent
        self.assertEqual(staged.parent, self.parent)
        self.assertEqual(len(list(self.parent.iterdir())), 1)
        changes = set()
        for ix, (src, name, audio_id) in enumerate(self.destinations):
            asset = Path("Assets") / name
            meta = Path("Metadata/AudioFile") / (audio_id + ".xml")
            changes.update({asset, meta})
            self.assertEqual((staged / asset).read_bytes(), src.read_bytes())
            updated = (staged / meta).read_bytes()
            clean = lambda data: re.sub(rb'(<property name="(?:length|frequencyInKHz)"><value>)[^<]+', rb'\1', data)
            self.assertEqual(clean(updated), clean(self.snapshot[meta]))
            start = ET.fromstring(updated).find("object")
            self.assertEqual(float(fmod._property(start, "length")), (0.5, 1.0)[ix])
            self.assertEqual(float(fmod._property(start, "frequencyInKHz")), (44.1, 48)[ix])
        for relative, earlier in self.snapshot.items():
            self.assertEqual((self.root / relative).read_bytes(), earlier)
            if relative.parts[0] == "Build":
                self.assertFalse((staged / relative).exists())
            elif relative not in changes:
                self.assertEqual((staged / relative).read_bytes(), earlier)


    def test_wrong_topology_no_copy(self):
        old = self.radar.read_text("utf-8")
        insertion = self.rel("modules", rwr.ROUTES[0][6], rwr.ROUTES[0][4], rwr.ROUTES[0][4])
        self.radar.write_text(old.replace(self.rel("modules", rwr.ROUTES[0][6], rwr.ROUTES[0][4]), insertion), "utf-8")
        with self.assertRaisesRegex(fmod.FmodError, "模板关系"):
            rwr.run_rwr(self.project, self.template, staging_parent=self.parent)
        self.assertFalse(any(self.parent.iterdir()))

    def test_partial_write_cancel_and_mutation_never_publish(self):
        flag = threading.Event()
        copy = rwr._copy_checked
        def interrupt(*a, **kw):
            copy(*a, **kw)
            flag.set()
        with patch.object(rwr, "_copy_checked", side_effect=interrupt):
            with self.assertRaises(InterruptedError):
                rwr.run_rwr(self.project, self.template, staging_parent=self.parent, cancellation=flag)
        self.assertFalse(any(self.parent.iterdir()))
        original = self.radar.read_bytes()
        def modify(*a, **kw):
            copy(*a, **kw)
            # Harmless textual change, but must invalidate the frozen original.
            self.radar.write_bytes(original + b"\n")
        with patch.object(rwr, "_copy_checked", side_effect=modify):
            with self.assertRaises(fmod.FmodError):
                rwr.run_rwr(self.project, self.template, staging_parent=self.parent)
        self.assertFalse(any(self.parent.iterdir()))

    def test_rejects_staging_inside_template(self):
        with self.assertRaisesRegex(fmod.FmodError, "不能放"):
            rwr.run_rwr(self.project, self.template, staging_parent=self.root)


    def test_rwr_uses_explicit_structurally_compatible_selection_without_marker(self):
        picked = {"source": "project", "project_path": str(self.template)}
        self.assertEqual(rwr.selected_rwr_project(picked), self.template)
        with self.assertRaisesRegex(fmod.FmodError, "显式选择"):
            rwr.selected_rwr_project(dict(picked, source="global"))
        old = self.radar.read_text("utf-8")
        self.radar.write_text(old.replace(rwr.EXTRA_TRACK, "missing-rwr-track"), "utf-8")
        with self.assertRaisesRegex(fmod.FmodError, "路由不完整"):
            rwr.selected_rwr_project(picked)
        self.radar.unlink()
        for _, _, identifier in self.destinations:
            (self.root / "Metadata/AudioFile" / (identifier + ".xml")).unlink()
        self.assertIsNone(rwr.selected_rwr_project(picked))

    def test_rwr_rolls_back_partial_publish_without_launching_build(self):
        result = rwr.run_rwr(self.project, self.template, staging_parent=self.parent)
        engine = Path(result["prepared_project"])
        expected = {p: p.read_bytes() for item in result["tracks"]
                    for p in (engine.parent / item["target"], engine.parent / item["metadata"])}
        for source, _, _ in self.destinations:
            self.vocalis._wav(source, amplitude=60)
        token = threading.Event()
        rows = rwr._sources(self.project, token)
        plan = fmod.prepare_build(self.fmod.executable, engine, "Desktop")
        stamps = {str(path): fmod._identity(path) for path in expected if path.suffix == ".xml"}
        original_replace = rwr.os.replace
        second = engine.parent / rows[0]["target"]
        def maybe_fail(prepared, target):
            if target == second:
                raise OSError("simulated asset lock")
            return original_replace(prepared, target)
        with patch.object(rwr.os, "replace", side_effect=maybe_fail):
            with self.assertRaisesRegex(OSError, "asset lock"):
                rwr.apply_working_copy(plan, rows, {"metadata_identities": stamps}, token, backup_base=self.parent / "app-cache")
        self.assertEqual({p: p.read_bytes() for p in expected}, expected)

    def test_legacy_copy_stage_syncs_once_but_is_not_an_auto_build_template(self):
        result = rwr.run_rwr(self.project, self.template, staging_parent=self.parent)
        engine = Path(result["prepared_project"])
        for source, _, _ in self.destinations:
            self.vocalis._wav(source, amplitude=150)
        role_files = {"betty": "vws_chaff_flare_low.wav", "rita": "fixture.wav",
                      "xiao906": "vws_critical_angle_2.wav"}
        for idx, (role, filename) in enumerate(role_files.items()):
            src = self.vocalis.output / role / filename
            self.vocalis._wav(src, amplitude=12 + idx)
            asset = engine.parent / "Assets" / "vws" / role / filename
            asset.parent.mkdir(parents=True, exist_ok=True)
            asset.write_bytes(b"previous role bytes")
        fmod.save_fmod_association(self.project, str(engine), "Desktop", expected_revision=0)
        token = threading.Event()
        inspected = packaging_jobs.run_packaging_job("inspect_fmod",
            dict(project_path=str(self.project), config=self.vocalis.config), token, lambda _: None,
            settings_directory=self._general(self.fmod.executable))
        self.assertFalse(inspected["can_build"])
        self.assertIn("基准工程", inspected["build_error"])
        bank_dir = engine.parent / "Build" / "桌面输出"
        bank_dir.mkdir(parents=True)
        for name in rwr.RWR_BANK_NAMES:
            (bank_dir / name).write_bytes(b"previous bank")
        def mock_studio(argv, **_):
            self.assertEqual(argv[-1], str(engine))
            for role, filename in role_files.items():
                source = self.vocalis.output / role / filename
                self.assertEqual((engine.parent / "Assets/vws" / role / filename).read_bytes(), source.read_bytes())
            for row in result["tracks"]:
                self.assertEqual((engine.parent / row["target"]).read_bytes(), Path(row["source"]).read_bytes())
                self.assertEqual(fmod._property(ET.parse(engine.parent / row["metadata"]).find("object"),
                                                "frequencyInKHz"), "16")
            for name in rwr.RWR_BANK_NAMES:
                (bank_dir / name).write_bytes(b"simulated fresh output")
            return fmod_fixture._Process()
        # The original stand-alone RWR staging interface still supports this July copy.
        plan = fmod.prepare_build(self.fmod.executable, engine, "Desktop", build_bank=fmod.AIRCRAFT_GUI_BANK)
        products = [dict(expected_path=str(self.vocalis.output / role / filename),
                         asset_relative_path=f"vws/{role}/{filename}") for role, filename in role_files.items()]
        mapping = fmod.inspect_existing_vws(plan, self.vocalis.output, products)
        self.assertTrue(mapping["verified"], mapping)
        self.assertEqual(mapping["required_count"], len(role_files))
        rows = rwr._sources(self.project, token)
        def prepare_rwr(ready, staged):
            metadata = engine.parent / "Metadata/AudioFile"
            for path in [metadata, *(engine.parent / r["metadata"] for r in rows)]:
                staged["metadata_identities"][str(path)] = fmod._identity(path)
            return rwr.apply_working_copy(ready, rows, staged, token)
        with patch.object(fmod, "synchronize_product_assets", wraps=fmod.synchronize_product_assets) as sync, \
                patch.object(rwr.ApplicationPaths, "cache_dir", self.parent), \
                patch.object(fmod.subprocess, "Popen", side_effect=mock_studio) as launch:
            built = fmod.execute_synchronized_build(plan, mapping, rwr=prepare_rwr)
        launch.assert_called_once()
        sync.assert_called_once()
        self.assertEqual(built["status"], "succeeded", built["message"])
        backups = list((self.parent / "fmod-rwr-backups").glob("*/previous_banks/Build/*/*.bank"))
        self.assertEqual(len(backups), 2)
        self.assertTrue(all(path.read_bytes() == b"previous bank" for path in backups))
        for relative, data in self.snapshot.items():
            self.assertEqual((self.root / relative).read_bytes(), data)

    def test_build_requires_both_banks_and_never_runs_fmod_on_failed_rwr_preparation(self):
        original = self.template
        plan = dict(project_path=str(original), output_paths=[str(self.fmod.output)])
        mapping = {"fmod_info": {"project_path": str(original)}}
        sync = {"status": "succeeded", "plan": {"metadata_identities": {}, "mappings": [], "products": []}}
        with patch.object(fmod, "synchronize_product_assets", return_value=sync), \
                patch.object(fmod, "execute_build", return_value={
                    "status": "succeeded", "outputs": [str(self.fmod.output / "aircraft_gui.bank")]}) as build:
            missing = fmod.execute_synchronized_build(plan, mapping, rwr=lambda *_: ({}, "temp backup", {}))
            self.assertEqual(missing["status"], "unverified")
            self.assertIn("aircraft_gui", missing["message"])
            build.assert_called_once()
            build.reset_mock()
            def fail(*_):
                raise OSError("failed to prepare RWR copy")
            failed = fmod.execute_synchronized_build(plan, mapping, rwr=fail)
            self.assertEqual(failed["status"], "failed")
            build.assert_not_called()

    def _general(self, exe):
        directory = self.fmod.root / "private-settings"
        store = AppSettingsStore(directory)
        if not store.load()["general"].get("fmod_executable"):
            store.save_general({"fmod_executable": str(exe)}, expected_revision=store.load()["revision"])
        return directory


if __name__ == "__main__":
    unittest.main()
