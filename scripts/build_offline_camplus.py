"""Build the Windows x64 CAM++ offline ZIP from the pinned original inputs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voicepack_backend.speaker_similarity import CPU_WHEELS, MODEL, MODEL_URL, offline_manifest


SOURCE_CARD = (
    "https://www.modelscope.cn/api/v1/models/iic/speech_campplus_sv_zh_en_16k-common_advanced/"
    "repo?Revision=v1.0.0&FilePath=README.md"
)
NOTICE = f"""# Vocalis CAM++ offline component

This archive includes the original ONNX release asset and the original Windows x64 CPython 3.11 CPU wheels. Each payload retains its upstream filename and hash.

- **CAM++ (3D-Speaker, Alibaba DAMO Academy)** — The [ModelScope v1.0.0 model card]({SOURCE_CARD}) declares Apache License 2.0. The copy of that card is in `LICENSES/CAMPP-ModelScope-v1.0.0.md`. The license text is in `LICENSES/Apache-2.0.txt`. This is the unmodified [2026-11-19 sherpa-onnx ONNX release asset]({MODEL_URL}), after the upstream [segment-pooling correction](https://github.com/k2-fsa/sherpa-onnx/pull/4237).
- **ONNX Runtime 1.19.2 (Microsoft Corporation)** — MIT. Original license and third-party notices are preserved in the wheel and copied into `LICENSES/`. [PyPI release](https://pypi.org/project/onnxruntime/1.19.2/).
- **kaldi-native-fbank 1.22.5 (k2-fsa contributors)** — Apache License 2.0. The original wheel license is preserved and copied into `LICENSES/`. [PyPI release](https://pypi.org/project/kaldi-native-fbank/1.22.5/).

Uses the existing Vocalis Windows x64 Python 3.11 service. Torch, GPT-SoVITS, and CUDA are outside this component's package.
"""


def archive_entry(name, *, compressed=False):
    # Fixed ZIP metadata allows rebuilding identical bytes from the same inputs.
    item = ZipInfo(name, (2026, 11, 19, 0, 0, 0))
    item.compress_type = ZIP_DEFLATED if compressed else ZIP_STORED
    return item


def add_payload(archive, name, path, expected):
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as source, archive.open(archive_entry(name, compressed=name == MODEL), "w") as out:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            out.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    if size != expected["size"] or digest.hexdigest() != expected["sha256"]:
        raise ValueError(f"Payload size or SHA-256 does not match the pinned release: {path}")


def build(model, inputs, output):
    card = (inputs / "CAMPP-MODELSCOPE-README.md").read_bytes()
    if b"license: Apache License 2.0" not in card.splitlines():
        raise ValueError(f"Expected the Apache-2.0 declaration from {SOURCE_CARD}")
    apache_license = (inputs / "Apache-2.0.txt").read_bytes()
    if b"Version 2.0, January 2004" not in apache_license:
        raise ValueError("Expected the unmodified Apache License 2.0 text")

    manifest = offline_manifest()
    payloads = {MODEL: model, **{name: inputs / name for name, _, _, _ in CPU_WHEELS}}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".camplus-", dir=output.parent) as stage:
        staged = Path(stage) / output.name
        with ZipFile(staged, "w") as archive:
            archive.writestr(archive_entry("manifest.json"),
                             json.dumps(manifest, indent=2, sort_keys=True) + "\n")
            for name, path in payloads.items():
                add_payload(archive, name, path, manifest["files"][name])
            archive.writestr(archive_entry("THIRD_PARTY_NOTICES.md"), NOTICE)
            archive.writestr(archive_entry("LICENSES/CAMPP-ModelScope-v1.0.0.md", compressed=True), card)
            archive.writestr(archive_entry("LICENSES/Apache-2.0.txt", compressed=True), apache_license)
            onnx, fbank = (payloads[row[0]] for row in CPU_WHEELS)
            with ZipFile(onnx) as wheel:
                archive.writestr(archive_entry("LICENSES/ONNXRuntime-MIT.txt", compressed=True),
                                 wheel.read("onnxruntime/LICENSE"))
                archive.writestr(archive_entry("LICENSES/ONNXRuntime-ThirdPartyNotices.txt", compressed=True),
                                 wheel.read("onnxruntime/ThirdPartyNotices.txt"))
            with ZipFile(fbank) as wheel:
                archive.writestr(archive_entry("LICENSES/Kaldi-Native-Fbank-Apache-2.0.txt", compressed=True),
                                 wheel.read("kaldi_native_fbank-1.22.5.dist-info/LICENSE"))
        os.replace(staged, output)
    with output.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    print(f"{output.resolve()}  {output.stat().st_size} bytes  SHA-256 {digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path, help="Path to the original ONNX release asset")
    parser.add_argument("--inputs", required=True, type=Path,
                        help="Directory with the two original wheels, CAMPP-MODELSCOPE-README.md and Apache-2.0.txt")
    parser.add_argument("--output", required=True, type=Path, help="Destination ZIP path")
    args = parser.parse_args()
    build(args.model, args.inputs, args.output)


if __name__ == "__main__":
    main()
