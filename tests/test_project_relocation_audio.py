"""Real file copies and FFmpeg fixture validation; no GSV and no new sound DSP."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.test_audio_export_processing import wav_fixture
from voicepack_backend.storage import write_json, read_json, file_hash
from voicepack_backend.audio_preparation import prepare_audio_items
from voicepack_backend.audio_tracks import get_track, commit_track_edit, validate_track_record
from voicepack_backend.audio_processing import DEFAULT_PROCESSING
from voicepack_backend.project_migration import build_migration_plan, stage_verified_copy, prepare_staged_descriptor
from voicepack_backend.project_paths import trial_read_scope, project_record
from voicepack_backend.project_access import migration_barrier, ProjectBusyError
from voicepack_backend.project_relocation import resolve_project_path
from voicepack_backend.tool_paths import get_tool_paths


class RelocatedAudioTests(unittest.TestCase):
    def test_verified_copy_reads_locked_base_clip_and_history_without_dsp(self):
        with tempfile.TemporaryDirectory(prefix='迁移 音轨 ') as temporary:
            root=Path(temporary)/'原项目'
            root.mkdir()
            for role in ('dataset','models'): (root/'speakers/s1'/role).mkdir(parents=True)
            write_json(root/'project.json',{'schema_version':1,'name':'测试','category':'air','language':'en',
                'project_id':'p1','speakers':[{'id':'s1','name':'甲','dataset_path':'speakers/s1/dataset','models_path':'speakers/s1/models'}],
                'lyrics':{'status':'builtin_pending'}})
            source=wav_fixture(root/'speakers/s1/audio/generated/t1/i.wav',rate=32000)
            item={'item_id':'i','speaker_id':'s1','task_id':'t1','language':'en','audio_path':str(source),
                  'sha256':file_hash(source),'status':'succeeded','text':'fixture','filename':'i.wav'}
            state=root/'speakers/s1/tasks/t1/state.json'
            write_json(state,{'task_id':'t1','status':'succeeded','request':{'project_id':'p1','project_path':str(root),
                'speaker_id':'s1','parameters':{'text_lang':'en'}},'result_data':{'items':[item]}})
            ffmpeg=get_tool_paths().export_ffmpeg
            if not ffmpeg.is_file(): self.skipTest('已有 FFmpeg 不可用')
            ready=prepare_audio_items([item],project_path=root,project_id='p1',speaker_id='s1',task_id='t1',
                settings=dict(DEFAULT_PROCESSING,loudness_enabled=False),ffmpeg_path=ffmpeg)
            self.assertEqual(ready['stats']['ready'],1,ready)
            original=get_track(root,item,verify_file=True)
            clip=commit_track_edit(root,item,original,'keep',(100,2100))
            old_index=(root/'audio_tracks.json').read_bytes()
            old_state=state.read_bytes()
            plan=build_migration_plan(root,Path(temporary)/'新位置')
            self.assertFalse([d for d in plan['diagnostics'] if d['blocking']],plan['diagnostics'])
            with migration_barrier(root,plan['migration_id']):
                copied=stage_verified_copy(plan)
                prepared=prepare_staged_descriptor(plan,copied)
            staged=Path(prepared['project_root'])
            with trial_read_scope(staged), patch('voicepack_backend.audio_processing.process_audio',side_effect=AssertionError('DSP')), patch('voicepack_backend.manual_audio_processing.process_manual_audio',side_effect=AssertionError('manual DSP')):
                restored=get_track(staged,item,verify_file=True)
                self.assertIsNotNone(restored)
                validate_track_record(staged,restored,item)
                self.assertEqual(restored['base_id'],original['base_id'])
                self.assertEqual(restored['preparation_id'],original['preparation_id'])
                self.assertEqual(restored.get('manual_confirmation'),original.get('manual_confirmation'))
                self.assertEqual(file_hash(restored['audio_path']),clip['export_sha256'])
                self.assertIn('剪辑结果',restored['audio_path'])
                self.assertEqual(project_record(staged,'audio_tracks.json').read_bytes(),old_index)
                self.assertEqual(resolve_project_path(staged,state).read_bytes(),old_state)
                with self.assertRaises(ProjectBusyError):
                    commit_track_edit(staged,item,restored,'restore')
            self.assertEqual((root/'audio_tracks.json').read_bytes(),old_index)
            self.assertEqual(state.read_bytes(),old_state)
            self.assertFalse(Path(plan['destination']).exists())


if __name__=='__main__': unittest.main()
