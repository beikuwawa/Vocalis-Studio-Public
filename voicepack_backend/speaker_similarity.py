"""On-demand CAM++ component and offline scoring for production candidates."""

import json
import logging
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile

if not __package__:
    # The existing embedded GSV interpreter ignores PYTHONPATH.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from voicepack_backend.application_paths import get_app_paths, optional_component_directory
from voicepack_backend.worker_entries import worker_script
from voicepack_backend.storage import (exclusive_store_lease, publish_new_directory,
                                        read_json, write_json)
from voicepack_backend.tool_paths import get_tool_paths


MODEL = "3dspeaker_speech_campplus_sv_zh_en_16k-common_advanced.onnx"
RELEASE = "2026-11-19"
MODEL_URL = "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/" + MODEL
MODEL_SHA256 = "53cab20ba8f2eb2f6e2d89ecc18e88ef3222169b61b4419cbc13666744a4574b"
MODEL_SIZE = 28_281_165
CPU_WHEELS = (
    ("onnxruntime-1.19.2-cp311-cp311-win_amd64.whl", 11_085_695,
     "1c3e5d415b78337fa0b1b75291e9ea9fb2a4c1f148eb5811e7212fed02cfffa8",
     "1e/f5/9d995a685f97508b3254f17015b4a78641b0625e79480a7aed7a7a105d7c"),
    ("kaldi_native_fbank-1.22.5-cp311-cp311-win_amd64.whl", 500_348,
     "caf8dd0adcbd561f7ff4fdc08573b54209a1abf75c6fa4ab2a492033ef5b043e",
     "8a/9e/9b57c2ac204f7e1271398afd886679f08916edeccd39421ba0b13ca1c860"),
)
DOWNLOAD_BYTES = MODEL_SIZE + sum(size for _, size, _, _ in CPU_WHEELS)
_PROFILE_DIR = "speaker_similarity"
_FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_LOG = logging.getLogger(__name__)


def component_root():
    return optional_component_directory(_PROFILE_DIR, RELEASE)


def component_receipt(root=None):
    root = root if root is not None else component_root()
    try:
        receipt = read_json(root / "install.json", limit=16_384)
        if (receipt["sha256"] == MODEL_SHA256 and (root / MODEL).stat().st_size == MODEL_SIZE
                and (root / "runtime/onnxruntime/__init__.py").is_file()
                and (root / "runtime/kaldi_native_fbank/__init__.py").is_file()):
            return receipt
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def offline_manifest():
    files = {MODEL: {"size": MODEL_SIZE, "sha256": MODEL_SHA256}}
    files.update({name: {"size": size, "sha256": checksum} for name, size, checksum, _ in CPU_WHEELS})
    return {"schema_version": 1, "component": _PROFILE_DIR, "version": RELEASE,
            "platform": "win_amd64", "python": "3.11", "files": files}


def _offline_member(name, directory):
    if name == "LICENSES":
        return directory
    if name.startswith("LICENSES/"):
        return not directory and "/" not in name.removeprefix("LICENSES/") and Path(name).suffix.lower() in (
            "", ".txt", ".md", ".license", ".notice")
    return not directory and (name in ("manifest.json", "THIRD_PARTY_NOTICES.md")
                              or name == MODEL or any(name == wheel[0] for wheel in CPU_WHEELS))


