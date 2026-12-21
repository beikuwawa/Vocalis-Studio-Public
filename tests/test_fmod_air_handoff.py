"""Small real-file Chinese-air handoff; FMOD process launch is substituted."""
import copy
from contextlib import nullcontext
import shutil
import threading
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from tests import test_packaging_distribution as products_fixture
from tests import test_packaging_fmod as fmod_fixture
from tests.test_service_packaging_restore import RecordingCoordinator
from voicepack_backend import air_distribution, fmod, fmod_air_copy, packaging_jobs, rwr_eagle
from voicepack_backend.air_voicepack import save_air_store
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_service.pack_ops import PackOps
from voicepack_service.project_ops import ProjectOps, ProjectOpsError


class FmodAirHandoffTests(unittest.TestCase):
    def setUp(self):
        self.products = products_fixture.PackagingDistributionTests()
        self.products.setUp()
        self.addCleanup(self.products.doCleanups)
        save_air_store(self.products.project, self.products.air)
        self.engine = fmod_fixture.PackagingFmodTests()
        self.engine.setUp()
        self.addCleanup(self.engine.doCleanups)
        self.settings = AppSettingsStore(self.products.root / 'settings')
        self.settings.save_general({'fmod_executable': str(self.engine.executable)},
            expected_revision=self.settings.load()['revision'])
        projects = ProjectOps()
        projects.opened = {'path': self.products.project, 'config': self.products.config}
        self.queue = RecordingCoordinator()
        self.ops = PackOps(projects, coordinator=self.queue, settings_directory=self.settings.directory)
        self.ops.open_session(str(self.products.project))
        self.events = []
        self.ops.bind_events(lambda op, value: self.events.append((op, copy.deepcopy(value))))
        self.consumed = 0

    def drain(self):
        while self.consumed < len(self.queue.requests):
            index = self.consumed
            self.consumed += 1
            request = copy.deepcopy(self.queue.requests[index])
            operation = request.pop('operation')
            job_id = 'pack_fixture_%s' % (index + 1)
            result = packaging_jobs.run_packaging_job(operation, request, threading.Event(), lambda *_: None,
                settings_directory=self.settings.directory, stage=lambda phase: self.ops._on_stage(job_id, phase))
            self.ops._on_finished(job_id, result, '')

    def prepare_roles(self):
        preview = air_distribution.preview_air_distribution(self.products.project, allow_external=True)
        air_distribution.distribute_air_exports(self.products.project, allow_external=True,
            expected_input_signature=preview['input_signature'])
        self.ops.audit()
        self.drain()
        self.assertTrue(self.ops.snapshot()['audit']['alignment_ok'])
        self.assertTrue(self.ops.snapshot()['distribution']['already_satisfied'])
        _, rows = packaging_jobs._asset_products(self.products.project, self.ops._audit_raw)
        metadata = self.engine.engine / 'Metadata' / 'AudioFile'
        metadata.mkdir()
        self.targets = []
        for index, row in enumerate(rows):
            relative = row['asset_relative_path']
            target = self.engine.engine / 'Assets' / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'old isolated mapped asset')
            (metadata / ('%s.xml' % index)).write_text(
                '<objects serializationModel="Studio.02.02.00"><object class="AudioFile" id="%s">'
                '<property name="assetPath"><value>%s</value></property></object></objects>'
                % (index, relative), encoding='utf8')
            self.targets.append((target, Path(row['expected_path'])))
        self.unrelated = self.engine.engine / 'Assets' / 'user asset.wav'
        self.unrelated.write_bytes(b'unrelated user bytes')
        self.ops.save_association(str(self.engine.project), 'Desktop', 0)
        self.drain()

    def test_real_packops_worker_confirm_publishes_all_roles_without_fmod_association(self):
        import threading
        from voicepack_backend.audio_processing_coordinator import _ExportWorker, _ExportSignals
        # Use the real worker for PackOps transport, without timing-sensitive
        # global QThreadPool scheduling or any FMOD executable/association.
        projects = ProjectOps()
        projects.opened = {"path": self.products.project, "config": self.products.config}
        queue = RecordingCoordinator()
        settings = self.products.root / "unconfigured-app"
        ops = PackOps(projects, coordinator=queue, settings_directory=settings)
        events = []
        ops.bind_events(lambda op, value: events.append((op, copy.deepcopy(value))))
        ops.open_session(str(self.products.project))
        signals = _ExportSignals()
        signals.finished.connect(ops._on_finished)
        cursor = 0
        def drain():
            nonlocal cursor
            while cursor < len(queue.requests):
                args = queue.requests[cursor]
                cursor += 1
                worker = _ExportWorker("pack_fixture_%s" % cursor, args, signals, threading.Event(), settings)
                worker.run()
            self.assertFalse(ops._jobs, events[-5:])
        ops.audit()
        drain()
        self.assertTrue(ops.distribution["ok"])
        self.assertFalse(ops.distribution["already_satisfied"])
        signature = ops._distribution_signature
        self.assertTrue(signature)
        ops.distribution_apply(signature)
        self.assertIn("config", queue.requests[-1])
        drain()
        completed = [value for event, value in events if event == "pack.job"
                     and value.get("operation") == "distribute_air_exports"
                     and value.get("status") in ("failed", "succeeded")]
        self.assertEqual([row["status"] for row in completed], ["succeeded"], completed)
        self.assertEqual([len(list((self.products.output / role).glob("*.wav")))
                          for role in ("betty", "rita", "xiao906")], [62, 59, 43])
        self.assertTrue(ops.distribution["already_satisfied"])
        self.assertFalse(ops.snapshot()["can_build"])

    def use_copy_fixture(self):
        # This tiny handoff fixture only supplies Workspace, Platform and VWS. Substitute
        # the separate event adapter but keep actual copy, mapping, leasing and VWS I/O.
        self.staged = []

        def stage(source, folder, cancelled, output):
            self.assertEqual(source, self.engine.project)
            shutil.copytree(source.parent, folder, dirs_exist_ok=True)
            if output:
                path = folder / 'Metadata/Workspace.xml'
                doc = ET.parse(path)
                prop = ET.SubElement(doc.find('object'), 'property', name='builtBanksOutputDirectory')
                ET.SubElement(prop, 'value').text = str(output)
                doc.write(path, encoding='utf-8')
            self.staged.append((folder / source.name, output))
            return folder / source.name

        self.enterContext(patch.object(rwr_eagle, 'preflight', return_value={}))
        self.enterContext(patch.object(rwr_eagle, 'build_overlay', return_value=nullcontext({})))
        self.enterContext(patch.object(fmod_air_copy, '_stage', side_effect=stage))

    def test_no_aircraft_gui_does_not_allow_direct_overwrite(self):
        self.prepare_roles()
        self.assertIn('aircraft_gui', self.ops.snapshot()['fmod']['build_error'])
        with self.assertRaises(ProjectOpsError):
            self.ops.sync_preview()
        with self.assertRaises(ProjectOpsError):
            self.ops.build()
        self.assertTrue(all(target.read_bytes() == b'old isolated mapped asset' for target, _ in self.targets))

    def test_three_roles_sync_copy_and_correct_all_handoff(self):
        self.use_copy_fixture()
        self.prepare_roles()
        self.assertEqual(len(self.targets), 164)
        self.assertEqual(self.ops.snapshot()['all_output_path'], str(self.products.all_root))
        self.ops.sync_preview()
        self.drain()
        self.ops.sync_apply(self.ops._mapping_signature)
        self.drain()
        self.assertEqual(len(self.staged), 1)
        synced = self.staged[0][0].parent
        self.assertNotEqual(synced, self.engine.engine)
        for target, source in self.targets:
            self.assertEqual(target.read_bytes(), b'old isolated mapped asset')
            self.assertEqual((synced / target.relative_to(self.engine.engine)).read_bytes(), source.read_bytes())
            self.assertIn(target.parent.name, ('betty', 'rita', 'xiao906'))
        self.assertEqual(self.unrelated.read_bytes(), b'unrelated user bytes')
        self.assertEqual(self.products._tree(self.products.all_root), self.products.source_hashes)
        self.assertFalse((self.engine.engine / '.vocalis-asset-backups').exists())
        opened = [value['open_all_path'] for op, value in self.events if value.get('open_all_path')]
        self.assertEqual(opened, [str(self.products.all_root)])
        self.assertFalse((self.engine.engine / 'Assets' / 'all').exists())
        with patch.object(fmod.subprocess, 'Popen', return_value=fmod_fixture._Process()) as launch:
            self.ops.debug_open()
            self.drain()
        self.assertEqual(launch.call_args.args[0], [str(self.engine.executable), str(self.engine.project)])

        def create_bank(*args, **kwargs):
            staged_path, output_root = self.staged[-1]
            self.assertNotEqual(staged_path.parent, synced)
            for target, source in self.targets:
                self.assertEqual((staged_path.parent / target.relative_to(self.engine.engine)).read_bytes(),
                                 source.read_bytes())
            output = output_root / self.engine.output.name
            output.mkdir(parents=True, exist_ok=True)
            for name in ('Master.bank', 'aircraft_gui.bank', 'aircraft_gui.assets.bank'):
                (output / name).write_bytes(b'new isolated bank fixture')
            return fmod_fixture._Process()

        with patch.object(fmod.subprocess, 'Popen', side_effect=create_bank) as build:
            self.ops.build()
            self.drain()
        self.assertEqual(build.call_args.args[0], [str(self.engine.install / 'fmodstudio.exe'),
            '-build', '-banks', 'aircraft_gui', '-platforms', 'Desktop', str(self.staged[-1][0])])
        self.assertFalse(self.engine.output.exists())
        self.assertFalse(self.staged[-1][0].exists())
        self.assertTrue(all(target.read_bytes() == b'old isolated mapped asset' for target, _ in self.targets))
        phases = [event for kind, event in self.events
                  if kind == 'pack.job' and event['operation'] == 'fmod_build' and event.get('stage')]
        self.assertEqual([event['stage'] for event in phases], ['audit', 'sync', 'rwr', 'compile', 'verify'])
        self.assertTrue(all(event['progress_total'] == 0 for event in phases))
        self.assertEqual(len({event['job_id'] for event in phases}), 1)
        before = len(self.events)
        self.ops._on_stage(phases[-1]['job_id'], 'compile')
        self.assertEqual(len(self.events), before)


    def test_unverified_build_returns_truthful_terminal_event(self):
        self.ops._jobs['scope-result'] = {'operation': 'fmod_build', 'progress_done': 0,
                                          'progress_total': 0, 'stage': 'verify'}
        self.ops._on_finished('scope-result', {'status': 'unverified',
                             'message': 'pair not confirmed'}, '')
        event = next(value for kind, value in self.events
                     if kind == 'pack.job' and value['job_id'] == 'scope-result')
        self.assertEqual(event['status'], 'failed')
        self.assertEqual(event['detail'], 'pair not confirmed')
        self.assertEqual(self.ops.snapshot()['last_build']['status'], 'unverified')

    def test_unready_association_stays_saved_and_missing_project_has_no_fallback(self):
        self.ops.save_association(str(self.engine.project), 'Desktop', 0)
        self.drain()
        self.assertEqual(fmod.load_fmod_association(self.products.project)['project_path'], str(self.engine.project))
        self.assertIn('audit_missing', self.ops.snapshot()['blockers'])
        with self.assertRaises(ProjectOpsError):
            self.ops.sync_preview()
        self.assertFalse((self.engine.engine / '.vocalis-asset-backups').exists())
        missing = self.engine.engine / 'missing.fspro'
        self.settings.save_general({'fmod_executable': str(self.engine.executable),
            'fmod_project': str(self.engine.project)}, expected_revision=self.settings.load()['revision'])
        self.ops.save_association(str(missing), '', 1)
        self.drain()
        result = self.ops.snapshot()['fmod']
        self.assertEqual(result['project_path'], str(missing))
        self.assertTrue(result['project_error'])
        self.assertFalse(result['can_debug'])

    def test_sync_failure_emits_reason_without_opening_all_or_chaining_build(self):
        self.use_copy_fixture()
        self.prepare_roles()
        self.ops.sync_preview()
        self.drain()
        self.ops.sync_apply(self.ops._mapping_signature)
        with patch.object(fmod, '_synchronize_existing_vws', return_value={
                'status': 'failed', 'message': 'isolated write failure'}):
            self.drain()
        event = [value for op, value in self.events if op == 'pack.job'][-1]
        self.assertEqual(event['status'], 'failed')
        self.assertIn('isolated write failure', event['detail'])
        self.assertNotIn('open_all_path', event)
        self.assertTrue(all(target.read_bytes() == b'old isolated mapped asset' for target, _ in self.targets))
        self.assertFalse(any(row['operation'] == 'fmod_build' for row in self.queue.requests))


if __name__ == '__main__':
    unittest.main()
