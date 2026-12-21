"""Default-project persistence and path snapshots, with no real FMOD access."""
import copy
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from voicepack_backend.app_settings import AppSettingsStore, AppSettingsError
from voicepack_backend.application_paths import ApplicationPaths
from voicepack_backend import fmod
from voicepack_ui.packaging_jobs import run_packaging_job


class FmodDefaultProjectTests(unittest.TestCase):
    def test_shared_json_roundtrip_preserves_other_settings_and_lost_file_is_readable(self):
        with tempfile.TemporaryDirectory(prefix='FMOD default 中文 ') as directory:
            root = Path(directory)
            with patch('voicepack_backend.app_settings.get_app_paths', return_value=ApplicationPaths(root / 'app')):
                store = AppSettingsStore(root / 'user_data')
                before = store.load()
                default = root / 'offline 工程' / 'default.fspro'  # No actual FMOD file needed to read settings.
                saved = store.save_general({'fmod_project': str(default)}, expected_revision=before['revision'])
                self.assertEqual(saved['general']['fmod_project'], str(default))
                self.assertEqual(AppSettingsStore(store.directory).load(), saved)
                for key in ('profile', 'training_presets', 'ui_language'):
                    self.assertEqual(saved[key], before[key])
                self.assertEqual(saved['general']['project_parent'], before['general']['project_parent'])
                raw = store.path.read_bytes()
                with self.assertRaises(AppSettingsError):
                    store.save_general({'fmod_project': 'relative.fspro'}, expected_revision=saved['revision'])
                self.assertEqual(store.path.read_bytes(), raw)

    def test_one_resolution_keeps_project_priority_and_freezes_default_without_project_writes(self):
        raw = {'project_path': '', 'platform': 'old unused', 'revision': 5}
        general = {'fmod_project': 'D:/isolated/default A.fspro'}
        original = copy.deepcopy(raw)
        selection = fmod.resolve_fmod_selection(raw, general)
        self.assertEqual((selection['source'], selection['project_path'], selection['platform']),
                         ('global', general['fmod_project'], ''))
        changed = {'fmod_project': 'D:/isolated/default B.fspro'}
        self.assertEqual(fmod.resolve_fmod_selection(raw, changed, frozen=selection), selection)
        self.assertEqual(fmod.resolve_fmod_selection(raw, changed)['project_path'], changed['fmod_project'])
        explicit = dict(raw, project_path='D:/isolated/project choice.fspro', platform='Desktop')
        owned = fmod.resolve_fmod_selection(explicit, general)
        self.assertEqual(fmod.resolve_fmod_selection(explicit, changed), owned)
        self.assertEqual(owned['source'], 'project')
        with self.assertRaisesRegex(fmod.FmodError, '已改变'):
            fmod.resolve_fmod_selection(dict(raw, revision=6), changed, frozen=selection)
        self.assertEqual(raw, original)

    def test_auto_executable_used_and_manual_setting_overrides_automatic_snapshot(self):
        raw = {"project_path": "D:/isolated/selected.fspro", "platform": "Desktop", "revision": 3}
        auto = "C:/Program Files/FM​​OD Studio/FMOD Studio.exe".replace("\u200b", "")
        manual = "D:/tools/Selected/FM​​OD Studio.exe".replace("\u200b", "")
        args = {"project_path": "isolated"}
        settings = {}
        def inspect(exe, _project, _platform):
            return {"executable": exe, "project_error": "", "message": "detail",
                    "can_build": False, "version": "2.02.22"}
        with patch.object(fmod, "load_fmod_association", return_value=raw), \
                patch("voicepack_ui.packaging_jobs._settings", return_value=settings), \
                patch.object(fmod, "discover_fmod_executable", return_value=auto) as detect, \
                patch.object(fmod, "inspect_fmod", side_effect=inspect), \
                patch.object(fmod, "open_debug", return_value={"status": "opened"}) as debug:
            checked = run_packaging_job("inspect_fmod", args, threading.Event(), lambda _: None)
            self.assertEqual(checked["executable"], auto)
            self.assertEqual(checked["executable_source"], "automatic")
            self.assertIn("自动", checked["message"])
            detect.assert_called_once_with(raw["project_path"])
            frozen = dict(args, fmod_selection=checked["selection"], fmod_executable=auto,
                          fmod_executable_source="automatic")
            run_packaging_job("open_fmod_debug", frozen, threading.Event(), lambda _: None)
            debug.assert_called_with(auto, raw["project_path"])
            settings["fmod_executable"] = manual
            run_packaging_job("open_fmod_debug", frozen, threading.Event(), lambda _: None)
            debug.assert_called_with(manual, raw["project_path"])
            checked = run_packaging_job("inspect_fmod", args, threading.Event(), lambda _: None)
            self.assertEqual(checked["executable"], manual)
            self.assertEqual(checked["executable_source"], "manual")
            self.assertEqual(detect.call_count, 1)

    def test_inspection_debug_and_queued_build_use_the_same_frozen_path(self):
        raw = {'project_path': '', 'platform': '', 'revision': 0}
        old = {'fmod_executable': 'D:/isolated/old/FMOD Studio.exe', 'fmod_project': 'D:/isolated/old.fspro'}
        changed = {'fmod_executable': 'D:/isolated/new/FMOD Studio.exe', 'fmod_project': 'D:/isolated/new.fspro'}
        args = {'project_path': 'isolated project', 'config': {'category': 'land'}}
        with patch('voicepack_backend.fmod.load_fmod_association', return_value=raw), \
                patch('voicepack_ui.packaging_jobs._settings', return_value=old), \
                patch('voicepack_backend.fmod_asset_index.ensure_asset_index'), \
                patch('voicepack_backend.export_settings.ExportSettingsStore.load', return_value=({}, '')), \
                patch('voicepack_backend.export_settings.resolve_export_root', return_value=Path('isolated')), \
                patch('voicepack_backend.fmod.inspect_fmod', return_value={'can_build': True, 'project_error': ''}) as inspect:
            info = run_packaging_job('inspect_fmod', args, threading.Event(), lambda *_: None)
        inspect.assert_called_once_with(old['fmod_executable'], old['fmod_project'], '',
                                        build_banks=fmod.LAND_BUILD_BANKS)
        self.assertEqual(info['selection']['source'], 'global')
        frozen = dict(args, fmod_selection=info['selection'], fmod_executable=old['fmod_executable'])
        with patch('voicepack_backend.fmod.load_fmod_association', return_value=raw), \
                patch('voicepack_ui.packaging_jobs._settings', return_value=changed), \
                patch('voicepack_backend.fmod.open_debug', return_value={'status': 'opened'}) as debug, \
                patch('voicepack_backend.export_settings.ExportSettingsStore.load', return_value=({}, '')), \
                patch('voicepack_ui.packaging_jobs._build_land', return_value={'status': 'succeeded'}) as build:
            run_packaging_job('open_fmod_debug', frozen, threading.Event(), lambda *_: None)
            debug.assert_called_once_with(old['fmod_executable'], old['fmod_project'])
            result = run_packaging_job('fmod_build', frozen, threading.Event(), lambda *_: None)
            build.assert_called_once()
            selection, executable = build.call_args.args[2:4]
            self.assertEqual((executable, selection['project_path'], selection['platform']),
                             (old['fmod_executable'], old['fmod_project'], ''))
            self.assertEqual(selection, info['selection'])
            self.assertEqual(result['status'], 'succeeded')


if __name__ == '__main__':
    unittest.main()
