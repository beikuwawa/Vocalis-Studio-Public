"""Isolated filesystem migration, publication and recovery; no GPU tasks."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_ui.project_store import ProjectStore, ProjectDraft
from voicepack_backend.storage import read_json, write_json, file_hash
from voicepack_backend.project_migration import (build_migration_plan, execute_migration,
    recover_published_migration, mark_migration_indexed, rollback_difference, restore_original,
    MigrationCancelled, MigrationError, MARKER)
from voicepack_backend.project_access import assert_project_writable, ProjectBusyError
from voicepack_backend.project_paths import project_record, speaker_path
from voicepack_backend.project_relocation import resolve_project_path


class MigrationExecutionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='迁移 验收 ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root/'recent.json')
        self.source = self.store.create_project(ProjectDraft(category='air',name='原项目',
            parent_dir=self.root,language='en',speakers=['甲']),layout_version=1)
        self.config = self.store.load_project(self.source)
        self.target = self.root/'新项目 中文 空格'

    def test_publish_preserves_source_and_recovers_index_then_rename(self):
        from voicepack_backend.air_voicepack import ensure_air_language, update_air_text, load_air_store
        ensure_air_language(self.source,'en',expected_project_id=self.config['project_id'])
        update_air_text(self.source,'vws_low','saved user edit','en')
        before={p.relative_to(self.source):file_hash(p) for p in self.source.rglob('*') if p.is_file() and not p.name.startswith('.vocalis-')}
        plan=build_migration_plan(self.source,self.target)
        with (patch('voicepack_backend.audio_processing.process_audio',side_effect=AssertionError('DSP')),
              patch('voicepack_backend.manual_audio_processing.process_manual_audio',side_effect=AssertionError('gain'))):
            result=execute_migration(plan)
        self.assertEqual(result['status'],'published_index_pending')
        self.assertEqual(self.store.load_project(self.target)['project_id'],self.config['project_id'])
        self.assertEqual(before,{p: file_hash(self.source/p) for p in before})
        with self.assertRaises(ProjectBusyError): assert_project_writable(self.source)
        self.assertEqual(load_air_store(self.target)['languages']['en']['items']['vws_low']['text'],'saved user edit')
        self.assertEqual(recover_published_migration(result['journal'])['destination'],str(self.target))
        mark_migration_indexed(result)
        self.assertEqual(read_json(result['journal'])['status'],'completed')
        for language in ('zh','jp','en'):
            for group in ('all','betty','rita','xiao906'):
                self.assertTrue((self.target/'导出成品'/language/group).is_dir())
        renamed=self.root/'再次改名'
        self.target.rename(renamed)
        self.assertEqual(self.store.relocated(self.target,renamed,self.config['project_id'])['project_id'],self.config['project_id'])
        self.assertEqual(resolve_project_path(renamed,self.source/'air_voicepack.json'),project_record(renamed,'air_voicepack.json'))

    def test_cancel_resume_preserves_plan_and_new_data_blocks_unconfirmed_rollback(self):
        plan=build_migration_plan(self.source,self.target)
        stop=[]
        with self.assertRaises(MigrationCancelled):
            execute_migration(plan,cancelled=lambda:bool(stop),progress=lambda value:stop.append(value))
        assert_project_writable(self.source)
        stage=self.root/('.vocalis-migrating-'+plan['migration_id'])
        self.assertEqual(read_json(stage/'plan.json')['plan_sha256'],plan['plan_sha256'])
        result=execute_migration(plan,resume=True)
        (self.target/'新增成果.txt').write_text('不能丢失',encoding='utf-8')
        self.assertIn('新增成果.txt',rollback_difference(result['journal'])['added'])
        with self.assertRaisesRegex(MigrationError,'已有变化'):
            restore_original(result['journal'])
        restore_original(result['journal'],acknowledged_new_data=True)
        assert_project_writable(self.source)
        self.assertEqual((self.target/'新增成果.txt').read_text(encoding='utf-8'),'不能丢失')

    def test_domain_failure_never_publishes_or_changes_source(self):
        plan=build_migration_plan(self.source,self.target)
        with patch('voicepack_backend.project_migration_validation.validate_project_resources',return_value={
            'ok':False,'checks':[],'errors':[{'error':'模拟关联损坏'}]}):
            with self.assertRaisesRegex(MigrationError,'试开失败'): execute_migration(plan)
        self.assertFalse(self.target.exists())
        assert_project_writable(self.source)
        result=execute_migration(plan,resume=True)
        self.assertTrue(Path(result['destination']).is_dir())

    def test_new_modern_air_land_read_only_open_and_no_default_land_lyrics(self):
        for category in ('air','land'):
            root=self.store.create_project(ProjectDraft(category=category,name=category,
                parent_dir=self.root,language='jp',speakers=['甲'],lyrics_mode='later'))
            before={p.relative_to(root):file_hash(p) for p in root.rglob('*') if p.is_file()}
            config=self.store.load_project(root)
            self.assertEqual(config['layout_version'],2)
            self.assertFalse((root/'speakers').exists())
            self.assertIn('模型',str(speaker_path(root,config['speakers'][0]['id'],'dataset')))
            self.assertEqual(before,{p: file_hash(root/p) for p in before})
            if category=='land':
                self.assertFalse(project_record(root,'air_voicepack.json').exists())
                self.assertFalse(any((root/'台词'/code).exists() for code in ('zh','jp','en')))

    def test_normalized_active_task_blocks_and_second_migration_keeps_origin(self):
        result=execute_migration(build_migration_plan(self.source,self.target))
        config=self.store.load_project(self.target)
        sid=config['speakers'][0]['id']
        state=speaker_path(self.target,sid,'tasks')/'active/state.json'
        write_json(state,{'status':'running','task_dir':str(state.parent),
            'request':{'project_id':config['project_id'],'project_path':str(self.target),'speaker_id':sid}})
        next_target=self.root/'第二次规范迁移'
        plan=build_migration_plan(self.target,next_target)
        self.assertTrue(any('仍在活动' in row['reason'] for row in plan['diagnostics']))
        data=read_json(state);data['status']='cancelled';write_json(state,data)
        execute_migration(build_migration_plan(self.target,next_target))
        self.assertEqual(resolve_project_path(next_target,self.source/'project.json'),next_target/'project.json')
        self.assertEqual(resolve_project_path(next_target,self.target/state.relative_to(self.target)),
                         next_target/state.relative_to(self.target))

    def test_recover_power_loss_after_rename_restores_source_protection(self):
        from voicepack_backend.storage import _write_json_unlocked
        from voicepack_backend.project_access import STATE_NAME,access_state
        result=execute_migration(build_migration_plan(self.source,self.target))
        _write_json_unlocked(self.source/STATE_NAME,{'state':'migrating','migration_id':result['migration_id']})
        journal=read_json(result['journal']);journal['status']='publishing'
        _write_json_unlocked(result['journal'],journal)
        recover_published_migration(result['journal'])
        self.assertEqual(access_state(self.source)['state'],'relocated')

    def test_model_address_view_requires_original_hash_and_preserves_history(self):
        from voicepack_backend.project_relocation import model_identity_view,ProjectRelocationError
        model=self.source/'speakers'/self.config['speakers'][0]['id']/'models'/'external-test-model.pth'
        model.write_bytes(b'not-a-real-model: path-and-hash-fixture')
        stat=model.stat()
        identity={'pretrained_g':[{'path':str(model),'size':stat.st_size,'mtime_ns':stat.st_mtime_ns}]}
        hashes={'pretrained_g':[dict(identity['pretrained_g'][0],sha256=file_hash(model))]}
        execute_migration(build_migration_plan(self.source,self.target))
        with self.assertRaisesRegex(ProjectRelocationError,'缺少 SHA'):
            model_identity_view(self.target,identity)
        view=model_identity_view(self.target,identity,hashes)
        self.assertEqual(view['pretrained_g'][0]['path'],str(resolve_project_path(self.target,model)))
        self.assertEqual(identity['pretrained_g'][0]['path'],str(model))
        Path(view['pretrained_g'][0]['path']).write_bytes(b'altered')
        with self.assertRaises(ProjectRelocationError): model_identity_view(self.target,identity,hashes)

    def test_legacy_rename_uses_owned_request_evidence_without_writing_descriptor(self):
        old_config=read_json(self.source/'project.json')
        old_config.pop('recorded_root',None)
        old_config.pop('recorded_roots',None)
        write_json(self.source/'project.json',old_config)
        sid=self.config['speakers'][0]['id']
        request=speaker_path(self.source,sid,'tasks')/'owned/request.json'
        write_json(request,{'project_id':self.config['project_id'],'project_path':str(self.source),
            'speaker_id':sid,'task_id':'owned'})
        sample=speaker_path(self.source,sid,'dataset')/'素材.wav'
        sample.write_bytes(b'path-only fixture')
        descriptor=(self.source/'project.json').read_bytes()
        self.source.rename(self.target)
        self.assertEqual(self.store.relocated(self.source,self.target,self.config['project_id'])['project_id'],self.config['project_id'])
        self.assertEqual(resolve_project_path(self.target,sample),self.target/sample.relative_to(self.source))
        self.assertEqual((self.target/'project.json').read_bytes(),descriptor)
        changed=read_json(self.target/request.relative_to(self.source));changed['project_id']='someone_else'
        write_json(self.target/request.relative_to(self.source),changed)
        with self.assertRaisesRegex(ValueError,'身份不一致'):
            resolve_project_path(self.target,sample)

    def test_missing_archived_reference_remains_missing_in_new_location(self):
        sid=self.config['speakers'][0]['id']
        task=speaker_path(self.source,sid,'tasks')/'archived'
        missing=task/'reference.wav'
        write_json(task/'state.json',{'task_id':'archived','task_dir':str(task),'status':'succeeded',
            'request':{'task_id':'archived','project_id':self.config['project_id'],
                'project_path':str(self.source),'speaker_id':sid,'inputs':{'ref_audio_path':str(missing)}}})
        plan=build_migration_plan(self.source,self.target)
        self.assertFalse(any(row['blocking'] for row in plan['diagnostics']))
        self.assertTrue(any('原本缺失' in row['reason'] for row in plan['diagnostics']))
        result=execute_migration(plan)
        resolved=resolve_project_path(self.target,missing)
        self.assertEqual(resolved,speaker_path(self.target,sid,'tasks')/'archived/reference.wav')
        self.assertFalse(resolved.exists())
        self.assertTrue(result['trial']['warnings'])


if __name__=='__main__': unittest.main()
