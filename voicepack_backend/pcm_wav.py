"""Shared RIFF reader. Data offsets are independent of BWF metadata and fmt size."""
from array import array
import io
from pathlib import Path
import struct
import sys

WIDTHS = {"pcm_s16le": 2, "pcm_s24le": 3, "pcm_s32le": 4}


def wav_structure(path, *, raw_bytes=None):
    """Read RIFF PCM/float headers without Python 3.11's float-WAV limitation."""
    if raw_bytes is not None:
        return wav_stream_structure(io.BytesIO(raw_bytes), len(raw_bytes))
    path = Path(path)
    with path.open("rb") as stream:
        return wav_stream_structure(stream, path.stat().st_size)


def wav_stream_structure(stream, size):
    header = stream.read(12)
    if len(header) != 12 or header[:4] != b"RIFF" or header[8:] != b"WAVE":
        raise ValueError("音频不是可解码的 RIFF WAV")
    declared_end = struct.unpack("<I", header[4:8])[0] + 8
    if declared_end > size or declared_end < 12:
        raise ValueError("WAV 文件头或音频数据被截断")
    fmt, data = None, None
    while stream.tell() + 8 <= declared_end:
        chunk_header = stream.read(8)
        if len(chunk_header) != 8:
            raise ValueError("WAV 数据块被截断")
        chunk_id, length = struct.unpack("<4sI", chunk_header)
        offset = stream.tell()
        if offset + length > declared_end:
            raise ValueError("WAV 数据块被截断")
        if chunk_id == b"fmt ":
            if length < 16:
                raise ValueError("WAV 格式信息不完整")
            fmt_size = length
            fmt = stream.read(min(length, 40))
            if len(fmt) != min(length, 40):
                raise ValueError("WAV 格式信息被截断")
        elif chunk_id == b"data":
            if data is not None:
                raise ValueError("不支持含多个数据块的 WAV")
            data = (offset, length)
        stream.seek(offset + length + (length & 1))
    if fmt is None or data is None:
        raise ValueError("WAV 缺少格式或音频数据")
    tag, channels, rate, byte_rate, alignment, bits = struct.unpack("<HHIIHH", fmt[:16])
    if tag == 0xfffe:
        if len(fmt) < 40 or fmt[28:40] != b"\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71":
            raise ValueError("不支持的 WAV 扩展编码")
        extra, valid_bits = struct.unpack_from("<HH", fmt, 16)
        if extra < 22 or extra + 18 > fmt_size or not 0 < valid_bits <= bits:
            raise ValueError("WAV 扩展格式的有效位数或长度无效")
        tag = struct.unpack("<I", fmt[24:28])[0]
    if (tag not in (1, 3) or channels < 1 or rate < 1 or byte_rate != rate * alignment
            or bits % 8 or alignment != channels * (bits // 8)):
        raise ValueError("源音频不是有效 PCM 或浮点 WAV")
    if (tag == 1 and bits not in (8, 16, 24, 32)) or (tag == 3 and bits not in (32, 64)):
        raise ValueError("不支持的 WAV 位深")
    if data[1] == 0 or data[1] % alignment:
        raise ValueError("WAV 音频为空或帧数据不完整")
    frames = data[1] // alignment
    encoding = ("pcm_u8" if bits == 8 else "pcm_s%dle" % bits) if tag == 1 else "pcm_f%dle" % bits
    info = {"sample_rate": rate, "channels": channels, "sample_width": bits // 8,
        "frames": frames, "duration": frames / rate, "encoding": encoding}
    return info, data


def pcm_header(path, *, raw_bytes=None):
    info, data = wav_structure(path, raw_bytes=raw_bytes)
    if info["encoding"] not in WIDTHS:
        raise ValueError("需要非空整数 PCM16 / PCM24 / PCM32 WAV")
    return info, data


def read_pcm(path, *, raw_bytes=None):
    if raw_bytes is None:
        from .audio_io import read_bytes
        raw_bytes = read_bytes(path)
    info, (offset, size) = pcm_header(path, raw_bytes=raw_bytes)
    return info, raw_bytes[offset:offset + size]


def pcm_samples(raw, width):
    """Signed container samples. Extensible valid bits are left aligned."""
    if width == 3:
        # Shift the high byte into the sign position before arithmetic shift.
        packed = bytearray(4 * (len(raw) // 3))
        for i in range(3):
            packed[i + 1::4] = raw[i::3]
        raw = packed
    values = array("h" if width == 2 else "i")
    values.frombytes(raw)
    if sys.byteorder != "little":
        values.byteswap()
    if width == 3:
        return array("i", (v >> 8 for v in values))
    return values


def write_slot_silence(path, settings):
    """The dedicated, exactly 100 ms silent slot never enters loudness matching."""
    import wave
    rate = settings.get("sample_rate") or 48000
    channels = settings.get("channels", 1)
    width = WIDTHS[settings.get("encoding", "pcm_s16le")]
    with wave.open(str(path), "wb") as audio:
        audio.setparams((channels, width, rate, 0, "NONE", "not compressed"))
        audio.writeframes(bytes(rate // 10 * channels * width))