def install_component(archive=None, *, progress=None):
    from voicepack_backend.setup_assets import _safe_extract

    if os.name != "nt" or sys.version_info[:2] != (3, 11) or struct.calcsize("P") != 8:
        raise ValueError("CAM++ 需要 Vocalis 的 Windows x64 Python 3.11 服务。")
    notify = progress or (lambda phase, message: None)
    root = component_root()
    manifest = offline_manifest()
    archive_limit = DOWNLOAD_BYTES + 4 * 1024 ** 2
    if archive is not None and Path(archive).stat().st_size > archive_limit:
        raise ValueError("CAM++ 离线包大小超出预期上限。")
    root.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_store_lease(root):
        receipt = component_receipt(root)
        if receipt is not None:
            if archive is not None:
                with ZipFile(archive) as package:
                    try:
                        entry = package.getinfo("manifest.json")
                    except KeyError as exc:
                        raise ValueError("CAM++ 离线包缺少 manifest.json。") from exc
                    if entry.file_size > 16_384:
                        raise ValueError("CAM++ 离线包清单超出大小上限。")
                    with package.open(entry) as stream:
                        supplied = json.loads(stream.read(16_385).decode("utf-8-sig"))
                    if supplied != manifest:
                        raise ValueError("离线包清单与本版本锁定的 CAM++ Windows x64 组件不一致。")
            notify("already_installed", "已安装同版本 CAM++。")
            return receipt
        if root.exists() or root.is_symlink():
            raise ValueError(f"CAM++ 安装目录已存在且没有有效记录，已保留：{root}")
        with tempfile.TemporaryDirectory(prefix=".campp-", dir=root.parent) as temporary:
            work = Path(temporary)
            payload, stage = work / "payload", work / "release"
            if archive is None:
                from voicepack_backend.v5_deployment import download

                notify("download", "正在获取 CAM++ 模型与 CPU 依赖。")
                download(MODEL_URL, payload / MODEL, MODEL_SIZE, MODEL_SHA256)
                for name, size, checksum, location in CPU_WHEELS:
                    url = f"https://files.pythonhosted.org/packages/{location}/{name}"
                    download(url, payload / name, size, checksum)
            else:
                from voicepack_backend.v5_deployment import BadBytes, _verify_partial

                notify("extract_archive", "正在读取 CAM++ 离线包。")
                _safe_extract(archive, payload, archive_limit, member_allowed=_offline_member)
                if not (payload / "manifest.json").is_file():
                    raise ValueError("CAM++ 离线包缺少 manifest.json。")
                if read_json(payload / "manifest.json", limit=16_384) != manifest:
                    raise ValueError("离线包清单与本版本锁定的 CAM++ Windows x64 组件不一致。")
                notices = payload / "THIRD_PARTY_NOTICES.md"
                if (not notices.is_file() or not notices.stat().st_size
                        or not any(path.stat().st_size for path in (payload / "LICENSES").glob("*"))):
                    raise ValueError("CAM++ 离线包缺少第三方声明或许可证。")
                notify("verify_payload", "正在核对模型与 CPU 依赖的大小和 SHA-256。")
                for name, pinned in manifest["files"].items():
                    path = payload / name
                    if not path.is_file():
                        raise ValueError("CAM++ 安装资料缺少文件：" + name)
                    try:
                        _verify_partial(path, pinned["size"], pinned["sha256"])
                    except BadBytes as exc:
                        raise ValueError("CAM++ 文件大小或 SHA-256 不匹配：" + name) from exc
            notify("install_runtime", "正在准备 CAM++ 的 CPU 运行文件。")
            stage.mkdir()
            (payload / MODEL).rename(stage / MODEL)
            for name, _, _, _ in CPU_WHEELS:
                _safe_extract(payload / name, stage / "runtime", 128 * 1024 ** 2)
            receipt = {
                "version": RELEASE, "source": MODEL_URL, "sha256": MODEL_SHA256,
                "license_note": "CAM++ (3D-Speaker) from sherpa-onnx. See THIRD_PARTY_NOTICES.",
                "dependencies": [name for name, _, _, _ in CPU_WHEELS],
                "download_bytes": DOWNLOAD_BYTES,
                "installed_bytes": sum(path.stat().st_size for path in stage.rglob("*") if path.is_file()),
            }
            write_json(stage / "install.json", receipt)
            if component_receipt(stage) is None:
                raise ValueError("CAM++ 暂存内容缺少模型或 CPU 运行文件。")
            publish_new_directory(stage, root)
        notify("installed", f"已安装 CAM++，占用 {receipt['installed_bytes']} 字节。")
        return receipt


