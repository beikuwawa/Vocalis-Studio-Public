"""Encode the edited track's linear gain once for byte-copy WAV delivery."""
from array import array
from functools import lru_cache
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
import wave

from .audio_export import AudioExportCancelled, _publication_lock
from .audio_io import file_token
from .audio_processing import _run
from .project_paths import clip_directory
from .storage import contained_path, retry_on_transient_handle


RENDER_VERSION = 2


@lru_cache(maxsize=8)
def _gain_table(db):
    # Match TrackGainOutput's float factor and sample product before PCM16 encoding.
    scale = array("f", [10.0 ** (db / 20.0)])[0]
    signed_samples = chain(range(32768), range(-32768, 0))
    amplified = array("f", (sample * scale for sample in signed_samples))
    return array("h", (min(32767, max(-32768, round(value))) for value in amplified))


def _apply_gain(source, output, db, cancelled):
    table = _gain_table(db)
    with wave.open(str(source), "rb") as reader, wave.open(str(output), "wb") as writer:
        if reader.getsampwidth() != 2 or reader.getcomptype() != "NONE":
            raise ValueError("在轨音量编辑需要未压缩的 PCM16 WAV")
        writer.setparams(reader.getparams())
        remaining = reader.getnframes()
        while remaining:
            if cancelled and cancelled():
                raise AudioExportCancelled("已取消音轨更新")
            count = min(remaining, 32768)
            chunk = reader.readframes(count)
            if len(chunk) != count * 2 * reader.getnchannels():
                raise ValueError("在轨 WAV 不完整，已保留上一版音轨")
            samples = memoryview(chunk).cast("h")
            writer.writeframesraw(array("h", map(table.__getitem__, samples)).tobytes())
            remaining -= count


def pcm_paths(project, track, spec):
    source = contained_path(project, track["audio_path"])
    convert = any(track["clip_specification"][k] != spec[k]
                  for k in ("sample_rate", "sample_width", "channels", "encoding"))
    db = spec.get("gain_db", 0)
    if not convert and not db:
        return source, source
    directory = contained_path(project, clip_directory(project, track) / f"track-pcm-v{RENDER_VERSION}")
    digest = track["export_sha256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("音轨剪辑标识无效")
    name = "%s-%d-%d" % (digest, spec["sample_rate"], spec["channels"])
    if db:
        name += "-g%d" % round(db * 10)
    return source, contained_path(project, directory / (name + ".wav"))


def _materialize(target, render):
    target.parent.mkdir(parents=True, exist_ok=True)
    with _publication_lock(target):
        if not target.is_file():
            with TemporaryDirectory(prefix=".render-", dir=str(target.parent)) as temporary:
                output = Path(temporary) / "track.wav"
                render(output)
                retry_on_transient_handle(lambda: output.replace(target))


def _convert_pcm(source, output, native, spec, ffmpeg, cancelled):
    if ffmpeg is None:
        from .tool_paths import get_tool_paths
        ffmpeg = get_tool_paths().export_ffmpeg
    layout = "mono" if spec["channels"] == 1 else "stereo"
    # Gain and resampling stay floating point until the one PCM16 encode.
    filters = f"aformat=sample_fmts=flt:sample_rates={spec['sample_rate']}:channel_layouts={layout}"
    if spec.get("gain_db"):
        filters = f"volume={spec['gain_db']}dB:precision=float," + filters
    _run(Path(ffmpeg), ["-v", "error", "-xerror", "-i", str(source), "-vn",
         "-af", filters, "-c:a", "pcm_s16le", str(output)], output.parent, "track_format", cancelled)
    with wave.open(str(output), "rb") as converted:
        expected = round(native["frames"] * spec["sample_rate"] / native["sample_rate"])
        if (converted.getnchannels() != spec["channels"] or converted.getsampwidth() != 2
                or converted.getframerate() != spec["sample_rate"]
                or converted.getnframes() < 1 or abs(converted.getnframes() - expected) > 1):
            raise ValueError("在轨规格转换输出不完整，已保留上一版音轨")


def prepare_pcm(project, track, spec, ffmpeg_path=None, cancelled=None):
    source, final = pcm_paths(project, track, spec)
    native = track["clip_specification"]
    convert = any(native[k] != spec[k] for k in ("sample_rate", "sample_width", "channels", "encoding"))
    db = spec.get("gain_db", 0)
    if final != source:
        before = file_token(source)

        def render(output):
            if convert:
                _convert_pcm(source, output, native, spec, ffmpeg_path, cancelled)
            else:
                _apply_gain(source, output, db, cancelled)
            if file_token(source) != before:
                raise ValueError("渲染期间剪辑文件已变化")
        _materialize(final, render)
    frames = native["frames"]
    if convert:
        with wave.open(str(final), "rb") as audio:
            frames = audio.getnframes()
    return dict(delivery_render_version=RENDER_VERSION, delivery_specification=spec,
                delivery_clip_sha256=track["export_sha256"], delivery_frames=frames,
                delivery_path=str(final), gain_source_path=str(source))
