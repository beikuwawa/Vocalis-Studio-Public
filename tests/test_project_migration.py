import copy
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.project_migration import (build_migration_plan, stage_verified_copy,
    MigrationError, MigrationCancelled, MARKER)
from voicepack_backend.project_paths import ProjectPaths, ProjectPathError
from voicepack_backend.storage import file_hash, write_json
from voicepack_ui.project_store import ProjectStore, ProjectDraft


class MigrationInventoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root/'recent.json')
        self.project = self.store.create_project(ProjectDraft(category='air', name='原项目 中文',
            parent_dir=self.root, language='zh', speakers=['甲']), layout_version=1)
        self.destination = self.root/'规范化 空格'

    def test_containment_conflict_and_source_unchanged(self):
        source = {p.relative_to(self.project).as_posix():file_hash(p) for p in self.project.rglob('*') if p.is_file()}
        for target in (self.project, self.project/'child', self.root):
            with self.assertRaises(MigrationError):
                build_migration_plan(self.project, target)
        plan = build_migration_plan(self.project, self.destination)
        self.assertEqual(source, {p.relative_to(self.project).as_posix():file_hash(p) for p in self.project.rglob('*') if p.is_file()})
        self.assertFalse(self.destination.exists())
        self.assertTrue(plan['activation_supported'])

    def test_staging_independent_hash_and_unopenable(self):
        plan = build_migration_plan(self.project, self.destination)
        result = stage_verified_copy(plan)
        stage = Path(result['stage_path'])
        self.assertEqual(result['status'], 'copied_requires_relocation_validation')
        self.assertFalse(self.destination.exists())
        for relative, record in result['verified'].items():
            self.assertEqual(file_hash(self.project/relative), record['sha256'])
            self.assertEqual(file_hash(stage/'files'/record['destination']), record['sha256'])
        with self.assertRaisesRegex(ProjectPathError,'暂存'):
            ProjectPaths(stage/'files')

    def test_cancel_resume_and_corrupt_target_recopy(self):
        (self.project/'用户笔记.txt').write_text('保留',encoding='utf8')
        plan = build_migration_plan(self.project,self.destination)
        stopped = []
        with self.assertRaises(MigrationCancelled):
            stage_verified_copy(plan,cancelled=lambda:bool(stopped),progress=lambda event:stopped.append(event))
        stage = self.destination.parent/('.vocalis-migrating-'+plan['migration_id'])
        journal= json.loads((stage/MARKER).read_text(encoding='utf8'))
        self.assertEqual(journal['status'],'cancelled')
        first = next(iter(journal['verified'].values()))
        (stage/'files'/first['destination']).write_bytes(b'broken copy')
        result=stage_verified_copy(plan)
        self.assertEqual(len(result['verified']),len(plan['files']))
        self.assertEqual((self.project/'用户笔记.txt').read_text(encoding='utf8'),'保留')

    def test_source_change_and_plan_tamper(self):
        plan=build_migration_plan(self.project,self.destination)
        modified=copy.deepcopy(plan);modified['destination']=str(self.root/'other')
        with self.assertRaisesRegex(MigrationError,'清单已改变'):
            stage_verified_copy(modified)
        (self.project/'new.wav').write_bytes(b'new concurrent file')
        with self.assertRaisesRegex(MigrationError,'文件集合已改变'):
            stage_verified_copy(plan)
        self.assertFalse(self.destination.exists())

    def test_external_paths_not_copied_and_text_not_scanned(self):
        outside=self.root/'外部模型.pth';outside.write_bytes(b'not a model; reference fixture')
        write_json(self.project/'training_workspace.json',{'project_id':self.store.load_project(self.project)['project_id'],
            'speakers':{},'model_path':str(outside),'text':str(outside)})
        plan=build_migration_plan(self.project,self.destination)
        refs=[r for r in plan['references'] if r['value']==str(outside)]
        self.assertEqual(len(refs),1);self.assertEqual(refs[0]['kind'],'external')
        self.assertFalse(any('外部模型' in f['source'] for f in plan['files']))

    def test_low_space_fault_injection(self):
        with patch('voicepack_backend.project_migration.shutil.disk_usage',return_value=shutil._ntuple_diskusage(100,100,0)):
            plan=build_migration_plan(self.project,self.destination)
        self.assertTrue(any(d['blocking'] and '空间不足' in d['reason'] for d in plan['diagnostics']))
        with self.assertRaisesRegex(MigrationError,'空间不足'):
            stage_verified_copy(plan)

    def test_cancelled_descriptor_never_published(self):
        plan=build_migration_plan(self.project,self.destination)
        with self.assertRaises(MigrationCancelled):
            stage_verified_copy(plan,cancelled=lambda:True)
        self.assertTrue((self.project/'project.json').exists())
        self.assertFalse(self.destination.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows sharing violation check')
    def test_real_windows_exclusive_file_handle_rejects_copy(self):
        import ctypes
        from ctypes import wintypes
        item = self.project/'被占用的原音频.bin'
        item.write_bytes(b'fixture')
        plan = build_migration_plan(self.project,self.destination)
        kernel = ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.CreateFileW.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,
            wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
        kernel.CreateFileW.restype=wintypes.HANDLE
        kernel.CloseHandle.argtypes=[wintypes.HANDLE]
        handle=kernel.CreateFileW(str(item),0x80000000,0,None,3,0x80,None)
        self.assertNotEqual(handle,wintypes.HANDLE(-1).value)
        try:
            with self.assertRaises(OSError):
                stage_verified_copy(plan)
        finally:
            kernel.CloseHandle(handle)
        self.assertEqual(item.read_bytes(),b'fixture')
        self.assertFalse(self.destination.exists())