def _run_worker(python, argv, where, cancelled, *, env=None):
    from voicepack_backend.win_job import WindowsJob

    with subprocess.Popen([str(python), "-B", str(worker_script("speaker_similarity")), *argv],
                          cwd=where, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, encoding="utf-8", errors="replace", env=env,
                          creationflags=_FLAGS) as process:
        job = WindowsJob() if os.name == "nt" else None
        try:
            if job is not None:
                job.assign(process.pid)
            while True:
                try:
                    output, error = process.communicate(timeout=0.25)
                    break
                except subprocess.TimeoutExpired:
                    if cancelled():
                        if job is not None:
                            job.close()
                        else:
                            process.kill()
                        process.communicate()
                        return None
        finally:
            if job is not None:
                job.close()
        if process.returncode:
            raise RuntimeError(error.strip())
        return json.loads(output)


def score_candidates(reference_path, candidates, *, cancelled=None):
    """Return (verified backend, cosine scores by candidate number); misses stay unscored."""
    root = component_root()
    cancelled = cancelled or (lambda: False)
    if not reference_path or not candidates or cancelled() or component_receipt(root) is None:
        return "", {}
    tools = get_tool_paths()
    scratch = get_app_paths().temp_dir
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="speaker-similarity-", dir=scratch) as directory:
        directory = Path(directory)
        inputs = directory / "inputs.json"
        features = directory / "features.npz"
        write_json(inputs, {"reference": str(reference_path),
                            "candidates": [(number, str(path)) for number, path in candidates]})
        env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        try:
            prepared = _run_worker(sys.executable, ["features", str(root), str(tools.export_ffmpeg),
                                   str(inputs), str(features)], directory, cancelled, env=env)
        except (OSError, ValueError, RuntimeError) as exc:
            _LOG.warning("CAM++ preprocessing unavailable: %s", exc)
            return "", {}
        if not prepared or cancelled():
            return "", {}

        from voicepack_backend.local_gsv import resolve_local_gsv
        from voicepack_backend.portable_runtime import runtime_path

        devices = []
        for version in ("v2ProPlus", "v5dev"):
            try:
                profile = resolve_local_gsv(version)
            except (OSError, ValueError):
                continue
            cuda_python = Path(profile["python"])
            runtime = cuda_python.parent.parent if cuda_python.parent.name.lower() == "scripts" else cuda_python.parent
            site = runtime / "Lib/site-packages"
            if not (site / "onnxruntime/capi/onnxruntime_providers_cuda.dll").is_file():
                continue
            gpu_env = {key: value for key, value in env.items()
                       if key not in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "CONDA_PREFIX")}
            gpu_env.update(PYTHONUTF8="0", PATH=runtime_path(profile["root"], local_source=profile))
            devices.append(("CUDA", cuda_python, str(site / "torch/lib"), gpu_env))
            break
        devices.append(("CPU", sys.executable, "", env))
        for backend, python, dlls, worker_env in devices:
            if cancelled():
                break
            try:
                rows = _run_worker(python, ["score", str(root), str(features), backend, dlls],
                                   directory, cancelled, env=worker_env)
            except (OSError, ValueError, RuntimeError) as exc:
                _LOG.warning("CAM++ %s scoring unavailable: %s", backend, exc)
                continue
            if rows and not cancelled():
                return backend, {int(number): float(score) for number, score in rows.items()}
        return "", {}


