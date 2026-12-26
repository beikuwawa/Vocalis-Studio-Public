"""Real WAV fixtures through product headers, directory acceptance and update staging."""
import struct
import tempfile
import unittest
from pathlib import Path

from voicepack_backend import air_distribution, patch_publish, product_context
from voicepack_backend.export_settings import export_defaults
from voicepack_backend.storage import write_json


def _chunk(name, payload):
    return name + struct.pack('<I', len(payload)) + payload + bytes(len(payload) % 2)


def _bwf(width, *, tag=1):
    # One nonzero low bit in a stereo stream. No WAV reader from the application
    # is used to construct these fixtures or their expected delivery sizes.
    fmt = struct.pack('<HHIIHHHHII', 0xfffe, 2, 48000, 96000 * width, 2 * width,
                      width * 8, 22, width * 8, 3, tag)
    fmt += bytes.fromhex('00001000800000aa00389b71')
    payload = b'\x01' + bytes(12 * width - 1)
    chunks = (_chunk(b'fmt ', fmt) + _chunk(b'bext', bytes(602))
              + _chunk(b'JUNK', bytes(66001)) + _chunk(b'data', payload))
    return b'RIFF' + struct.pack('<I', 4 + len(chunks)) + b'WAVE' + chunks


class ProductPcmTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.path = self.project / 'test.wav'

    def test_bwf_exact_width_in_distribution_and_unchanged_update_copy(self):
        for width in (2, 3, 4):
            with self.subTest(width=width):
                self.path.write_bytes(_bwf(width))
                product_context.land_export_header(self.path)
                _, spec, _ = air_distribution._directory_product(self.path, {})
                self.assertEqual(spec, air_distribution._audio_info(self.path))
                self.assertEqual(spec, dict(format='wav', encoding=f'pcm_s{8*width}le',
                                            sample_width=width, channels=2, sample_rate=48000,
                                            frames=6, duration=6/48000))
                target = self.project / f'out-{width}.wav'
                converted = patch_publish._copy_audio(self.path, target, export_defaults(), None, self.project)
                self.assertFalse(converted)
                self.assertEqual(self.path.read_bytes(), target.read_bytes())

    def test_float_is_readable_but_not_integer_and_corruption_is_distinct(self):
        self.path.write_bytes(_bwf(4, tag=3))
        header = product_context.wav_header(self.path, details=True)
        self.assertEqual((header['codec'], header['bits']), (3, 32))
        self.assertFalse(product_context.supports_finished_pcm(header))
        with self.assertRaisesRegex(air_distribution.AirDistributionError, 'PCM32'):
            air_distribution._audio_info(self.path)
        self.path.write_bytes(_bwf(3)[:-1])
        with self.assertRaisesRegex(ValueError, '截断'):
            product_context.wav_header(self.path)

    def test_silence_only_accepted_in_authorized_directory_and_cache_respects_width(self):
        write_json(self.project / 'project.json', {'layout_version': 1, 'project_id': 'pcm-fixture'})
        paths = []
        for width in (2, 3, 4, 2):
            settings = dict(export_defaults(), encoding=f'pcm_s{8*width}le', channels=2)
            path = Path(patch_publish._placeholder(self.project, settings))
            paths.append(path)
            _, spec, _ = air_distribution._directory_product(path, {})
            self.assertEqual((spec['sample_width'], spec['frames'], spec['channels']), (width, 4800, 2))
            with self.assertRaisesRegex(air_distribution.AirDistributionError, '全静音'):
                air_distribution._audio_info(path)
        self.assertEqual(len(set(paths)), 3)
        self.assertEqual(paths[0], paths[-1])

