"""Real local PCM delivery and FFmpeg processing at all supported bit depths."""
from array import array
import hashlib
import json
import math
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave

from voicepack_backend.audio_export import AudioExportCancelled
from voicepack_backend.audio_processing import pcm_info, process_audio, processing_settings, source_info
from voicepack_backend.export_settings import ExportSettingsStore, export_defaults, validate_export_settings
from voicepack_backend.manual_audio_processing import process_manual_audio
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_backend.track_delivery_pcm import pcm_paths, prepare_pcm


def fixture(file, width, *, rate=48000, channels=1, frames=24001, amplitude=.21):
    full = (1 << (width * 8 - 1)) - 1
    # Odd counts, negative samples and varying low bits catch wrong packing and f32 loss.
    raw = b"".join((round(amplitude * full * math.sin(2 * math.pi * 331 * i / rate)) + i % 7)
                   .to_bytes(width, "little", signed=True) for i in range(frames * channels))
    with wave.open(str(file), "wb") as output:
        output.setparams((channels, width, rate, 0, "NONE", ""))
        output.writeframes(raw)
    return raw


class ProcessDepthTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="db-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        tools = get_tool_paths()
        self.ffmpeg, self.ffprobe = tools.export_ffmpeg, tools.export_ffprobe

    def require_tools(self):
        if not self.ffmpeg.is_file() or not self.ffprobe.is_file():
            self.skipTest("缺少隔离音频处理 FFmpeg 或 FFprobe")

    def run_tool(self, *args):
        return subprocess.check_output(args, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def verify(self, path, width, rate, channels, frames):
        data = self.run_tool(self.ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries",
                             "stream=codec_name,sample_rate,channels,bits_per_sample,duration_ts", "-of", "json", path)
        info = json.loads(data)["streams"][0]
        self.assertEqual((info["codec_name"], info["bits_per_sample"], int(info["sample_rate"]),
                          info["channels"], info["duration_ts"]),
                         (f"pcm_s{8*width}le", 8*width, rate, channels, frames))
        return self.run_tool(self.ffmpeg, "-v", "error", "-i", path, "-f", f"s{8*width}le", "pipe:1")

    def track(self, width=4):
        path = self.root / f"{width}.wav"
        raw = fixture(path, width, channels=2)
        native = pcm_info(path)
        return raw, dict(audio_path=str(path), base_audio_path=str(path), clip_specification=native,
                         export_sha256=hashlib.sha256(path.read_bytes()).hexdigest())

    def test_project_settings_and_explicit_width(self):
        store = ExportSettingsStore(self.root)
        settings, rev = store.ensure()
        self.assertEqual(settings, export_defaults())
        for width in (3, 4, 2):
            settings.update(encoding=f"pcm_s{width*8}le")
            store.save(dict(settings, sample_width=width), rev)
            saved, rev = ExportSettingsStore(self.root).load()
            self.assertEqual(saved, settings)
            for validate in (validate_export_settings, processing_settings):
                for bad in (dict(settings, sample_width=width + 1), dict(settings, encoding="pcm_f32le")):
                    with self.assertRaises(ValueError):
                        validate(bad)

    def test_cache_and_single_quantization(self):
        raw, track = self.track()
        stamps = {}
        for width in (2, 3, 4, 2):
            spec = dict(encoding=f"pcm_s{8*width}le", sample_width=width, sample_rate=48000, channels=2)
            path = Path(prepare_pcm(self.root, track, spec)["delivery_path"])
            with wave.open(str(path), "rb") as reader:
                self.assertEqual((reader.getsampwidth(), reader.getnframes(), reader.getnchannels()), (width, 24001, 2))
                actual = reader.readframes(reader.getnframes())
            expected = b"".join(round(value / 2**(8*(4-width))).to_bytes(width, "little", signed=True)
                                for value in array("i", raw))
            self.assertEqual(actual, expected)
            if width in stamps:
                self.assertEqual(stamps[width], (path, path.stat().st_mtime_ns))
            stamps[width] = (path, path.stat().st_mtime_ns)
        self.assertEqual(len({p for p, _ in stamps.values()}), 3)
        for gain in (-4.2, 3.3):
            for width in (2, 3, 4):
                spec.update(encoding=f"pcm_s{8*width}le", sample_width=width, gain_db=gain)
                delivery = prepare_pcm(self.root, track, spec)
                with wave.open(delivery["delivery_path"], "rb") as reader:
                    output = reader.readframes(reader.getnframes())
                factor = 10**(gain / 20) / 2**(8*(4-width))
                self.assertEqual(output, b"".join(round(v * factor).to_bytes(width, "little", signed=True)
                                                  for v in array("i", raw)))
        self.assertEqual(hashlib.sha256(Path(track["audio_path"]).read_bytes()).hexdigest(), track["export_sha256"])

    def test_wrong_depth_cache_never_replaces_current_clip(self):
        _, track = self.track()
        spec = dict(encoding="pcm_s24le", sample_width=3, sample_rate=48000, channels=2)
        path = Path(prepare_pcm(self.root, track, spec)["delivery_path"])
        self.assertEqual(prepare_pcm(self.root, track, spec)["delivery_frames"], 24001)
        fixture(path, 2, channels=2)
        with self.assertRaisesRegex(ValueError, "规格转换"):
            prepare_pcm(self.root, track, spec)
        self.assertEqual(hashlib.sha256(Path(track["audio_path"]).read_bytes()).hexdigest(),
                         track["export_sha256"])

    def test_desk_does_not_adopt_partial_frames_from_truncated_pcm(self):
        from voicepack_backend.audio_desk import probe
        self.require_tools()
        for width in (2, 3, 4):
            with self.subTest(width=width):
                wav = self.root / "clip.wav"
                fixture(wav, width)
                self.assertEqual(probe(wav), (48000, 1, 24001, f"pcm_s{width * 8}le"))
                wav.write_bytes(wav.read_bytes()[:884])
                with self.assertRaisesRegex(ValueError, "截断"):
                    probe(wav)

    def test_riff_truncated_between_stat_and_chunk_read(self):
        from io import BytesIO
        from voicepack_backend.pcm_wav import wav_stream_structure
        _, track = self.track(width=3)
        data = Path(track["audio_path"]).read_bytes()
        for end in (16, 30, 39):
            with self.subTest(end=end), self.assertRaisesRegex(ValueError, "截断"):
                wav_stream_structure(BytesIO(data[:end]), len(data))

    def test_cancelled_gain_and_bad_wav_do_not_publish(self):
        _, track = self.track(width=3)
        spec = dict(encoding="pcm_s24le", sample_width=3, sample_rate=48000, channels=2, gain_db=-1.5)
        source, target = pcm_paths(self.root, track, spec)
        with self.assertRaises(AudioExportCancelled):
            prepare_pcm(self.root, track, spec, cancelled=lambda: True)
        self.assertFalse(target.exists())
        source.write_bytes(source.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            source_info(source)
        with self.assertRaises(ValueError):
            prepare_pcm(self.root, track, spec)
        self.assertFalse(target.exists())

    def test_resampling_and_channel_delivery(self):
        self.require_tools()
        _, track = self.track()
        for rate in (16000, 22050, 32000, 44100, 48000):
            for width in (2, 3, 4):
                spec = dict(encoding=f"pcm_s{width*8}le", sample_width=width, sample_rate=rate, channels=1)
                output = prepare_pcm(self.root, track, spec, self.ffmpeg)
                frames = output["delivery_frames"]
                self.assertLessEqual(abs(frames - round(24001 * rate / 48000)), 1)
                self.assertEqual(len(self.verify(output["delivery_path"], width, rate, 1, frames)), frames * width)

    def test_automatic_manual_and_disabled_preserve_depth(self):
        self.require_tools()
        for width in (2, 3, 4):
            path = self.root / f"orig-{width}.wav"
            raw = fixture(path, width)
            settings = dict(export_defaults(), encoding=f"pcm_s{width*8}le")
            for kind in ("disabled", "prepare", "manual", "legacy"):
                with self.subTest(width=width, kind=kind):
                    work = self.root / f"{kind}-{width}"
                    if kind == "manual":
                        item = process_manual_audio(path, work, settings, self.ffmpeg,
                            manual_parameters={"gain_db": 0., "limiter_enabled": False})
                    else:
                        item = process_audio(path, work, dict(settings, loudness_enabled=kind == "prepare"),
                                             self.ffmpeg, automatic_prepare=kind != "legacy")
                    self.assertEqual(item["encoding"], settings["encoding"])
                    self.assertEqual(item["measurement"]["specification"], pcm_info(item["path"]))
                    encoded = self.verify(item["path"], width, 48000, 1, 24001)
                    if kind != "prepare":
                        self.assertEqual(encoded, raw)
                    self.assertTrue(math.isfinite(item["measurement"]["integrated_lufs"]))

    def test_float_and_compressed_sources_are_not_integer_outputs(self):
        self.require_tools()
        source = self.root / "in.wav"
        fixture(source, 4)
        for ext, codec in (("wav", "pcm_f32le"), ("flac", "flac"), ("mp3", "libmp3lame")):
            with self.subTest(ext=ext):
                compressed = self.root / f"source.{ext}"
                self.run_tool(self.ffmpeg, "-v", "error", "-i", source, "-c:a", codec, compressed)
                frozen = self.root / ("frozen-" + ext + ".tmp")
                compressed.rename(frozen)
                spec = source_info(frozen)
                self.assertEqual(spec["sample_rate"], 48000)
                with self.assertRaises(ValueError):
                    pcm_info(frozen)
                result = process_audio(frozen, self.root/ext, {"encoding": "pcm_s24le", "loudness_enabled": False},
                                       self.ffmpeg, automatic_prepare=True)
                self.assertEqual(result["measurement"]["source_specification"], spec)
                self.verify(result["path"], 3, 48000, 1, result["frames"])


    def test_resampler_keeps_pcm32_low_bits_in_mono_and_rate_changes(self):
        self.require_tools()
        starts = []
        for delta in (0, 5):
            source = self.root / f"low-{delta}.wav"
            with wave.open(str(source), "wb") as out:
                out.setparams((2, 4, 48000, 0, "NONE", ""))
                out.writeframes(array("i", [2**29 + delta] * 48000).tobytes())
            track = dict(audio_path=str(source), base_audio_path=str(source), clip_specification=pcm_info(source),
                         export_sha256=hashlib.sha256(source.read_bytes()).hexdigest())
            spec = dict(channels=1, sample_rate=44100, encoding="pcm_s32le", sample_width=4, loudness_enabled=False)
            delivered = prepare_pcm(self.root, track, spec, self.ffmpeg)
            result = process_audio(source, self.root / f"prepared-{delta}", spec, self.ffmpeg, automatic_prepare=True)
            raw = self.verify(result["path"], 4, 44100, 1, 22050)
            self.assertEqual(raw, self.verify(delivered["delivery_path"], 4, 44100, 1, 22050))
            starts.append(int.from_bytes(raw[:4], "little", signed=True))
        self.assertEqual(starts[1] - starts[0], 7)  # Mono downmix multiplies by sqrt(2).

    def test_short_and_high_crest_inputs_are_measured_at_target_depth(self):
        self.require_tools()
        for width in (2, 3, 4):
            settings = dict(export_defaults(), encoding=f"pcm_s{width*8}le")
            for frames in (4800, 48000):
                with self.subTest(width=width, frames=frames):
                    path = self.root / f"source-{frames}-{width}.wav"
                    with wave.open(str(path), "wb") as out:
                        out.setparams((1, width, 48000, 0, "NONE", ""))
                        out.writeframes(b"".join(
                            ((27000 if i % 12000 == 100 else round(26*math.sin(2*math.pi*770*i/48000)))
                             << (8*(width-2))).to_bytes(width, "little", signed=True) for i in range(frames)))
                    output = process_audio(path, self.root / f"crest-{width}-{frames}", settings, self.ffmpeg,
                                           automatic_prepare=True)
                    self.verify(output["path"], width, 48000, 1, frames)
                    self.assertEqual(output["measurement"]["specification"], pcm_info(output["path"]))
                    self.assertEqual(output["measurement"]["processing_mode"], "crest_control_limiter")
                    self.assertLessEqual(output["measurement"]["true_peak_dbtp"], settings["max_true_peak_dbtp"])


    def test_external_registered_media_are_probed_once_and_sealed_as_integer_tracks(self):
        from unittest.mock import patch
        from voicepack_backend import audio_processing, audio_tracks, land_voicepack, air_voicepack
        from voicepack_backend.audio_preparation import prepare_audio_items
        from voicepack_backend.storage import write_json
        from tests.test_project_layout_resources import normalized_fixture

        self.require_tools()
        source = self.root / "original.wav"
        fixture(source, 4)
        for category, ext, codec, width in (("land", "flac", "flac", 3), ("air", "mp3", "libmp3lame", 4)):
            with self.subTest(category=category):
                project = self.root / category
                descriptor = normalized_fixture(project)
                descriptor.update(category=category, workflow="tools", lyrics={"status": "tool_slots"})
                write_json(project / "project.json", descriptor)
                incoming = self.root / f"original.{ext}"
                self.run_tool(self.ffmpeg, "-v", "error", "-i", source, "-c:a", codec, incoming)
                original = incoming.read_bytes()
                settings = dict(export_defaults(), encoding=f"pcm_s{8*width}le", loudness_enabled=False)
                store = ExportSettingsStore(project)
                store.save(settings, 0)
                with patch.object(audio_processing, "_probe_stream", wraps=audio_processing._probe_stream) as probe:
                    if category == "air":
                        air_voicepack.ensure_air_language(project, "zh", expected_project_id="p1")
                        state = air_voicepack.update_air_text(project, "vws_ahead", "测试", "zh")
                        row = state["languages"]["zh"]["items"]["vws_ahead"]
                        registered = air_voicepack.register_air_external_source(
                            project, "vws_ahead", incoming, "s1", language="zh",
                            expected_text_revision=row["text_revision"], expected_audio_id="")
                        item = registered["external_summary"]["item"]
                    else:
                        state = land_voicepack.ensure_land_store(project, "p1")
                        key = state["order"][0]
                        registered = land_voicepack.register_land_source(
                            project, key, incoming, "external", "s1", state["revision"])
                        item = land_voicepack.land_audio_item(registered["items"][key])
                    prepared = prepare_audio_items([item], project_path=project, project_id="p1", speaker_id="s1",
                        task_id=item["task_id"], settings=settings, ffmpeg_path=self.ffmpeg)
                    self.assertEqual(prepared["stats"]["ready"], 1, prepared["failures"])
                    record = audio_tracks.get_track(project, item, verify_file=True)
                    self.assertEqual(probe.call_count, 1)
                self.assertEqual(incoming.read_bytes(), original)
                self.assertEqual(Path(item["audio_path"]).read_bytes(), original)
                self.assertEqual(record["clip_specification"]["encoding"], settings["encoding"])
                self.verify(record["audio_path"], width, 48000, 1, record["clip_specification"]["frames"])


    def test_pcm32_at_quantization_boundaries(self):
        self.require_tools()
        source = self.root / "near-half.wav"
        values = [2**29 + 32768 + offset for offset in (-1, 0, 1, 32)]
        with wave.open(str(source), "wb") as out:
            out.setparams((1, 4, 48000, 0, "NONE", ""))
            out.writeframes(array("i", values * 12000).tobytes())
        # FFmpeg encodes s16 as nearest/even and s24 from the high 24 bits of
        # signed s32 without dither. Passing via f32 first would lose +1.
        for width, expected in ((2, [8192, 8192, 8193, 8193]), (3, [v >> 8 for v in values]), (4, values)):
            with self.subTest(width=width):
                settings = dict(export_defaults(), encoding=f"pcm_s{width*8}le", loudness_enabled=False)
                result = process_audio(source, self.root / str(width), settings, self.ffmpeg, automatic_prepare=True)
                raw = self.verify(result["path"], width, 48000, 1, 48000)
                self.assertEqual(raw, b"".join(n.to_bytes(width, "little", signed=True) for n in expected) * 12000)


    def test_multistream_input_uses_the_probed_audio(self):
        self.require_tools()
        first, second, media = (self.root / filename for filename in ("one.wav", "two.wav", "audio.m4a"))
        fixture(first, 2, frames=48000)
        fixture(second, 2, channels=2, frames=24000)
        self.run_tool(self.ffmpeg, "-v", "error", "-i", first, "-i", second, "-map", "0:a:0", "-map", "1:a:0",
                      "-disposition:a:0", "0", "-disposition:a:1", "default", "-c:a", "aac", media)
        self.assertEqual(source_info(media)["channels"], 1)
        item = process_audio(media, self.root / "multi", dict(export_defaults(), loudness_enabled=False),
                             self.ffmpeg, automatic_prepare=True)
        self.assertGreaterEqual(item["frames"], 48000)
        self.assertLess(item["frames"], 48000 + 1024)

