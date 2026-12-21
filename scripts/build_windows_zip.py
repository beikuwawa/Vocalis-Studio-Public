"""Build the unpack-once native Windows distribution from the current worktree."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile

from build_offline_app import DEVELOPMENT_REPORTS, SOURCE_SUFFIXES, copy_file, stage_python


ROOT = Path(__file__).resolve().parents[1]
FRONTEND_NAME = "Vocalis Studio.exe"


# Windows and the separately installed VC++ runtime provide these files.
SYSTEM_DLLS = {"d3dcompiler_47.dll", "concrt140.dll", "msvcp140.dll", "msvcp140_1.dll",
               "msvcp140_2.dll", "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll",
               "vcamp140.dll", "vccorlib140.dll", "vcomp140.dll", "vcruntime140.dll",
               "vcruntime140_1.dll", "vcruntime140_threads.dll"}


def stage_application(runtime, worker_pythons, credits):
    # These imports deliberately resolve against this checkout, not the staging tree.
    sys.path.insert(0, str(ROOT))
    from voicepack_backend.worker_entries import WORKER_MODULES
    from voicepack_backend.resident_inference import adapter_fingerprint

    compiled_by = [runtime / "python/python.exe", *worker_pythons]
    for index, python in enumerate(compiled_by):
        command = [str(python), "-I", "-S", "-B", str(ROOT / "scripts/compile_app_modules.py"),
                   str(ROOT), str(runtime)]
        for name in (*WORKER_MODULES, "clip_separation_worker", "clip_separation_onnx_worker",
                     "clip_separation_melband_worker", "video_download_worker"):
            command.extend(("--entry", "voicepack_backend." + name))
        if index:
            command.append("--worker-only")
        else:
            command.extend(("--entry", "voicepack_service.service_main"))
        subprocess.run(command, check=True)
    for tag in ("cpython-39", "cpython-312"):
        if not (runtime / "voicepack_backend" / f"worker.{tag}.pyc").is_file():
            raise ValueError(f"Worker bytecode for {tag} is missing")
    for package in ("voicepack_backend", "voicepack_service", "voicepack_ui"):
        for source in (ROOT / package).rglob("*"):
            rel = source.relative_to(ROOT)
            if not source.is_file() or "__pycache__" in rel.parts or source.suffix in (".py", ".pyc"):
                continue
            if rel.as_posix() in DEVELOPMENT_REPORTS:
                continue
            if source.suffix not in SOURCE_SUFFIXES:
                raise ValueError(f"Unclassified application resource: {rel}")
            copy_file(source, runtime / rel)
    for name in WORKER_MODULES:
        copy_file(ROOT / "packaging/worker_entry.py", runtime / "workers" / (name + ".py"))
    copy_file(ROOT / "packaging/worker_package.py", runtime / "voicepack_backend/__init__.py")
    (runtime / "voicepack_backend/adapter_fingerprint.json").write_text(
        json.dumps({"adapter_fingerprint": adapter_fingerprint()}) + "\n", encoding="utf-8")
    for name in ("ffmpeg.exe", "ffprobe.exe", "LICENSE.txt", "README.txt", "component_manifest.json"):
        copy_file(credits / "tool/ffmpeg" / name, runtime / "tool/ffmpeg" / name)
    for name in ("BUILD.md", "prepare.ps1", "localized.sed", "rebuild.cmd"):
        copy_file(ROOT / "packaging/ffmpeg-build" / name, runtime / "licenses/ffmpeg-build" / name)
    for name in ("COPYING.LGPLv2.1", "FFmpeg-LICENSE.md", "zlib-1.4.tar.gz", "zlib-LICENSE.txt"):
        copy_file(credits / "licenses/ffmpeg-build" / name, runtime / "licenses/ffmpeg-build" / name)
    for rel in ("packaging/tool_trust.json", "THIRD_PARTY_NOTICES.md", "LICENSE"):
        copy_file(ROOT / rel, runtime / rel)
    guide = ROOT / "docs/Vocalis Studio 使用说明.html"
    copy_file(guide, runtime / guide.name)
    for notice in (ROOT / "packaging/licenses").iterdir():
        copy_file(notice, runtime / "licenses" / notice.name)
    for name in ("Qt-6.7.3-GPL-3.0-only.txt", "Qt-6.7.3-LGPL-3.0-only.txt",
                 "Chromium-118.0.5993.220-LICENSE.txt"):
        copy_file(credits / "app" / name, runtime / "licenses" / name)
    copy_file(credits / "sources/FFmpeg-946fcce07b.tar.gz",
              runtime / "licenses/FFmpeg-946fcce07b.tar.gz")


def build_zip(stage, destination, *, portable_payload=False):
    expected = {"runtime"} if portable_payload else {FRONTEND_NAME, "runtime"}
    if ({item.name for item in stage.iterdir()} != expected
            or not (stage / "runtime/vocalis_frontend.exe").is_file()
            or (not portable_payload and not (stage / FRONTEND_NAME).is_file())):
        raise ValueError("Expected a clean, unused native Windows distribution directory")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=destination.name + ".",
                                     suffix=".part", delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        with zipfile.ZipFile(pending, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as archive:
            for path in sorted(stage.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts:
                    continue
                if (path.name.lower() in SYSTEM_DLLS or path.name.lower() == "qoffscreen.dll"
                        or path.suffix.lower() == ".whl"):
                    continue
                name = path.relative_to(stage).as_posix()
                archive.write(path, "VocalisStudio/" + name if portable_payload else name)
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--zip", required=True, type=Path)
    parser.add_argument("--portable-payload", action="store_true",
                        help="Stage the runtime for build_portable_exe.py, which supplies the user entry")
    parser.add_argument("--frontend", type=Path, default=ROOT / "bin/vocalis_frontend.exe")
    parser.add_argument("--credits", required=True, type=Path, help="Collected licenses and FFmpeg source")
    parser.add_argument("--worker-python", required=True, type=Path, action="append",
                        help="Repeat for compatible Python 3.9 and 3.12 builds")
    runtime = parser.add_mutually_exclusive_group(required=True)
    runtime.add_argument("--python-archive", type=Path, help="Official CPython 3.11.5 amd64 embeddable ZIP")
    runtime.add_argument("--prepared-runtime", action="store_true",
                         help="Reuse a clean native ZIP runtime staged by stage_python(native_zip=True)")
    args = parser.parse_args()
    stage = args.stage.resolve()
    if args.zip.resolve().is_relative_to(stage):
        parser.error("Place the archive outside its staging directory")
    stage.mkdir(parents=True, exist_ok=True)
    allowed = {"runtime"} if args.prepared_runtime else set()
    if {item.name for item in stage.iterdir()} - allowed:
        parser.error("Select an empty staging folder, or one containing only a prepared runtime")
    scratch = stage.parent / "tmp"
    scratch.mkdir(exist_ok=True)
    os.environ.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
    runtime_dir = stage / "runtime"
    if args.python_archive:
        stage_python(ROOT, stage, args.python_archive, native_zip=True)
    elif not runtime_dir.is_dir() or {p.name for p in runtime_dir.iterdir()} != {"python", "python-runtime.json"}:
        parser.error("Prepared native runtime must contain only python/ and python-runtime.json")
    stage_application(runtime_dir, args.worker_python, args.credits)
    powershell = shutil.which("pwsh") or "powershell.exe"
    subprocess.run([powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(ROOT / "scripts/deploy_offline_qt.ps1"), "-PortableRoot",
                    "-Root", str(ROOT), "-Stage", str(stage), "-Frontend", str(args.frontend.resolve())],
                   check=True)
    if not args.portable_payload:
        subprocess.run([powershell, "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(ROOT / "scripts/build_windows_entry.ps1"),
                        "-Output", str(stage / FRONTEND_NAME)], check=True)
    build_zip(stage, args.zip.resolve(), portable_payload=args.portable_payload)
    print(args.zip.resolve(), args.zip.stat().st_size)


if __name__ == "__main__":
    main()
