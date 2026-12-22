"""Isolated FMOD metadata and process-substitute checks; no FMOD is launched."""
import tempfile
import os
import time
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import fmod
from voicepack_backend.recognition_extension import RecognitionExtensionError, generate_recognition_info
from voicepack_backend.storage import read_json, write_json


class _Process:
    def __init__(self, action=None, exit_code=0):
        if action:
            action()
        self.stdout = iter(["FMOD build fixture\n"])
        self.exit_code = exit_code
        self.pid = 12345

    def poll(self):
        return self.exit_code

    def wait(self, timeout=None):
        return self.exit_code


class DirectVwsSyncTests(unittest.TestCase):
    def test_copies_existing_and_new_wavs_without_registry(self):
        import wave
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            selected = root / "fmod" / "sounds.fspro"
            assets = selected.parent / "Assets"
            products = root / "output"
            for role in ("betty", "rita", "xiao906"):
                (assets / "vws" / role).mkdir(parents=True)
                (products / role).mkdir(parents=True)
            selected.write_text("project marker")
            def wav(path, byte):
                with wave.open(str(path), "wb") as f:
                    f.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                    f.writeframes(byte * 32)
            source, target = products / "betty" / "vws_test.wav", assets / "vws/betty/vws_test.wav"
            unrelated = assets / "vws/rita/keep.wav"
            wav(source, b"a"); wav(target, b"b"); wav(unrelated, b"c")
            before = {str(p.relative_to(selected.parent)) for p in selected.parent.rglob("*")}
            info = {"project_path": str(selected), "asset_mapping": {"assets_root": str(assets)}}
            row = {"expected_path": str(source), "asset_relative_path": "vws/betty/vws_test.wav"}
            with patch.object(fmod, "_registered_asset_paths", side_effect=AssertionError("no XML scan")), \
                 patch.object(fmod, "_cached_asset_sha", side_effect=AssertionError("no SHA")):
                plan = fmod.inspect_existing_vws(info, products, [row])
                self.assertTrue(plan["verified"], plan)
                result = fmod.synchronize_product_assets(plan)
                self.assertEqual(result["status"], "succeeded", result)
                self.assertEqual(result["updated"], [str(target.resolve())])
                self.assertEqual(target.read_bytes(), source.read_bytes())
                self.assertEqual(unrelated.read_bytes()[-32:], b"c" * 32)
                self.assertEqual(before, {str(p.relative_to(selected.parent)) for p in selected.parent.rglob("*")})
                self.assertEqual(fmod.synchronize_product_assets(
                    fmod.inspect_existing_vws(info, products, [row]))["updated"], [])
                new_source = products / "betty/new.wav"
                wav(new_source, b"d")
                new_target = assets / "vws/betty/new.wav"
                absent = dict(expected_path=str(new_source), asset_relative_path="vws/betty/new.wav")
                plan = fmod.inspect_existing_vws(info, products, [absent])
                self.assertTrue(plan["can_synchronize"], plan)
                result = fmod.synchronize_product_assets(plan)
                self.assertEqual(result["updated"], [str(new_target)])
                self.assertEqual(new_target.read_bytes(), new_source.read_bytes())
                self.assertEqual(before | {str(new_target.relative_to(selected.parent))},
                                 {str(p.relative_to(selected.parent)) for p in selected.parent.rglob("*")})

    def test_cancelled_direct_copy_recovers_changed_bytes_without_sidecar(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); selected = root / "fmod/sounds.fspro"
            assets = selected.parent / "Assets"; products = root / "output"
            for role in ("betty", "rita", "xiao906"):
                (assets / "vws" / role).mkdir(parents=True)
                (products / role).mkdir(parents=True)
            selected.write_text("project marker")
            source = products / "betty/a.wav"; source.write_bytes(b"new audio")
            target = assets / "vws/betty/a.wav"; target.write_bytes(b"original audio")
            new_source = products / "betty/new.wav"; new_source.write_bytes(b"new asset")
            new_target = assets / "vws/betty/new.wav"
            before = {str(p.relative_to(selected.parent)) for p in selected.parent.rglob("*")}
            info = {"project_path": str(selected), "asset_mapping": {"assets_root": str(assets)}}
            plan = fmod.inspect_existing_vws(info, products,
                [{"expected_path": str(new_source), "asset_relative_path": "vws/betty/new.wav"},
                 {"expected_path": str(source), "asset_relative_path": "vws/betty/a.wav"}])
            def stop_after_first_write():
                return target.read_bytes() == b"new audio"
            result = fmod.synchronize_product_assets(plan, cancelled=stop_after_first_write)
            self.assertEqual(result["status"], "cancelled", result)
            self.assertTrue(result["rollback_complete"])
            self.assertEqual(target.read_bytes(), b"original audio")
            self.assertFalse(new_target.exists())
            self.assertEqual(before, {str(p.relative_to(selected.parent)) for p in selected.parent.rglob("*")})

