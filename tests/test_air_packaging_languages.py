"""Use real projects, language templates and distinct PCM files, without running FMOD."""
import struct
import tempfile
import threading
import unittest
import wave
from pathlib import Path

from voicepack_backend import air_distribution, packaging_jobs
from voicepack_backend.air_voicepack import ensure_air_language
from voicepack_backend.export_settings import ExportSettingsStore, export_directory
from voicepack_backend.project_paths import read_project_descriptor
from voicepack_backend.project_store import ProjectDraft, ProjectStore


def create_language_fixture(parent):
    project = ProjectStore(parent / 'recent.json').create_project(
        ProjectDraft(category='air', name='air', parent_dir=parent, language='jp', speakers=['fixture']),
        storage_profile=None)
    config = read_project_descriptor(project)
    settings, _ = ExportSettingsStore(project).load()
    for index, language in enumerate(('zh', 'jp', 'en'), 1):
        store = ensure_air_language(project, language, expected_project_id=config['project_id'])
        partition = store['languages'][language]
        directory = export_directory(project, config, settings, language=language, air=True)
        directory.mkdir(parents=True, exist_ok=True)
        for number, key in enumerate(partition['order']):
            filename = partition['items'][key]['filename']
            sample = 1000 * index + number
            with wave.open(str(directory / filename), 'wb') as wav:
                wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
                wav.writeframes(struct.pack('<hh', sample, -sample) * 32)
    return project


class AirPackagingLanguageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='air65-')
        self.addCleanup(tmp.cleanup)
        self.project = create_language_fixture(Path(tmp.name))
        self.config = read_project_descriptor(self.project)
        self.settings, _ = ExportSettingsStore(self.project).load()
        self.cancel = threading.Event()

    def args(self, language):
        return dict(project_path=str(self.project), language=language, config=dict(self.config, language=language))

    def job(self, operation, args):
        return packaging_jobs.run_packaging_job(operation, args, self.cancel, lambda _: None)

    def test_three_previews_publish_matching_bytes_and_reuse_matching_build_plan(self):
        previews = {}
        for language in ('zh', 'jp', 'en'):
            args = self.args(language)
            with self.subTest(language=language):
                preview = self.job('preview_air_distribution', args)
                self.assertEqual(preview['counts'], {'ready': 65, 'missing': 0, 'invalid': 0})
                self.assertEqual({t['name']: t['expected'] for t in preview['targets']},
                                 {'betty': 62, 'rita': 59, 'xiao906': 43})
                source = export_directory(self.project, self.config, self.settings, language=language, air=True)
                self.assertEqual(Path(preview['source_root']), source)
                self.assertEqual({Path(row['path']).parent for row in preview['items']}, {source})
                self.assertTrue(preview['ok'])
                publication = air_distribution.distribute_air_exports(
                    self.project, language=language, expected_input_signature=preview['input_signature'],
                    preview=preview, allow_external=True, directory_authority=True)
                self.assertEqual(publication['status'], 'completed')
                for target in preview['targets']:
                    folder = source.parent / target['name']
                    self.assertEqual(len(list(folder.glob('*.wav'))), target['expected'])
                    for row in preview['sets'][target['name']]:
                        self.assertEqual((folder / row['filename']).read_bytes(),
                                         (source / row['source_filename']).read_bytes())
                audit = self.job('check_products', args)
                self.assertTrue(audit['alignment_ok'], audit['issues'][:2])
                current = self.job('preview_air_distribution', args)
                self.assertTrue(current['already_satisfied'])
                reused = packaging_jobs._distribution_for_fmod(
                    dict(args, distribution_preview=current), self.cancel, audit['_context']['config']['language'])
                self.assertTrue(reused is current, f"{language} did not reuse its confirmed plan")
                products = packaging_jobs._asset_products(self.project, audit)[1]
                self.assertEqual({p['expected_path'] for p in products},
                                 {str(source.parent / t['name'] / row['filename']) for t in current['targets']
                                  for row in current['sets'][t['name']]})
                previews[language] = current
        self.assertEqual(set(previews), {'zh', 'jp', 'en'})
        jp, en = previews['jp'], previews['en']
        self.assertNotEqual(jp['input_signature'], en['input_signature'])
        with self.assertRaises(air_distribution.AirDistributionError):
            air_distribution.distribute_air_exports(self.project, language='en', preview=jp,
                expected_input_signature=jp['input_signature'], allow_external=True, directory_authority=True)
        new_plan = packaging_jobs._distribution_for_fmod(dict(self.args('en'), distribution_preview=jp), self.cancel, 'en')
        self.assertEqual(new_plan['input_signature'], en['input_signature'])
        self.assertEqual(new_plan['language'], 'en')

    def test_misplaced_japanese_file_cannot_be_replaced_by_another_language(self):
        source = export_directory(self.project, self.config, self.settings, language='jp', air=True)
        wav = source / 'vws_ahead.wav'
        elsewhere = source / 'wrong'
        elsewhere.mkdir()
        wav.replace(elsewhere / wav.name)
        args = self.args('jp')
        audit = self.job('check_products', args)
        self.assertFalse(audit['alignment_ok'])
        self.assertEqual(audit['ready'], 64)
        self.assertTrue(any(row['status'] == 'misplaced' and row['current_path'] == str(elsewhere / wav.name)
                            for row in audit['issues']))
        preview = self.job('preview_air_distribution', args)
        self.assertFalse(preview['ok'])
        self.assertEqual([(row['filename'], row['code']) for row in preview['issues']],
                         [('vws_ahead.wav', 'missing_product')])
        self.assertEqual(self.job('preview_air_distribution', self.args('en'))['counts']['ready'], 65)
