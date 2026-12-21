"""Isolated layout-2 consumers. No production admission gate is disabled."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.project_paths import (RECORDS, audio_path, speaker_path,
    processing_path, project_record, trained_export_directory, owned_generated_path)
from voicepack_backend.storage import write_json, file_hash
from voicepack_backend.audio_preparation import prepare_audio_items
from voicepack_backend.audio_tracks import get_track, commit_track_edit, publish_track_items
from voicepack_backend.audio_processing import DEFAULT_PROCESSING
from voicepack_backend.export_settings import ExportSettingsStore, export_directory
from voicepack_backend.tool_paths import get_tool_paths
from tests.test_audio_export_processing import wav_fixture


def normalized_fixture(root, category='air'):
    config = {'schema_version': 2, 'layout_version': 2, 'project_id': 'p1',
        'name': '隔离 规范布局', 'category': category, 'language':'zh',
        'speakers':[{'id':'s1','name':'说话人'}], 'lyrics':{'status':'builtin_pending'},
        'resources': {name:'项目内部/%s/%s' % (part,name) for name,part in RECORDS.items()}}
    root.mkdir(parents=True, exist_ok=True)
    write_json(root/'project.json', config)
    for speaker in config['speakers']:
        for role,field in [('dataset','dataset_path'),('models','models_path')]:
            path = speaker_path(root,speaker['id'],role)
            path.mkdir(parents=True)
            speaker[field] = path.relative_to(root).as_posix()
    write_json(root/'project.json', config)
    return config


class NormalizedResourceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='规范 中文 ')
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'项目'
        self.config=normalized_fixture(self.root)

    def test_reference_drafts_and_three_language_lyrics(self):
        from voicepack_backend.reference_cards import ReferenceCardStore
        from voicepack_ui.device_preferences import DevicePreferencesStore
        from voicepack_ui.audio_workspace import AudioDraftStore
        from voicepack_backend.air_voicepack import ensure_air_language, update_air_text, write_air_lyrics, read_air_mapping
        self.assertIn('参考音频',str(ReferenceCardStore(self.root,'p1','s1').root))
        self.assertIn('项目状态与映射',str(AudioDraftStore(self.root,'p1','s1').path))
        self.assertIn('项目状态与映射',str(DevicePreferencesStore(self.root,'p1','s1').path))
        for code in ('jp','en'):
            ensure_air_language(self.root,code,expected_project_id='p1')
            update_air_text(self.root,'vws_low',code+' 保存文本',code)
            result=write_air_lyrics(self.root,code,project_name='隔离')
            self.assertIn('台词',str(result))
        self.assertFalse((self.root/'speakers').exists())
        self.assertFalse((self.root/'air_voicepack.json').exists())

    def test_normalized_tracks_clip_export_zero_dsp_after_seal(self):
        ffmpeg=get_tool_paths().export_ffmpeg
        if not ffmpeg.is_file(): self.skipTest('已部署 FFmpeg 不可用')
        source=wav_fixture(audio_path(self.root,'s1','en','generated')/'task1/item1.wav',rate=32000)
        item={'item_id':'item1','speaker_id':'s1','task_id':'task1','language':'en','text':'test',
              'filename':'vws_low.wav','audio_path':str(source),'sha256':file_hash(source),'status':'succeeded'}
        write_json(speaker_path(self.root,'s1','tasks')/'task1/state.json', {'task_id':'task1','status':'succeeded',
            'request':{'project_id':'p1','project_path':str(self.root),'speaker_id':'s1'},'result_data':{'items':[item]}})
        settings=dict(DEFAULT_PROCESSING,loudness_enabled=False)
        result=prepare_audio_items([item],project_path=self.root,project_id='p1',speaker_id='s1',task_id='task1',settings=settings,ffmpeg_path=ffmpeg)
        self.assertEqual(result['stats']['ready'],1,result)
        track=get_track(self.root,item,verify_file=True)
        self.assertIsNotNone(track)
        self.assertIn('语音/en/s1/处理后音频',Path(track['base_audio_path']).as_posix())
        old=file_hash(track['base_audio_path'])
        with patch('voicepack_backend.audio_processing.process_audio',side_effect=AssertionError('DSP')), patch('voicepack_backend.manual_audio_processing.process_manual_audio',side_effect=AssertionError('manual DSP')):
            cropped=commit_track_edit(self.root,item,track,'keep',(100,2100))
            self.assertIn('语音/en/s1/剪辑结果',Path(cropped['audio_path']).as_posix())
            destination=self.root/'导出成品/en/all'
            published=publish_track_items([item],destination,project_path=self.root,project_id='p1',speaker_id='s1',task_id='task1',settings=settings,ffmpeg_path=ffmpeg,track_records=[cropped])
            self.assertEqual(published['stats']['exported'],1,published)
            self.assertEqual(file_hash(destination/'vws_low.wav'),cropped['export_sha256'])
            restored=commit_track_edit(self.root,item,cropped,'restore')
            self.assertEqual(file_hash(restored['audio_path']),old)
        self.assertFalse((self.root/'speakers').exists())
        self.assertFalse((self.root/'audio_processing').exists())

    def test_air_exports_all_only_and_land_no_language_lyrics(self):
        settings,_=ExportSettingsStore(self.root).ensure()
        self.assertEqual(settings['export_root'],'导出成品')
        for code in ('zh','jp','en'):
            route=export_directory(self.root,self.config,settings,language=code,air=True)
            self.assertEqual(route,self.root/'导出成品'/code/'all')
            for name in ('all','betty','rita','xiao906'):
                self.assertEqual(list((route.parent/name).iterdir()),[])
        land=self.root.parent/'陆战'
        config=normalized_fixture(land,'land')
        settings,_=ExportSettingsStore(land).ensure()
        route=export_directory(land,config,settings,language='jp',task_id='t1')
        self.assertEqual(route,land/'导出成品/自由合成/t1')
        self.assertFalse((land/'台词/jp').exists())
        self.assertEqual(audio_path(land,'s1','jp','generated'),audio_path(land,'s1','en','generated'))

    def test_training_roles_and_cross_speaker_rejection(self):
        request={'project_path':str(self.root),'speaker_id':'s1','task_id':'t1','gsv_version':'v5turbo','kind':'gpt_train'}
        from voicepack_backend.storage import model_root,dataset_root
        self.assertIn('训练产物',str(model_root(request)))
        self.assertIn('训练数据集',str(dataset_root(request,'d1')))
        self.assertEqual(trained_export_directory(request),self.root/'模型/s1/项目模型/GPT/v5turbo/t1')
        with self.assertRaises(ValueError):
            owned_generated_path(self.root,'s1',audio_path(self.root,'s2','en','generated')/'t1/a.wav')


if __name__=='__main__': unittest.main()