class PackagingFmodTests(unittest.TestCase):
    def setUp(self):
        # Process tests below substitute only the CLI and its owned Job. No
        # actual application process or user's FMOD GUI is ever attached.
        job = patch("voicepack_ui.win_job.WindowsJob")
        self.job_factory = job.start()
        self.addCleanup(job.stop)
        temporary = tempfile.TemporaryDirectory(prefix="FMOD 校对打包 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.install = self.root / "FMOD Studio 2.02.22"
        self.install.mkdir()
        for name in ("FMOD Studio.exe", "fmodstudio.exe"):
            (self.install / name).write_bytes(b"MZ-not-executable-fixture")
        notes = self.install / "documentation" / "revision_studio.txt"
        notes.parent.mkdir()
        notes.write_text("6/5/24 2.02.22 - Studio Tool minor release (build 142841)\n", encoding="utf8")
        self.executable = self.install / "FMOD Studio.exe"
        self.engine = self.root / "声音工程"
        self.engine.mkdir()
        self.project = self.engine / "中文工程.fspro"
        self.project.write_text('<objects serializationModel="Studio.02.02.00"/>', encoding="utf8")
        self.guid = "{01234567-0123-0123-0123-012345678901}"
        metadata = self.engine / "Metadata"
        (metadata / "Platform").mkdir(parents=True)
        self.workspace = metadata / "Workspace.xml"
        self.workspace.write_text('<objects serializationModel="Studio.02.02.00"><object class="Workspace">'
            '<relationship name="platforms"><destination>' + self.guid + '</destination></relationship>'
            '</object></objects>', encoding="utf8")
        self.platform = metadata / "Platform" / (self.guid + ".xml")
        self.platform.write_text('<objects serializationModel="Studio.02.02.00"><object class="Platform" id="' + self.guid + '">'
            '<property name="name"><value>Desktop</value></property>'
            '<property name="subDirectory"><value>桌面输出</value></property>'
            '</object></objects>', encoding="utf8")
        self.output = self.engine / "Build" / "桌面输出"

    def test_detect_highest_verified_202_from_standard_candidate_paths_only(self):
        import os
        if os.name != "nt":
            self.skipTest("Windows discovery")
        others = []
        for version in ("2.02.40", "2.03.01", "2.02.99"):
            directory = self.root / version
            docs = directory / "documentation"
            docs.mkdir(parents=True)
            (docs / "revision_studio.txt").write_text("1/1/25 " + version + " - Studio Tool", "utf-8")
            gui = directory / "FMOD Studio.exe"
            gui.write_bytes(b"MZ-gui-fixture")
            if version != "2.02.99":
                (directory / "fmodstudio.exe").write_bytes(b"MZ-cli-fixture")
            others.append(gui)
        with patch.object(fmod, "_automatic_executable_candidates", return_value=[self.executable, *others]), \
                patch.object(fmod.subprocess, "Popen") as launch:
            self.assertEqual(fmod.discover_fmod_executable(self.project), str(others[0]))
            other_schema = self.project.read_text("utf-8").replace("Studio.02.02.00", "Studio.02.03.00")
            self.project.write_text(other_schema, "utf-8")
            self.assertEqual(fmod.discover_fmod_executable(self.project), "")
            launch.assert_not_called()
        with patch.object(fmod, "_automatic_executable_candidates", return_value=[]):
            self.assertEqual(fmod.discover_fmod_executable(), "")

    def test_documented_cli_and_exact_metadata_output_no_asset_sync(self):
        info = fmod.inspect_fmod(self.executable, self.project, "Desktop")
        self.assertTrue(info["can_build"], info["message"])
        self.assertTrue(info["can_debug"])
        self.assertEqual(info["version"], "2.02.22")
        self.assertEqual(info["argv"], [str(self.install / "fmodstudio.exe"), "-build", "-platforms", "Desktop", str(self.project)])
        self.assertEqual(info["cwd"], str(self.install))
        self.assertEqual(info["output_paths"], [str(self.output)])
        self.assertFalse(info["asset_mapping"]["verified"])
        self.assertFalse(self.output.exists())

    def test_workspace_default_directory_self_closing_properties(self):
        original = self.workspace.read_text("utf-8")
        def configure(extra):
            self.workspace.write_text(original.replace('</object>', extra + '</object>'), "utf-8")
            return fmod.inspect_fmod(self.executable, self.project)
        empty = ('<property name="builtBanksOutputDirectory" />'
                 '<property name="sharedAudioSourceDirectory" />')
        info = configure(empty)
        self.assertTrue(info["can_build"], info["message"])
        self.assertEqual(info["output_paths"], [str(self.output)])
        self.assertEqual(info["asset_mapping"]["assets_root"], str(self.engine / "Assets"))
        for invalid in ('<property name="builtBanksOutputDirectory"><unknown /></property>',
                        '<property name="sharedAudioSourceDirectory">Assets</property>',
                        empty + '<property name="builtBanksOutputDirectory" />'):
            self.assertFalse(configure(invalid)["can_build"], invalid)
        self.workspace.write_text(original, "utf-8")
        self.platform.write_text(self.platform.read_text("utf-8").replace(
            '<property name="subDirectory"><value>桌面输出</value></property>',
            '<property name="subDirectory" />'), "utf-8")
        self.assertFalse(fmod.inspect_fmod(self.executable, self.project)["can_build"])

    def test_202_workspace_accepts_referenced_201_platform_without_relaxing_path_or_model(self):
        original = self.platform.read_text("utf-8")
        inherited = original.replace("Studio.02.02.00", "Studio.02.01.00")
        self.platform.write_text(inherited, "utf-8")
        self.assertTrue(fmod.inspect_fmod(self.executable, self.project, "Desktop")["can_build"])
        self.assertFalse(fmod.inspect_fmod(self.executable, self.project, "Missing")["can_build"])
        self.platform.write_text(inherited.replace("桌面输出", "../escape"), "utf-8")
        self.assertFalse(fmod.inspect_fmod(self.executable, self.project)["can_build"])
        self.platform.write_text(original.replace("Studio.02.02.00", "Studio.02.03.00"), "utf-8")
        self.assertFalse(fmod.inspect_fmod(self.executable, self.project)["can_build"])

    def test_unknown_version_or_project_schema_blocks_build_but_valid_debug_remains(self):
        (self.install / "documentation" / "revision_studio.txt").unlink()
        info = fmod.inspect_fmod(self.executable, self.project)
        self.assertFalse(info["can_build"])
        self.assertEqual(info["version"], "")  # Folder text is not version evidence.
        self.assertTrue(info["can_debug"])
        self.project.write_text('<objects serializationModel="Studio.02.03.00"/>', encoding="utf8")
        info = fmod.inspect_fmod(self.executable, self.project)
        self.assertFalse(info["can_build"])
        self.assertTrue(info["can_debug"])
        self.project.write_text("broken XML", encoding="utf8")
        self.assertFalse(fmod.inspect_fmod(self.executable, self.project)["can_debug"])

    def test_stale_plan_and_invalid_platform_never_start_process(self):
        self.assertFalse(fmod.inspect_fmod(self.executable, self.project, "NotConfigured")["can_build"])
        plan = fmod.prepare_build(self.executable, self.project, "Desktop")
        self.platform.write_text(self.platform.read_text("utf8").replace("桌面输出", "新输出"), encoding="utf8")
        with patch.object(fmod.subprocess, "Popen") as start:
            with self.assertRaises(fmod.FmodError):
                fmod.execute_build(plan)
            start.assert_not_called()

    def test_exit_zero_with_only_old_bank_is_unverified_new_bank_is_confirmed(self):
        self.output.mkdir(parents=True)
        bank = self.output / "Master.bank"
        bank.write_bytes(b"old bank fixture")
        plan = fmod.prepare_build(self.executable, self.project)
        with patch.object(fmod.subprocess, "Popen", return_value=_Process()):
            result = fmod.execute_build(plan)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["outputs"], [])
        plan = fmod.prepare_build(self.executable, self.project)
        with patch.object(fmod.subprocess, "Popen", side_effect=lambda *a, **k: _Process(lambda: bank.write_bytes(b"new bank fixture plus"))), \
                patch.object(fmod.time, "time_ns", return_value=time.time_ns() - 1_000_000_000):
            result = fmod.execute_build(plan)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["outputs"], [str(bank)])
        self.assertEqual(result["logs"], ["FMOD build fixture"])
        plan = fmod.prepare_build(self.executable, self.project)
        with patch.object(fmod.subprocess, "Popen", return_value=_Process(exit_code=4)):
            result = fmod.execute_build(plan)
        self.assertEqual((result["status"], result["exit_code"]), ("failed", 4))

    def test_same_project_lock_and_debug_are_separate_from_build(self):
        with fmod._build_lease(self.project):
            with self.assertRaises(fmod.FmodError):
                with fmod._build_lease(self.project):
                    self.fail("duplicate build lease acquired")
        with patch.object(fmod.subprocess, "Popen", return_value=_Process()) as start:
            result = fmod.open_debug(self.executable, self.project)
        self.assertEqual(result["status"], "opened")
        self.assertEqual(start.call_args.args[0], [str(self.executable), str(self.project)])
        self.assertNotIn("-build", start.call_args.args[0])

    def test_new_bank_with_older_filesystem_clock_is_still_a_new_observation(self):
        self.output.mkdir(parents=True)
        bank = self.output / 'New.bank'
        plan = fmod.prepare_build(self.executable, self.project)
        def build():
            bank.write_bytes(b'new isolated bank fixture')
            os.utime(bank, ns=(1_000_000_000, 1_000_000_000))
        with patch.object(fmod.subprocess, 'Popen', side_effect=lambda *a, **k: _Process(build)):
            result = fmod.execute_build(plan)
        self.assertEqual(result['status'], 'succeeded')
        self.assertEqual(result['outputs'], [str(bank)])

    def test_old_banks_in_another_platform_do_not_prove_this_build(self):
        second = '{11234567-0123-0123-0123-012345678901}'
        text = self.workspace.read_text(encoding='utf-8').replace('</relationship>',
            '<destination>' + second + '</destination></relationship>')
        self.workspace.write_text(text, encoding='utf-8')
        source = self.platform.read_text(encoding='utf-8').replace(self.guid, second).replace('Desktop', 'Other').replace('桌面输出', 'OtherOutput')
        (self.platform.parent / (second + '.xml')).write_text(source, encoding='utf-8')
        other = self.engine / 'Build/OtherOutput'
        other.mkdir(parents=True)
        (other / 'Old.bank').write_bytes(b'old other-platform fixture')
        self.output.mkdir(parents=True)
        bank = self.output / 'New.bank'
        plan = fmod.prepare_build(self.executable, self.project)
        with patch.object(fmod.subprocess, 'Popen', side_effect=lambda *a, **k: _Process(lambda: bank.write_bytes(b'new first-platform fixture'))):
            result = fmod.execute_build(plan)
        self.assertEqual(result['status'], 'unverified')

    def test_custom_output_root_and_platform_traversal_are_not_guessed(self):
        configured = self.root / "实际 bank 输出"
        self.workspace.write_text(self.workspace.read_text("utf8").replace(
            '<object class="Workspace">', '<object class="Workspace"><property name="builtBanksOutputDirectory"><value>'
            + str(configured) + '</value></property>'), encoding="utf8")
        info = fmod.inspect_fmod(self.executable, self.project)
        self.assertTrue(info["can_build"], info["message"])
        self.assertEqual(info["output_paths"], [str(configured / "桌面输出")])
        self.platform.write_text(self.platform.read_text("utf8").replace("桌面输出", "../outside"), encoding="utf8")
        self.assertFalse(fmod.inspect_fmod(self.executable, self.project)["can_build"])

    def test_selected_aircraft_gui_scope_requires_fresh_pair_and_ignores_master(self):
        self.output.mkdir(parents=True, exist_ok=True)
        asset = self.output / 'aircraft_gui.assets.bank'
        asset.write_bytes(b'old assets')
        with patch.object(fmod.subprocess, 'Popen', return_value=_Process()):
            plan = fmod.prepare_build(str(self.executable), str(self.project), 'Desktop',
                                      build_bank=fmod.AIRCRAFT_GUI_BANK)
            self.assertEqual(plan['argv'][-5:], ['-banks', 'aircraft_gui', '-platforms', 'Desktop', str(self.project)])
            def write_banks(*args, **kwargs):
                (self.output / 'Master.bank').write_bytes(b'new master')
                (self.output / 'aircraft_gui.bank').write_bytes(b'fresh main')
                return _Process()
            with patch.object(fmod.subprocess, 'Popen', side_effect=write_banks):
                self.assertEqual(fmod.execute_build(plan)['status'], 'unverified')
            plan = fmod.prepare_build(str(self.executable), str(self.project), 'Desktop',
                                      build_bank=fmod.AIRCRAFT_GUI_BANK)
            def write_pair(*args, **kwargs):
                write_banks()
                asset.write_bytes(b'fresh assets')
                return _Process()
            with patch.object(fmod.subprocess, 'Popen', side_effect=write_pair):
                result = fmod.execute_build(plan)
            self.assertEqual(result['status'], 'succeeded')
            self.assertEqual({Path(path).name for path in result['outputs']}, fmod.AIRCRAFT_GUI_OUTPUTS)

    def test_land_build_runs_both_banks_under_one_lease_and_requires_four_fresh_files(self):
        self.output.mkdir(parents=True, exist_ok=True)
        crew, common = '_crew_dialogs_ground_en_us', '_crew_dialogs_common_en'
        targets = {f'{bank}{suffix}.bank' for bank in (crew, common) for suffix in ('', '.assets')}
        second_assets = self.output / f'{common}.assets.bank'
        project_lease = fmod._build_lease

        for outcome, status in (('missing', 'unverified'), ('stale', 'unverified'),
                                ('empty', 'unverified'), ('failed', 'failed'),
                                ('fresh', 'succeeded')):
            with self.subTest(common_assets=outcome):
                for name in targets:
                    (self.output / name).unlink(missing_ok=True)
                if outcome == 'stale':
                    second_assets.write_bytes(b'old second-bank assets')
                plan = fmod.prepare_build(self.executable, self.project, 'Desktop',
                                          build_banks=fmod.LAND_BUILD_BANKS)
                commands = []

                def start(argv, **_kwargs):
                    bank = argv[argv.index('-banks') + 1]
                    commands.append(list(argv[-5:]))
                    with self.assertRaises(fmod.FmodError):
                        with project_lease(self.project):
                            self.fail('FMOD launched without the project lock')
                    (self.output / 'Master.bank').write_bytes(bank.encode('ascii'))
                    (self.output / f'{bank}.bank').write_bytes(b'fresh bank')
                    assets = self.output / f'{bank}.assets.bank'
                    if bank == crew or outcome in ('fresh', 'failed'):
                        assets.write_bytes(b'fresh assets')
                    elif outcome == 'empty':
                        assets.write_bytes(b'')
                    return _Process(exit_code=4 if bank == common and outcome == 'failed' else 0)

                with patch.object(fmod, '_build_lease', wraps=project_lease) as acquire, \
                        patch.object(fmod.subprocess, 'Popen', side_effect=start):
                    result = fmod.execute_build(plan)
                acquire.assert_called_once_with(plan['project_path'])
                self.assertEqual(commands, [['-banks', bank, '-platforms', 'Desktop', str(self.project)]
                                            for bank in (crew, common)])
                self.assertEqual(result['status'], status)
                self.assertEqual({Path(path).name for path in result['outputs']},
                                 targets if outcome == 'fresh' else set())
                if outcome == 'failed':
                    self.assertEqual(result['exit_code'], 4)

    def _native_log_build(self, version, fault=""):
        """Simulate a CLI that writes its bank pair and then stalls at shutdown."""
        if os.name != "nt":
            self.skipTest("Windows Job and native log recovery")
        notes = self.install / "documentation/revision_studio.txt"
        notes.write_text(version + " - Studio Tool", encoding="utf8")
        local = self.root / (version + fault)
        logs = local / "FMOD Studio/Logs"
        logs.mkdir(parents=True)
        self.output.mkdir(parents=True, exist_ok=True)
        for bank in fmod.LAND_BUILD_BANKS:
            (self.output / (bank + ".bank")).write_bytes(b"old")
            (self.output / (bank + ".assets.bank")).write_bytes(b"old")
        plan = fmod.prepare_build(self.executable, self.project, "Desktop", build_banks=fmod.LAND_BUILD_BANKS)
        job = self.job_factory.return_value
        job.reset_mock()
        job.active_processes.return_value = 0
        now = 0

        def launch(argv, **kwargs):
            bank = argv[argv.index("-banks") + 1]
            (self.output / (bank + ".bank")).write_bytes(b"new bank")
            if fault != "stale":
                (self.output / (bank + ".assets.bank")).write_bytes(b"new assets")
            path = logs / (bank + "_log.txt")
            project = self.project if fault != "project" else self.root / "other.fspro"
            target = "masterbank" if fault == "bank" else bank
            platform = "Other" if fault == "platform" else "Desktop"
            records = [f'[Command Line]Loading project "{project}"...',
                       f'[Command Line]Build Status: Building "{target}" for {platform}...']
            if fault != "no-success":
                records.append("[Command Line]Build completed successfully.")
            if fault != "not-closed":
                records.append("Closing Logging: " + path.as_posix())
            path.write_text("".join("- 2026-01-01 12:00:00 " + line + "\n" for line in records), "utf8")
            process = _Process(exit_code=None)
            started = now

            def poll():
                nonlocal now
                if process.exit_code is None:
                    now += 2
                    # An unrecovered process eventually exits unsuccessfully, bounding the test.
                    if now - started >= (4 if fault == "failed" else 12):
                        process.exit_code = 4
                return process.exit_code

            def terminate():
                if fault != "cancel":
                    self.assertGreaterEqual(now - started, 5)
                process.exit_code = 1

            process.poll = poll
            job.terminate.side_effect = terminate
            return process

        with patch.dict(os.environ, LOCALAPPDATA=str(local)), \
                patch.object(fmod, "time", wraps=time) as clock, \
                patch.object(fmod, "_fmod_log_owned_by", return_value=fault != "foreign") as owned, \
                patch.object(fmod.subprocess, "Popen", side_effect=launch):
            clock.monotonic.side_effect = lambda: now
            result = fmod.execute_build(plan, cancelled=lambda: fault == "cancel" and now >= 4)
        if version in ("2.02.22", "2.02.26"):
            self.assertEqual([call.args[1] for call in owned.call_args_list], [12345] if fault else [12345, 12345])
        else:
            owned.assert_not_called()
        return result

    def test_native_log_recovers_both_stalled_land_commands(self):
        for version in ("2.02.22", "2.02.26"):
            with self.subTest(version=version):
                result = self._native_log_build(version)
                self.assertEqual(result["status"], "succeeded")
                self.assertEqual(len(result["outputs"]), 4)
                commands = result["command_results"]
                self.assertEqual([row["bank"] for row in commands], list(fmod.LAND_BUILD_BANKS))
                self.assertEqual([row["cleanup"]["job_active_processes"] for row in commands], [0, 0])
                self.assertEqual(self.job_factory.return_value.active_processes.call_count, 2)

    def test_native_log_recovery_requires_owned_closed_success_and_both_fresh_banks(self):
        for fault in ("foreign", "project", "bank", "platform", "no-success", "not-closed",
                      "stale", "failed", "cancel", "unsupported"):
            with self.subTest(fault=fault):
                result = self._native_log_build("2.02.23" if fault == "unsupported" else "2.02.26", fault)
                self.assertEqual(result["status"], "cancelled" if fault == "cancel" else "failed")
                self.assertEqual(result["outputs"], [])
                self.job_factory.return_value.active_processes.assert_not_called()

    def test_land_without_audio_table_still_copies_before_build(self):
        products = self.root / 'products'
        products.mkdir()
        source = products / 'dialog.wav'
        source.write_bytes(b'finished wav fixture')
        relative = 'dialogs_wt_tanks_2023/english_us/med/commander/dialog.wav'
        destination = self.engine / 'Assets' / relative
        plan = fmod.prepare_build(self.executable, self.project, 'Desktop', build_banks=fmod.LAND_BUILD_BANKS)
        mapping = fmod.inspect_product_assets(plan, products,
            [{'expected_path': str(source), 'asset_relative_path': relative}], land_audio_tables=True)
        self.assertTrue(mapping['can_synchronize'], mapping['message'])
        self.assertFalse(mapping['verified'])
        self.assertEqual([(w['relative_path'], w['missing_target'], w['reference_confirmed'])
                          for w in mapping['asset_warnings']], [(relative, True, False)])
        self.assertEqual(mapping['unmapped'], [])
        commands = []

        def start(argv, **_kwargs):
            self.assertEqual(destination.read_bytes(), source.read_bytes())
            bank = argv[argv.index('-banks') + 1]
            commands.append(bank)
            if bank == fmod.LAND_BUILD_BANKS[1]:
                return _Process(exit_code=4)
            self.output.mkdir(parents=True, exist_ok=True)
            for suffix in ('', '.assets'):
                (self.output / f'{bank}{suffix}.bank').write_bytes(b'bank fixture')
            return _Process()

        with patch.object(fmod.subprocess, 'Popen', side_effect=start):
            result = fmod.execute_synchronized_build(plan, mapping)
        self.assertEqual(commands, list(fmod.LAND_BUILD_BANKS))
        self.assertEqual(result['asset_sync']['updated'], [str(destination)])
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['outputs'], [])
        self.assertFalse((self.engine / 'Metadata' / 'AudioFile').exists())

    def test_metadata_changed_during_process_never_confirms_fresh_banks(self):
        plan = fmod.prepare_build(self.executable, self.project)
        bank = self.output / "Master.bank"

        def changed_during_build():
            self.output.mkdir(parents=True)
            bank.write_bytes(b"new nonempty bank fixture")
            self.workspace.write_text(self.workspace.read_text("utf8") + "\n<!-- another editor -->", encoding="utf8")

        with patch.object(fmod.subprocess, "Popen", side_effect=lambda *a, **k: _Process(changed_during_build)), \
                patch.object(fmod.time, "time_ns", return_value=time.time_ns() - 1_000_000_000):
            result = fmod.execute_build(plan)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("构建期间改变", result["message"])

    def test_project_association_cas_preserves_other_packaging_fields(self):
        project = self.root / "Vocalis project"
        project.mkdir()
        write_json(project / "project.json", {"schema_version": 1, "project_id": "fixture-project", "layout_version": 1})
        path = fmod.project_record(project, "packaging.json")
        write_json(path, {"schema_version": 1, "revision": 1, "unrelated": {"keep": True}})
        with self.assertRaises(fmod.FmodError):
            fmod.save_fmod_association(project, str(self.project), "Desktop", expected_revision=None)
        self.assertEqual(read_json(path)["revision"], 1)
        saved = fmod.save_fmod_association(project, str(self.project), "Desktop", expected_revision=1)
        self.assertEqual(saved["revision"], 2)
        self.assertEqual(read_json(path)["unrelated"], {"keep": True})
        with self.assertRaises(fmod.FmodError):
            fmod.save_fmod_association(project, "", expected_revision=1)

    def test_recognition_extension_is_optional_and_writes_no_fake_info(self):
        with self.assertRaises(RecognitionExtensionError):
            generate_recognition_info(project={}, artifacts=[], confirmed_metadata={})
        self.assertFalse((self.root / "info.json").exists())

    def _registered_product(self, *, target_bytes=b"current product"):
        product_root = self.root / "导出成品"
        source = product_root / "betty" / "accurate.wav"
        source.parent.mkdir(parents=True)
        source.write_bytes(b"current product")
        assets = self.engine / "Assets"
        target = assets / "betty" / "accurate.wav"
        target.parent.mkdir(parents=True)
        if target_bytes is not None:
            target.write_bytes(target_bytes)
        metadata = self.engine / "Metadata" / "AudioFile"
        metadata.mkdir()
        entry = metadata / "{10000000-0000-0000-0000-000000000001}.xml"
        entry.write_text('<objects serializationModel="Studio.02.02.00"><object class="AudioFile" id="one">'
            '<property name="assetPath"><value>betty/accurate.wav</value></property></object></objects>', encoding="utf8")
        info = fmod.inspect_fmod(self.executable, self.project)
        products = [{"expected_path": str(source)}]
        return info, product_root, products, source, target, entry

    def test_202_audiofile_registry_can_inherit_201_but_still_rejects_duplicate_targets(self):
        _, product_root, products, _, _, _ = self._registered_product()
        entries = self.engine / "Metadata" / "AudioFile"
        first = next(entries.glob("*.xml"))
        original = first.read_text("utf-8")
        first.write_text(original.replace("Studio.02.02.00", "Studio.02.01.00"), "utf-8")
        info = fmod.inspect_fmod(self.executable, self.project)
        self.assertTrue(fmod.inspect_product_assets(info, product_root, products)["can_synchronize"])
        for actual in ("Studio.01.10.00", "Studio.02.00.00"):
            older = original.replace("Studio.02.02.00", actual)
            stock = entries / "older-stock.xml"
            stock.write_text(older.replace("betty/accurate.wav", "other/unrelated.wav"), "utf-8")
            self.assertTrue(fmod.inspect_product_assets(info, product_root, products)["can_synchronize"])
            stock.write_text(older, "utf-8")
            self.assertFalse(fmod.inspect_product_assets(info, product_root, products)["can_synchronize"])
            stock.unlink()
        (entries / "same-registration.xml").write_text(original, "utf-8")
        self.assertFalse(fmod.inspect_product_assets(info, product_root, products)["can_synchronize"])
        (entries / "same-registration.xml").unlink()
        first.write_text(original.replace("Studio.02.02.00", "Studio.02.03.00"), "utf-8")
        self.assertFalse(fmod.inspect_product_assets(info, product_root, products)["can_synchronize"])

    def test_registry_root_marker_is_not_a_material_target(self):
        info, root, products, _, _, first = self._registered_product()
        marker = first.with_name("stock-root-marker.xml")
        marker.write_text(first.read_text("utf-8").replace("betty/accurate.wav", "."), "utf-8")
        self.assertTrue(fmod.inspect_product_assets(info, root, products)["can_synchronize"])
        for unsafe in (".", "../escape.wav"):
            requested = [dict(products[0], asset_relative_path=unsafe)]
            self.assertFalse(fmod.inspect_product_assets(info, root, requested)["can_synchronize"])
        marker.write_text(first.read_text("utf-8").replace("betty/accurate.wav", "../escape.wav"), "utf-8")
        self.assertFalse(fmod.inspect_product_assets(info, root, products)["can_synchronize"])

    def test_product_assets_require_unique_exact_metadata_and_matching_bytes(self):
        info, root, products, source, target, entry = self._registered_product()
        matched = fmod.inspect_product_assets(info, root, products)
        self.assertTrue(matched["verified"], matched["message"])
        self.assertEqual(matched["matched"], 1)
        # Cached identity-stable hashes avoid rereading the audio on refresh.
        original_open = Path.open

        def refuse_audio_read(path, *args, **kwargs):
            if path in (source, target) and (args[0] if args else kwargs.get("mode", "r")) == "rb":
                raise AssertionError("unexpected audio payload read")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", new=refuse_audio_read):
            repeated = fmod.inspect_product_assets(info, root, products)
        self.assertTrue(repeated["verified"])
        target.write_bytes(b"older version!!")
        mismatch = fmod.inspect_product_assets(info, root, products)
        self.assertFalse(mismatch["verified"])
        self.assertTrue(mismatch["can_synchronize"])
        self.assertEqual(len(mismatch["mismatches"]), 1)
        duplicate = entry.parent / "{10000000-0000-0000-0000-000000000002}.xml"
        duplicate.write_text(entry.read_text("utf8").replace('id="one"', 'id="two"'), encoding="utf8")
        ambiguous = fmod.inspect_product_assets(info, root, products)
        self.assertFalse(ambiguous["can_synchronize"])
        self.assertEqual(len(ambiguous["unmapped"]), 1)
        duplicate.unlink()
        entry.write_text(entry.read_text("utf8").replace("betty/accurate.wav", "elsewhere/accurate.wav"), encoding="utf8")
        misplaced = fmod.inspect_product_assets(info, root, products)
        self.assertFalse(misplaced["can_synchronize"])
        self.assertEqual(len(misplaced["unmapped"]), 1)  # Same basename is not a map.

    def test_explicit_asset_sync_retains_backup_and_refuses_stale_preview(self):
        info, root, products, source, target, entry = self._registered_product(target_bytes=b"old bytes")
        preview = fmod.inspect_product_assets(info, root, products)
        self.assertTrue(preview["can_synchronize"])
        untouched = target.parent / "unknown.wav"
        untouched.write_bytes(b"unrelated original")
        target.write_bytes(b"other editor changed")
        with self.assertRaises(fmod.FmodError):
            fmod.synchronize_product_assets(preview)
        self.assertEqual(target.read_bytes(), b"other editor changed")
        preview = fmod.inspect_product_assets(info, root, products)
        result = fmod.synchronize_product_assets(preview)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(Path(result["backups"][0]).read_bytes(), b"other editor changed")
        self.assertEqual(untouched.read_bytes(), b"unrelated original")
        self.assertTrue(result["plan"]["verified"])
        self.assertTrue(Path(result["manifest_path"]).is_file())

    def test_build_rejects_unverified_or_changed_registered_assets(self):
        info, root, products, source, target, entry = self._registered_product(target_bytes=b"not current")
        plan = fmod.prepare_build(self.executable, self.project)
        plan["product_assets"] = fmod.inspect_product_assets(info, root, products)
        with patch.object(fmod.subprocess, "Popen") as start:
            with self.assertRaises(fmod.FmodError):
                fmod.execute_build(plan)
            start.assert_not_called()
        target.write_bytes(source.read_bytes())
        plan["product_assets"] = fmod.inspect_product_assets(info, root, products)
        target.write_bytes(b"other content")
        with patch.object(fmod.subprocess, "Popen") as start:
            with self.assertRaises(fmod.FmodError):
                fmod.execute_build(plan)
            start.assert_not_called()
        target.write_bytes(source.read_bytes())
        plan["product_assets"] = fmod.inspect_product_assets(info, root, products)

        def changed_while_building():
            self.output.mkdir(parents=True)
            (self.output / "Master.bank").write_bytes(b"fresh bank fixture")
            target.write_bytes(b"changed during build")

        with patch.object(fmod.subprocess, "Popen", side_effect=lambda *a, **k: _Process(changed_while_building)), \
                patch.object(fmod.time, "time_ns", return_value=time.time_ns() - 1_000_000_000):
            result = fmod.execute_build(plan)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("素材在构建期间改变", result["message"])

    def test_partial_sync_failure_restores_prior_targets_and_retains_backups(self):
        info, root, products, source, target, entry = self._registered_product(target_bytes=b"first original")
        source2 = source.parent / "second.wav"
        source2.write_bytes(b"second current product")
        target2 = target.parent / "second.wav"
        target2.write_bytes(b"second original")
        entry2 = entry.parent / "{10000000-0000-0000-0000-000000000003}.xml"
        entry2.write_text(entry.read_text("utf8").replace("accurate.wav", "second.wav").replace('id="one"', 'id="three"'), encoding="utf8")
        products.append({"expected_path": str(source2)})
        preview = fmod.inspect_product_assets(info, root, products)
        original_replace = fmod.os.replace

        def fail_second_publish(incoming, destination):
            if Path(incoming).name.startswith(".vocalis-sync-") and Path(destination) == target2:
                raise OSError("injected publish failure")
            return original_replace(incoming, destination)

        with patch.object(fmod.os, "replace", side_effect=fail_second_publish):
            result = fmod.synchronize_product_assets(preview)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["rollback_complete"], result)
        self.assertEqual(target.read_bytes(), b"first original")
        self.assertEqual(target2.read_bytes(), b"second original")
        self.assertEqual(len(result["backups"]), 2)
        self.assertTrue(all(Path(path).is_file() for path in result["backups"]))

    def test_explicit_asset_mapping_fans_out_exact_targets_and_rejects_missing_external_roots(self):
        info, root, products, source, target, entry = self._registered_product(target_bytes=b"old bytes")
        products = [{"expected_path": str(source), "asset_relative_path": "vws/betty/accurate.wav"},
                    {"expected_path": str(source), "asset_relative_path": "vws/rita/accurate.wav"}]
        first = self.engine / "Assets/vws/betty/accurate.wav"
        second = self.engine / "Assets/vws/rita/accurate.wav"
        for path in (first, second):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"old bytes")
        entry.write_text(entry.read_text("utf8").replace("betty/accurate.wav", "vws/betty/accurate.wav"), encoding="utf8")
        entry2 = entry.parent / "second.xml"
        entry2.write_text(entry.read_text("utf8").replace("vws/betty/", "vws/rita/").replace('id="one"', 'id="two"'), encoding="utf8")
        mapped = fmod.inspect_product_assets(info, root, products)
        self.assertTrue(mapped["can_synchronize"], mapped)
        self.assertEqual(len(mapped["mappings"]), 2)
        self.assertEqual({r["source_relative_path"] for r in mapped["mappings"]}, {"betty/accurate.wav"})
        result = fmod.synchronize_product_assets(mapped)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(first.read_bytes(), source.read_bytes())
        self.assertEqual(second.read_bytes(), source.read_bytes())
        self.assertEqual(target.read_bytes(), b"old bytes")  # Same basename elsewhere is untouched.
        duplicate = fmod.inspect_product_assets(info, root, products + [products[0]])
        self.assertFalse(duplicate["can_synchronize"])
        second.unlink()
        self.assertFalse(fmod.inspect_product_assets(info, root, products)["can_synchronize"])
        external = dict(info, asset_mapping=dict(info["asset_mapping"], assets_root=str(self.root / "unrelated")))
        self.assertFalse(fmod.inspect_product_assets(external, root, products)["can_synchronize"])
        bad = [dict(products[0], asset_relative_path="../outside.wav")]
        self.assertFalse(fmod.inspect_product_assets(info, root, bad)["can_synchronize"])

    def test_silent_cli_can_be_cancelled_and_owned_process_is_reaped(self):
        plan = fmod.prepare_build(self.executable, self.project)
        cancelled, stopped = threading.Event(), threading.Event()
        class SilentProcess:
            pid = 45678
            exit_code = None
            def __init__(self):
                def silent_output():
                    stopped.wait(3)
                    return
                    yield ""  # generator blocks without emitting any line
                self.stdout = silent_output()
            def poll(self): return self.exit_code
            def terminate(self):
                self.exit_code = -15
                stopped.set()
            kill = terminate
            def wait(self, timeout=None):
                if not stopped.wait(timeout):
                    raise fmod.subprocess.TimeoutExpired("fixture", timeout)
                return self.exit_code
        process = SilentProcess()
        timer = threading.Timer(.05, cancelled.set)
        timer.start()
        started = time.monotonic()
        try:
            with patch.object(fmod.subprocess, "Popen", return_value=process):
                result = fmod.execute_build(plan, cancelled=cancelled.is_set)
        finally:
            cancelled.set()
            stopped.set()
            timer.join()
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["outputs"], [])
        self.assertTrue(stopped.is_set())
        self.job_factory.return_value.terminate.assert_called()
        self.job_factory.return_value.close.assert_called()
        # Even a native Job termination error cannot bypass the CLI handle's
        # terminate/wait cleanup or be reported as a clean cancellation.
        cancelled.clear()
        stopped.clear()
        process = SilentProcess()
        self.job_factory.return_value.terminate.side_effect = OSError("injected Job terminate failure")
        timer = threading.Timer(.05, cancelled.set)
        timer.start()
        try:
            with patch.object(fmod.subprocess, "Popen", return_value=process):
                with self.assertRaisesRegex(fmod.FmodError, "injected Job terminate failure"):
                    fmod.execute_build(plan, cancelled=cancelled.is_set)
        finally:
            cancelled.set()
            stopped.set()
            timer.join()
        self.assertIsNotNone(process.poll())
        self.job_factory.return_value.close.assert_called()

    def test_sync_failure_never_launches_build_and_shared_lease_is_not_reentrant(self):
        info, root, products, source, target, entry = self._registered_product(target_bytes=b"old bytes")
        mapping = fmod.inspect_product_assets(info, root, products)
        plan = fmod.prepare_build(self.executable, self.project)
        with patch.object(fmod, "_copy_asset", side_effect=OSError("injected copy failure")), \
                patch.object(fmod.subprocess, "Popen") as launch:
            result = fmod.execute_synchronized_build(plan, mapping)
        self.assertEqual(result["status"], "failed")
        launch.assert_not_called()
        self.assertEqual(target.read_bytes(), b"old bytes")
        with fmod._build_lease(self.project):
            with self.assertRaises(fmod.FmodError):
                fmod.execute_synchronized_build(plan, mapping)
        for failure, status in ((OSError("injected CLI start failure"), "failed"),
                (fmod.FmodError("injected Job cleanup failure"), "failed"),
                (InterruptedError("injected build cancellation"), "cancelled")):
            with self.subTest(failure=str(failure)):
                target.write_bytes(b"old bytes retained in backup")
                mapping = fmod.inspect_product_assets(info, root, products)
                plan["log_path"] = str(self.root / "build-failure.log")
                with patch.object(fmod, "execute_build", side_effect=failure):
                    result = fmod.execute_synchronized_build(plan, mapping)
                self.assertEqual(result["status"], status)
                self.assertEqual(result["outputs"], [])
                self.assertEqual(result["error"], str(failure))
                self.assertIn(str(failure), result["message"])
                self.assertEqual(result["log_path"], plan["log_path"])
                synced = result["asset_sync"]
                self.assertEqual(synced["status"], "succeeded")
                self.assertEqual(read_json(Path(synced["manifest_path"]))["status"], "completed")
                self.assertEqual(Path(synced["backups"][0]).read_bytes(), b"old bytes retained in backup")
                self.assertEqual(target.read_bytes(), source.read_bytes())
        plan.pop("log_path")
        mapping = fmod.inspect_product_assets(info, root, products)
        def built():
            self.output.mkdir(parents=True, exist_ok=True)
            (self.output / "Master.bank").write_bytes(b"new fixture bank after exact sync")
        with patch.object(fmod.subprocess, "Popen", side_effect=lambda *a, **kw: _Process(built)):
            result = fmod.execute_synchronized_build(plan, mapping)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["asset_sync"]["status"], "succeeded")
        self.assertEqual(target.read_bytes(), source.read_bytes())
if __name__ == "__main__":
    unittest.main()