def _features(root, ffmpeg, inputs, output):
    sys.path.insert(0, str(root / "runtime"))
    import kaldi_native_fbank as knf
    import numpy as np

    options = knf.FbankOptions()
    options.frame_opts.dither = 0
    options.frame_opts.samp_freq = 16000
    options.frame_opts.snip_edges = True
    options.mel_opts.num_bins = 80
    options.mel_opts.debug_mel = False
    request = json.loads(inputs.read_text(encoding="utf-8"))
    matrices = {}
    for key, path in [("reference", request["reference"]), *request["candidates"]]:
        result = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", path, "-vn", "-ac", "1",
                                 "-ar", "16000", "-f", "f32le", "pipe:1"], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, creationflags=_FLAGS)
        if result.returncode == 0:
            samples = np.frombuffer(result.stdout, dtype="<f4")
            if samples.size and np.isfinite(samples).all() and np.any(samples):
                fbank = knf.OnlineFbank(options)
                fbank.accept_waveform(16000, samples.tolist())
                fbank.input_finished()
                if fbank.num_frames_ready > 1:
                    frames = np.stack([fbank.get_frame(index) for index in range(fbank.num_frames_ready)])
                    frames -= frames.mean(axis=0, keepdims=True)
                    matrices[str(key)] = frames[np.newaxis, :, :]
        if key == "reference" and key not in matrices:
            return False
    if len(matrices) < 2:
        return False
    np.savez(output, **matrices)
    return True


def _score(root, features, backend, dlls):
    cuda = backend == "CUDA"
    dll_directory = None
    if cuda:
        if Path(dlls).is_dir():
            dll_directory = os.add_dll_directory(dlls)
            os.environ["PATH"] = dlls + os.pathsep + os.environ.get("PATH", "")
    else:
        sys.path.insert(0, str(root / "runtime"))
    import numpy as np
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.enable_profiling = cuda
    if cuda:
        options.profile_file_prefix = str(features.parent / "campp-cuda")
    provider = "CUDAExecutionProvider" if cuda else "CPUExecutionProvider"
    # Each clip can have a different duration. Avoid re-benchmarking cuDNN
    # convolutions for every new frame count in this single comparison.
    execution = (provider, {"cudnn_conv_algo_search": "DEFAULT"}) if cuda else provider
    session = ort.InferenceSession(str(root / MODEL), sess_options=options, providers=[execution])
    session.disable_fallback()
    if provider not in session.get_providers():
        raise RuntimeError(f"{provider} did not initialize")
    input_name = session.get_inputs()[0].name

    def embedding(frames):
        vector = session.run(None, {input_name: frames})[0].reshape(-1)
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm == 0:
            raise ValueError("CAM++ produced an invalid embedding")
        return vector / norm

    rows = {}
    with np.load(features, allow_pickle=False) as matrices:
        reference = embedding(matrices["reference"])
        for name in matrices.files:
            if name == "reference":
                continue
            try:
                vector = embedding(matrices[name])
                rows[name] = float(np.clip(reference @ vector, -1.0, 1.0))
            except (ValueError, RuntimeError, ort.capi.onnxruntime_pybind11_state.Fail,
                    ort.capi.onnxruntime_pybind11_state.InvalidArgument):
                if cuda:
                    raise
    if cuda:
        trace = json.loads(Path(session.end_profiling()).read_text(encoding="utf-8"))
        runs = [event for event in trace if event.get("name") == "model_run"]
        kernels = [event["ts"] for event in trace if event.get("cat") == "Node"
                   and event.get("args", {}).get("provider") == provider
                   and not event["args"].get("op_name", "").startswith("Memcpy")]
        if len(runs) != len(rows) + 1 or any(not any(run["ts"] <= ts < run["ts"] + run["dur"]
                                                 for ts in kernels) for run in runs):
            raise RuntimeError("CAM++ did not execute CUDA kernels for every embedding")
    if dll_directory is not None:
        dll_directory.close()
    return rows


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("install", "features", "score"))
    parser.add_argument("paths", nargs="*")
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    if args.mode == "install":
        def notify(phase, message):
            print(json.dumps({"phase": phase, "component": "CAM++", "message": message}, ensure_ascii=False),
                  flush=True)
        try:
            install_component(args.archive, progress=notify)
        except (OSError, ValueError, RuntimeError, BadZipFile) as exc:
            notify("error", str(exc))
            raise SystemExit(1)
    elif args.mode == "features":
        root, ffmpeg, inputs, output = args.paths
        print(json.dumps(_features(Path(root), ffmpeg, Path(inputs), Path(output))))
    else:
        root, features, backend, dlls = args.paths
        print(json.dumps(_score(Path(root), Path(features), backend, dlls)))
