"""Build a standalone ASR runtime ZIP from explicit, audited upstream inputs."""

from __future__ import annotations

import argparse
from email.parser import BytesParser
import json
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from patch_standalone_funasr import defer_optional_funasr_imports
from voicepack_backend.asr_runtime_component import COMPONENT, ENGINES, RELEASE
from voicepack_backend.setup_assets import _safe_extract
from voicepack_backend.storage import file_hash, write_json


PYTHON_SOURCE = "https://www.python.org/ftp/python/3.11.5/python-3.11.5-embed-amd64.zip"
FUNASR_LICENSE_SOURCE = "https://raw.githubusercontent.com/modelscope/FunASR/c087854f71960341933a71442583dbc53d9b4e14/LICENSE"
_EXCLUDED = {"av", "kaldiio", "pytorch-wpe", "pip", "gpt-sovits"}
_WHEEL_MODEL_FILES = {"faster_whisper/assets/silero_decoder_v5.onnx", "faster_whisper/assets/silero_encoder_v5.onnx"}
_WEIGHT_SUFFIXES = {".onnx", ".pth", ".pt", ".ckpt", ".safetensors", ".gguf"}


def _distribution(wheel):
    with ZipFile(wheel) as archive:
        path, = (entry for entry in archive.namelist()
                 if entry.count("/") == 1 and entry.endswith(".dist-info/METADATA"))
        metadata = BytesParser().parsebytes(archive.read(path))
    return metadata["Name"].lower().replace("_", "-"), metadata


def _defer_pyav_import(site_packages):
    audio = site_packages / "faster_whisper/audio.py"
    source = audio.read_text(encoding="utf-8")
    for anchor in ("\nimport av\n", "    resampler = av.audio.resampler.AudioResampler(",
                   "        except av.error.InvalidDataError:"):
        if source.count(anchor) != 1:
            raise ValueError("Faster Whisper 1.1.1 的音频解码接口已变化。")
    source = source.replace("\nimport av\n", "\n")
    source = source.replace("    resampler = av.audio.resampler.AudioResampler(",
                            "    import av\n\n    resampler = av.audio.resampler.AudioResampler(")
    source = source.replace("        except av.error.InvalidDataError:",
                            "        except InvalidDataError:")
    anchor = "def _ignore_invalid_frames(frames):\n"
    if source.count(anchor) != 1:
        raise ValueError("Faster Whisper 1.1.1 的 PyAV 帧接口已变化。")
    source = source.replace(anchor, anchor + "    from av.error import InvalidDataError\n\n")
    anchor = "def _group_frames(frames, num_samples=None):\n"
    if source.count(anchor) != 1:
        raise ValueError("Faster Whisper 1.1.1 的 PyAV 帧分组接口已变化。")
    source = source.replace(anchor, anchor + "    import av\n\n")
    audio.write_text(source, encoding="utf-8")


