"""Stage the native Windows app with a relocatable CPython runtime.

The C++ Release EXE and exact offline-component trust index are explicit inputs;
this script never deploys into bin/ or reads user_data/.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
from pathlib import Path
import shutil
import struct
import zipfile


PYTHON_URL = "https://www.python.org/ftp/python/3.11.5/python-3.11.5-embed-amd64.zip"
PYSIDE_MODULES = (
    "QtCore", "QtGui", "QtWidgets", "QtNetwork", "QtPrintSupport",
    "QtMultimedia", "QtMultimediaWidgets", "QtWebChannel", "QtWebEngineCore",
    "QtWebEngineWidgets", "QtQml", "QtQuick", "QtOpenGL", "QtOpenGLWidgets",
)
SOURCE_SUFFIXES = {".py", ".json", ".html", ".css", ".js", ".svg", ".png",
                   ".ttf", ".txt", ".md", ".xlsx", ".ini", ".qss"}
DEVELOPMENT_REPORTS = {"voicepack_backend/runtime_validation.json",
                       "voicepack_backend/base_gate_validation.json",
                       "voicepack_backend/base_model_validation.json"}


def copy_file(source: Path, target: Path):
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def pe_dependencies(path: Path):
    """Read import tables for app-local DLL closure; Windows system DLLs stay external."""
    data = path.read_bytes()
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    sections_count = struct.unpack_from("<H", data, pe + 6)[0]
    optional_size = struct.unpack_from("<H", data, pe + 20)[0]
    optional = pe + 24
    directory = optional + (112 if struct.unpack_from("<H", data, optional)[0] == 0x20B else 96)
    sections = []
    for index in range(sections_count):
        entry = optional + optional_size + index * 40
        size, address, raw_size, raw = struct.unpack_from("<IIII", data, entry + 8)
        sections.append((address, max(size, raw_size), raw))

    def offset(rva):
        for address, size, raw in sections:
            if address <= rva < address + size:
                return raw + rva - address
        raise ValueError("Invalid PE import RVA in " + str(path))

    imports = set()
    for directory_index, width, name_offset in ((1, 20, 12), (13, 32, 4)):
        rva, size = struct.unpack_from("<II", data, directory + directory_index * 8)
        if not rva:
            continue
        cursor = offset(rva)
        while any(data[cursor:cursor + width]):
            name_rva = struct.unpack_from("<I", data, cursor + name_offset)[0]
            name_start = offset(name_rva)
            imports.add(data[name_start:data.index(b"\0", name_start)].decode("ascii"))
            cursor += width
    return imports


def stage_python(root: Path, stage: Path, archive: Path, *, native_zip: bool = False):
    runtime = stage / "runtime/python"
    runtime.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as package:
        package.extractall(runtime)
    # _pth prevents the embedded interpreter from importing the developer's
    # PYTHONPATH/site packages; the app root is relative to this interpreter.
    module_path = ".." if native_zip else "..\\.."
    (runtime / "python311._pth").write_text(
        f"python311.zip\n.\nLib\\site-packages\n{module_path}\n", encoding="utf-8")
    installed = root / ".venv/Lib/site-packages"
    packages = runtime / "Lib/site-packages"
    pyside = installed / "PySide6"
    target = packages / "PySide6"
    for path in pyside.glob("*.py"):
        copy_file(path, target / path.name)
    # Native QML lives in its own process. These are the bindings actually
    # imported by the IPC service and its helpers (including deferred imports).
    bindings = ("QtCore", "QtGui", "QtWidgets", "QtNetwork", "QtMultimedia") if native_zip else PYSIDE_MODULES
    for module in bindings:
        for suffix in ((".pyd",) if native_zip else (".pyd", ".pyi")):
            copy_file(pyside / (module + suffix), target / (module + suffix))
    for folder in (("support",) if native_zip else ("support", "resources")):
        ignored = ("__pycache__", "*.pyc", "*.pyi", "generate_pyi.py") if native_zip else ("__pycache__", "*.pyc")
        shutil.copytree(pyside / folder, target / folder, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*ignored))
    for folder in ("imageformats", "iconengines", "platforms", "styles", "multimedia", "networkinformation", "tls"):
        source = pyside / "plugins" / folder
        if source.is_dir():
            shutil.copytree(source, target / "plugins" / folder, dirs_exist_ok=True)
    translations = pyside / "translations"
    for path in translations.rglob("*"):
        if path.is_file() and (path.name.endswith(("_zh_CN.qm", "_ja.qm"))
                              or path.name in ("en-US.pak", "en-GB.pak", "zh-CN.pak", "ja.pak")):
            copy_file(path, target / "translations" / path.relative_to(translations))
    if not native_zip:
        copy_file(pyside / "QtWebEngineProcess.exe", target / "QtWebEngineProcess.exe")
    for name in ("shiboken6", "PySide6-6.7.3.dist-info", "PySide6_Essentials-6.7.3.dist-info",
                 "PySide6_Addons-6.7.3.dist-info", "shiboken6-6.7.3.dist-info"):
        ignored = ("__pycache__", "*.pyc", "include")
        if native_zip:
            ignored += ("*.pyi", "*.lib")
        shutil.copytree(installed / name, packages / name, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(*ignored))
    dlls = {path.name.casefold(): path for path in pyside.glob("*.dll")}
    pending = list(target.rglob("*.pyd")) + list(target.rglob("*.dll")) + list(target.glob("*.exe"))
    scanned = set()
    while pending:
        path = pending.pop()
        if path in scanned:
            continue
        scanned.add(path)
        for name in pe_dependencies(path):
            source = dlls.get(name.casefold())
            if source is not None:
                destination = target / source.name
                if not destination.exists():
                    copy_file(source, destination)
                    pending.append(destination)
    copy_file(pyside / "opengl32sw.dll", target / "opengl32sw.dll")
    (target / "qt.conf").write_text("[Paths]\nPrefix=.\n", encoding="utf-8")
    # The service reads local TensorBoard events without the GSV interpreter.
    # Include the reader's installed dependency closure and license metadata.
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name
    distributions = {canonicalize_name(item.metadata["Name"]): item
                     for item in importlib.metadata.distributions(path=[str(installed)])}
    required = ["tensorboard"]
    reader_versions = {}
    while required:
        name = canonicalize_name(required.pop())
        if name in reader_versions:
            continue
        distribution = distributions[name]
        reader_versions[name] = distribution.version
        for dependency in distribution.requires or ():
            requirement = Requirement(dependency)
            if requirement.marker is None or requirement.marker.evaluate({"extra": ""}):
                required.append(requirement.name)
        for relative in distribution.files or ():
            if ".." in relative.parts or "__pycache__" in relative.parts or relative.suffix == ".pyc":
                continue
            if native_zip and (set(relative.parts).intersection({"tests", "benchmarks", "include"})
                               or (relative.parts[0] == "setuptools" and relative.suffix == ".exe")
                               or relative.as_posix() == "tensorboard/webfiles.zip"
                               or relative.name.startswith("test_") or relative.name.endswith("_test.py")
                               or relative.suffix in {".pyi", ".lib", ".pdb", ".whl"}):
                continue
            copy_file(distribution.locate_file(relative), packages / relative)
    report = {"python": "3.11.5", "source": PYTHON_URL,
              "source_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
              "pyside6": "6.7.3", "shiboken6": "6.7.3", "python_modules": bindings,
              "tensorboard_reader_dependencies": reader_versions,
              "qt_dlls": sorted(path.name for path in target.glob("Qt6*.dll"))}
    manifest_root = runtime.parent if native_zip else stage
    (manifest_root / "python-runtime.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Portable Python staged", json.dumps(report))


def stage_sources(root: Path, stage: Path, trust: Path | None):
    manifest = {}
    for package in ("voicepack_backend", "voicepack_service", "voicepack_ui"):
        for source in (root / package).rglob("*"):
            if not source.is_file() or "__pycache__" in source.parts:
                continue
            relative = source.relative_to(root)
            if relative.as_posix() in DEVELOPMENT_REPORTS:
                continue
            if source.suffix.lower() not in SOURCE_SUFFIXES:
                raise ValueError("Unclassified application resource: " + str(source))
            copy_file(source, stage / relative)
            manifest[relative.as_posix()] = hashlib.sha256(source.read_bytes()).hexdigest()
    for name in ("main.py", "requirements.txt", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        source = root / name
        if source.is_file():
            copy_file(source, stage / name)
            manifest[name] = hashlib.sha256(source.read_bytes()).hexdigest()
    if trust:
        copy_file(trust, stage / "packaging/tool_trust.json")
    for name in ("ffmpeg.exe", "ffprobe.exe", "LICENSE.txt", "README.txt", "component_manifest.json"):
        copy_file(root / "tool/ffmpeg" / name, stage / "tool/ffmpeg" / name)
    if (root / "tool/licenses/ffmpeg").is_dir():
        shutil.copytree(root / "tool/licenses/ffmpeg", stage / "licenses/ffmpeg", dirs_exist_ok=True)
    (stage / "start.cmd").write_bytes((
        "@echo off\r\nsetlocal DisableDelayedExpansion\r\n"
        'set "PYTHONHOME="\r\nset "PYTHONPATH="\r\nset "PYTHONDONTWRITEBYTECODE=1"\r\n'
        'set "QT_PLUGIN_PATH="\r\nset "QML_IMPORT_PATH="\r\nset "QML2_IMPORT_PATH="\r\n'
        '"%~dp0runtime\\python\\python.exe" -B "%~dp0main.py" %*\r\n'
        'if errorlevel 1 pause\r\n').encode("ascii"))
    (stage / "source-files.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    source_archive = stage / "source/Vocalis-current-source.zip"
    source_archive.parent.mkdir(parents=True, exist_ok=True)
    source_paths = [root / relative for relative in manifest]
    source_paths.extend(path for path in (root / "frontend_cpp").rglob("*")
                        if path.is_file() and "__pycache__" not in path.parts)
    source_paths.extend(root / relative for relative in (
        "scripts/build_offline_app.py", "scripts/deploy_offline_qt.ps1", "docs/native_frontend.md"))
    with zipfile.ZipFile(source_archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        for source in sorted(set(source_paths)):
            package.write(source, source.relative_to(root).as_posix())
    (stage / "source/README.txt").write_text(
        "本目录保留本测试包对应的 Vocalis 当前工作树源码，不包含模型、用户数据或 Qt SDK。\n"
        "C++ Release 使用 Qt 6.7.3 MSVC x64；构建方法见压缩包 docs/native_frontend.md。\n"
        "第三方许可仍分别适用；此处不为 Vocalis 自研代码新增开源许可证。\n",
        encoding="utf-8")
    print("Application sources staged", len(manifest))


def archive_app(stage: Path, destination: Path):
    if (stage / "user_data").exists():
        raise ValueError("Refusing to package a used application stage (user_data exists)")
    if not (stage / "packaging/tool_trust.json").is_file():
        raise ValueError("The final offline component trust index is required")
    identity_path = stage / "build-info.json"
    identity = json.loads(identity_path.read_text(encoding="utf-8"))
    for key, relative in (("source_archive_sha256", "source/Vocalis-current-source.zip"),
                          ("source_manifest_sha256", "source-files.json"),
                          ("component_trust_sha256", "packaging/tool_trust.json")):
        identity[key] = hashlib.sha256((stage / relative).read_bytes()).hexdigest()
    identity_path.write_text(json.dumps(identity, ensure_ascii=False, indent=2), encoding="utf-8")
    destination.parent.mkdir(parents=True, exist_ok=True)
    files = sorted(path for path in stage.rglob("*")
                   if path.is_file() and path.name.casefold() != "qoffscreen.dll")
    logical_bytes = sum(path.stat().st_size for path in files)
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6,
                         allowZip64=True) as package:
        for path in files:
            package.write(path, (Path(stage.name) / path.relative_to(stage)).as_posix())
    with destination.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    report = {"archive": destination.name, "archive_bytes": destination.stat().st_size,
              "unpacked_bytes": logical_bytes, "files": len(files), "sha256": digest}
    destination.with_suffix(".json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("runtime", "sources", "archive"))
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--python-archive", type=Path)
    parser.add_argument("--trust", type=Path)
    parser.add_argument("--zip", type=Path)
    args = parser.parse_args()
    args.root = args.root.resolve()
    args.stage = args.stage.resolve()
    args.stage.mkdir(parents=True, exist_ok=True)
    if args.phase == "runtime":
        stage_python(args.root, args.stage, args.python_archive)
    elif args.phase == "sources":
        stage_sources(args.root, args.stage, args.trust)
    else:
        archive_app(args.stage, args.zip)


if __name__ == "__main__":
    main()
