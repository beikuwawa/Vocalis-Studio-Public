"""Encode the edited track's linear gain once for byte-copy WAV delivery."""
from array import array
from functools import lru_cache
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
import wave

from .audio_export import AudioExportCancelled, _publication_lock
from .audio_io import cached_value, file_token
from .audio_processing import _double_resample, _run
from .pcm_wav import WIDTHS, pcm_header, pcm_samples, wav_stream_structure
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


def _render_samples(source, output, native, spec, cancelled):
    """Change depth and gain in one pass; do not quantize and then apply gain."""
    src, dst = native["sample_width"], spec["sample_width"]
    db = spec.get("gain_db", 0)
    table = _gain_table(db) if src == dst == 2 else None
    # Scale by an exact power of two and round once to nearest/even, no dither.
    factor = 10.0 ** (db / 20.0) * 2.0 ** (8 * (dst - src))
    limit = 1 << (8 * dst - 1)
    with source.open("rb") as reader:
        info, (offset, size) = wav_stream_structure(reader, source.stat().st_size)
        if info["encoding"] not in WIDTHS or any(info[k] != native[k] for k in (
                "encoding", "sample_rate", "channels", "frames", "sample_width")):
            raise ValueError("在轨 WAV 与当前剪辑规格不一致，已保留上一版音轨")
        reader.seek(offset)
        with wave.open(str(output), "wb") as writer:
            writer.setparams((info["channels"], dst, info["sample_rate"], info["frames"], "NONE", ""))
            while size:
                if cancelled and cancelled():
                    raise AudioExportCancelled("已取消音轨更新")
                count = min(size, 32768 * src * info["channels"])
                raw = reader.read(count)
                if len(raw) != count:
                    raise ValueError("在轨 WAV 不完整，已保留上一版音轨")
                size -= count
                samples = pcm_samples(raw, src)
                if table is not None:
                    encoded = array("h", map(table.__getitem__, samples)).tobytes()
                else:
                    values = (min(limit - 1, max(-limit, round(s * factor))) for s in samples)
                    if dst == 3:
                        encoded = b"".join(s.to_bytes(3, "little", signed=True) for s in values)
                    else:
                        encoded = array("h" if dst == 2 else "i", values).tobytes()
                writer.writeframesraw(encoded)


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
    # v2 names without a depth suffix permanently designate PCM16.
    if spec["sample_width"] != 2:
        name += "-b%d" % (8 * spec["sample_width"])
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
    # Keep the deployed PCM16 path byte-compatible. Higher depths use double
    # during both mixing and resampling, then the selected FFmpeg PCM encoder.
    high = max(native["sample_width"], spec["sample_width"]) > 2
    filters = (_double_resample(spec["sample_rate"], spec["channels"]) if high else
               f"aformat=sample_fmts=flt:sample_rates={spec['sample_rate']}:channel_layouts={layout}")
    if spec.get("gain_db"):
        precision = "double" if high else "float"
        filters = f"volume={spec['gain_db']}dB:precision={precision}," + filters
    _run(Path(ffmpeg), ["-v", "error", "-xerror", "-i", str(source), "-vn",
         "-af", filters, "-c:a", spec["encoding"], str(output)], output.parent, "track_format", cancelled)


def delivery_frames(path, native, spec):
    """Read only the rendered cache header, once per unchanged file token."""
    converted = cached_value(path, "delivery_header", lambda: pcm_header(path)[0])
    expected = round(native["frames"] * spec["sample_rate"] / native["sample_rate"])
    tolerance = int(native["sample_rate"] != spec["sample_rate"])
    if (any(converted[k] != spec[k] for k in ("channels", "encoding", "sample_rate", "sample_width"))
            or abs(converted["frames"] - expected) > tolerance):
        raise ValueError("在轨规格转换输出不完整，已保留上一版音轨")
    return converted["frames"]


def prepare_pcm(project, track, spec, ffmpeg_path=None, cancelled=None):
    source, final = pcm_paths(project, track, spec)
    native = track["clip_specification"]
    convert = any(native[k] != spec[k] for k in ("sample_rate", "channels"))
    frames = native["frames"] if final == source else None
    if final != source:
        before = file_token(source)

        def render(output):
            nonlocal frames
            if convert:
                _convert_pcm(source, output, native, spec, ffmpeg_path, cancelled)
                frames = delivery_frames(output, native, spec)
            else:
                _render_samples(source, output, native, spec, cancelled)
                frames = native["frames"]
            if file_token(source) != before:
                raise ValueError("渲染期间剪辑文件已变化")
        _materialize(final, render)
    if frames is None:
        frames = delivery_frames(final, native, spec)
    return dict(delivery_render_version=RENDER_VERSION, delivery_specification=spec,
                delivery_clip_sha256=track["export_sha256"], delivery_frames=frames,
                delivery_path=str(final), gain_source_path=str(source))