def stage_runtime(python_archive, wheels, stage, engines, funasr_license=None):
    stage = Path(stage)
    if stage.exists():
        raise FileExistsError(str(stage))
    runtime = stage / "runtime"
    packages = runtime / "Lib/site-packages"
    _safe_extract(python_archive, runtime, 64 * 1024 ** 2)
    (runtime / "python311._pth").write_text("python311.zip\n.\nLib/site-packages\n", encoding="utf-8")
    packages.mkdir(parents=True)
    selection = {}
    source_records = []
    for wheel in wheels:
        name, metadata = _distribution(wheel)
        if name in _EXCLUDED or name in selection:
            raise ValueError("重复或不允许的构建输入：" + wheel.name)
        selection[name] = metadata["Version"]
        source_records.append({"file": wheel.name, "sha256": file_hash(wheel), "size": wheel.stat().st_size,
                               "package": name, "version": metadata["Version"],
                               "license": metadata["License-Expression"] or metadata["License"] or "见原 wheel 许可",
                               "source": "https://download.pytorch.org/whl/cpu" if name in ("torch", "torchaudio")
                               else f"https://pypi.org/project/{name}/{metadata['Version']}/"})
    if "faster_whisper" in engines and selection.get("faster-whisper") != "1.1.1":
        raise ValueError("需要固定 Faster Whisper 1.1.1。")
    if "funasr" in engines and (selection.get("funasr") != "1.0.27" or funasr_license is None):
        raise ValueError("需要固定 FunASR 1.0.27 和对应 MIT 许可证。")
    with tempfile.TemporaryDirectory(prefix="asr-wheels-", dir=stage.parent) as scratch:
        for index, wheel in enumerate(wheels):
            incoming = _safe_extract(wheel, Path(scratch) / str(index), member_limit=30_000)
            for path in incoming.rglob("*"):
                if not path.is_file():
                    continue
                relative = path.relative_to(incoming)
                parts = relative.parts
                if parts[0].endswith(".data"):
                    if len(parts) < 3 or parts[1] not in ("purelib", "platlib"):
                        continue
                    relative = Path(*parts[2:])
                    parts = relative.parts
                if (parts[:2] in (("torch", "include"), ("torch", "test"))
                        or "__pycache__" in parts or path.suffix.lower() in (".pyc", ".pdb")):
                    continue
                if path.suffix.lower() in _WEIGHT_SUFFIXES and relative.as_posix() not in _WHEEL_MODEL_FILES:
                    continue
                target = packages / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.exists():
                    raise ValueError("多个 wheel 提供同一路径：" + relative.as_posix())
                shutil.copyfile(path, target)
    if "faster_whisper" in engines:
        _defer_pyav_import(packages)
    if "funasr" in engines:
        defer_optional_funasr_imports(packages)
        shutil.copyfile(funasr_license, packages / "funasr-1.0.27.dist-info/LICENSE")
    origins = {"python": {"source": PYTHON_SOURCE, "sha256": file_hash(python_archive),
                          "size": Path(python_archive).stat().st_size}, "wheels": source_records}
    if "funasr" in engines:
        origins["funasr_license"] = FUNASR_LICENSE_SOURCE
    write_json(stage / "original_sources.json", origins)
    (stage / "THIRD_PARTY_NOTICES.md").write_text(
        "# Standalone ASR runtime notices\n\n"
        "CPython and the wheels keep their bundled licenses in runtime/ and runtime/Lib/site-packages/. "
        "Original package identities are recorded in original_sources.json.\n\n"
        "Vocalis feeds 16 kHz waveform arrays decoded by its separately installed FFmpeg. "
        "When present, Faster Whisper 1.1.1 defers PyAV imports used only for standalone file decoding. "
        "Its bundled Silero VAD resources belong to the SDK. No selectable speech recognition model is included.\n\n"
        "When present, FunASR 1.0.27 (MIT) defers imports of kaldiio and pytorch_wpe to their own optional "
        "ARK, EEND or WPE paths. Neither library is included. The supported route uses local Paraformer, "
        "FSMN VAD and punctuation assets provided separately.\n", encoding="utf-8")


def build_archive(stage, archive, engines):
    stage, archive = Path(stage), Path(archive)
    manifest = stage / "manifest.json"
    files = {p.relative_to(stage).as_posix(): {"size": p.stat().st_size, "sha256": file_hash(p)}
             for p in sorted(stage.rglob("*")) if p != manifest and p.is_file()}
    write_json(manifest, {"schema_version": 1, "component": COMPONENT, "version": RELEASE,
                          "platform": "win_amd64", "engines": engines, "files": files})
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=1) as package:
        package.write(manifest, "manifest.json")
        for name in files:
            package.write(stage.joinpath(*PurePosixPath(name).parts), name)
    return {"version": RELEASE, "archive_sha256": file_hash(archive), "archive_bytes": archive.stat().st_size,
            "manifest_sha256": file_hash(manifest), "engines": engines,
            "expanded_bytes": manifest.stat().st_size + sum(record["size"] for record in files.values())}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--python-archive", type=Path, required=True)
    parser.add_argument("--wheels", type=Path, nargs="+", required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--funasr-license", type=Path)
    parser.add_argument("--engines", nargs="+", choices=ENGINES, default=list(ENGINES))
    args = parser.parse_args()
    stage_runtime(args.python_archive, args.wheels, args.stage, args.engines, args.funasr_license)
    if args.output is not None:
        pin = build_archive(args.stage, args.output, args.engines)
        write_json(args.output.with_suffix(".trust.json"), {"schema_version": 1, "releases": [pin]})
        print(json.dumps(pin, ensure_ascii=False))


if __name__ == "__main__":
    main()
