"""Wrap a frozen portable application ZIP in a self-contained Windows launcher."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import zipfile


GUIDE_NAME = "Vocalis Studio 使用说明.html"
MANIFEST = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <assemblyIdentity version="1.0.0.0" name="VocalisStudio.PortableLauncher"/>
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3"><security><requestedPrivileges>
    <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
  </requestedPrivileges></security></trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1"><application>
    <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
  </application></compatibility>
  <application xmlns="urn:schemas-microsoft-com:asm.v3"><windowsSettings>
    <dpiAware xmlns="http://schemas.microsoft.com/SMI/2005/WindowsSettings">true/pm</dpiAware>
    <dpiAwareness xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">PerMonitorV2</dpiAwareness>
    <longPathAware xmlns="http://schemas.microsoft.com/SMI/2016/WindowsSettings">true</longPathAware>
  </windowsSettings></application>
</assembly>
"""


def inventory(archive, identity):
    """Record only the released runtime's names and sizes, never an installed tree."""
    if not identity.get("native_runtime"):
        raise ValueError("Only the Windows native runtime is eligible for replacement")
    files = {}
    prefix = "VocalisStudio/runtime/"
    with zipfile.ZipFile(archive) as package:
        for info in package.infolist():
            relative = info.filename.removeprefix(prefix)
            if (not info.filename.startswith(prefix) or info.is_dir()
                    or "\\" in relative or ":" in relative or any(
                        not part or part.rstrip(". ") != part or part.lower() in
                        {"user_data", "project.json", ".git"} for part in relative.split("/"))):
                raise ValueError("Not a program file: " + info.filename)
            files[relative] = info.file_size
    if len({x.casefold() for x in files}) != len(package.infolist()) or not {
        "vocalis_frontend.exe", "python/python.exe"
    }.issubset(files):
        raise ValueError("Incomplete or conflicting Windows runtime inventory")
    return dict(identity=identity, files=files)


def previous_build(marker, archive):
    identity = json.loads(marker.read_text(encoding="utf-8-sig"))
    with archive.open("rb") as stream:
        if (identity["payload_bytes"] != archive.stat().st_size
                or identity["payload_sha256"] != hashlib.file_digest(stream, "sha256").hexdigest()):
            raise ValueError("Previous package does not match the archived release identity")
    return inventory(archive, identity)


def verify_release_documents(package: zipfile.ZipFile, root: Path) -> None:
    """Only the new payload must match the release source, never a previous build."""
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", GUIDE_NAME):
        original = root / "docs" / name if name == GUIDE_NAME else root / name
        if not original.is_file():
            raise ValueError(f"Missing release document: {name}")
        text = original.read_bytes()
        if not text.decode("utf-8-sig").strip():
            raise ValueError(f"Empty release document: {name}")
        path = f"VocalisStudio/runtime/{name}"
        if path not in package.NameToInfo or package.read(path) != text:
            raise ValueError(f"Release document missing or changed in payload: {name}")

    prefix = "VocalisStudio/runtime/"
    tool = "tool/ffmpeg/"
    if not any(path.startswith(prefix + tool) for path in package.NameToInfo):
        return
    for name in ("Runtime-Sources.md", "Runtime-Sources.sha256.tsv", "Runtime-Inventory.txt",
                 "RUNTIME-NOTICES.md", "ffmpeg-build/BUILD.md", "ffmpeg-build/prepare.ps1",
                 "ffmpeg-build/localized.sed", "ffmpeg-build/rebuild.cmd", "ffmpeg-build/FFmpeg-LICENSE.md",
                 "ffmpeg-build/COPYING.LGPLv2.1", "ffmpeg-build/zlib-LICENSE.txt"):
        item = package.NameToInfo.get(prefix + "licenses/" + name)
        if not item or not item.file_size:
            raise ValueError("Missing runtime release material: " + name)
    manifest = json.loads(package.read(prefix + tool + "component_manifest.json"))
    if (manifest.get("component") != "export_ffmpeg" or manifest.get("version") != "9.0.2"
            or [lib["name"] for lib in manifest.get("static_external_libraries", [])] != ["zlib"]):
        raise ValueError("Unexpected FFmpeg build or dependencies")
    zlib = manifest["static_external_libraries"][0]
    checks = {tool + name: manifest["files"][name]["sha256"]
              for name in ("ffmpeg.exe", "ffprobe.exe", "README.txt", "LICENSE.txt")}
    checks["licenses/FFmpeg-946fcce07b.tar.gz"] = manifest["source_archive_sha256"]
    checks["licenses/ffmpeg-build/zlib-1.4.tar.gz"] = zlib["sha256"]
    for name, digest in checks.items():
        with package.open(prefix + name) as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("FFmpeg release material mismatch: " + name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-zip", type=Path, required=True)
    parser.add_argument("--archive-report", type=Path, help="Existing frozen ZIP build record, when available")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--build-id", help="Build identity; defaults to build-info.json build_id")
    parser.add_argument("--build-number", type=int, required=True, help="Increasing test channel build number")
    parser.add_argument("--icon", type=Path)
    parser.add_argument("--upgrade-from", type=Path, action="append", default=[],
                        help="Trusted managed.json from a previous build")
    parser.add_argument("--legacy-build", type=Path, nargs=2, action="append", default=[],
                        metavar=("IDENTITY", "ZIP"), help="Trusted pre-update release identity and original ZIP")
    args = parser.parse_args()
    if not (0 < args.build_number <= 9007199254740991):
        parser.error("Invalid build number")
    archive = args.app_zip.resolve(strict=True)
    output = args.output.resolve()
    if output.exists():
        raise FileExistsError("Refusing to replace an existing executable: " + str(output))
    source = Path(__file__).resolve().parent / "portable_exe" / "Launcher.cs"
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    with archive.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if args.archive_report:
        report = json.loads(args.archive_report.read_text(encoding="utf-8"))
        if digest != report["sha256"] or archive.stat().st_size != report["archive_bytes"]:
            raise ValueError("The frozen application ZIP no longer matches its build record")
    with zipfile.ZipFile(archive) as package:
        native_runtime = "VocalisStudio/runtime/vocalis_frontend.exe" in package.namelist()
        unpacked_bytes = sum(entry.file_size for entry in package.infolist())
        if native_runtime:
            package.getinfo("VocalisStudio/runtime/python/python.exe")
            verify_release_documents(package, Path(__file__).resolve().parents[1])
            guide = package.read("VocalisStudio/runtime/" + GUIDE_NAME)
            attachment = output.with_name(GUIDE_NAME)
            if attachment.exists() and attachment.read_bytes() != guide:
                raise FileExistsError("Use a clean release directory for the guide: " + str(attachment))
            app_identity = {}
        else:
            if not args.archive_report:
                parser.error("Legacy application ZIPs require --archive-report")
            app_identity = json.loads(package.read("VocalisStudio/build-info.json"))
    build_id = args.build_id if args.build_id is not None else app_identity.get("build_id")
    if not isinstance(build_id, str) or not build_id.strip():
        parser.error("--build-id is required when build-info.json has no build_id")
    output.parent.mkdir(parents=True, exist_ok=True)
    build_dir = output.parent / (output.stem + "-build")
    build_dir.mkdir(exist_ok=False)
    identity_path = build_dir / "identity.json"
    identity = dict(build=build_id, payload_sha256=digest, payload_bytes=archive.stat().st_size,
                    native_runtime=native_runtime, number=args.build_number, unpacked=unpacked_bytes)
    this_build = inventory(archive, identity)
    (build_dir / "managed.json").write_text(json.dumps(this_build), encoding="utf-8")
    previous = [previous_build(*pair) for pair in args.legacy_build]
    previous.extend(json.loads(p.read_text(encoding="utf-8")) for p in args.upgrade_from)
    if any(x["identity"].get("number", 0) >= args.build_number for x in previous):
        parser.error("A previous release must have a lower build number")
    inventory_path = build_dir / "previous.json"
    inventory_path.write_text(json.dumps(previous, separators=(",", ":")), encoding="utf-8")
    identity_path.write_text(json.dumps(identity), encoding="utf-8")
    manifest_path = build_dir / "launcher.manifest"
    manifest_path.write_text(MANIFEST, encoding="utf-8")
    command = [str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
               "/utf8output", "/out:" + str(output), "/win32manifest:" + str(manifest_path),
               "/reference:System.Windows.Forms.dll", "/reference:System.Drawing.dll",
               "/reference:System.IO.Compression.dll", "/reference:System.IO.Compression.FileSystem.dll",
               "/reference:System.Web.Extensions.dll",
               "/resource:" + str(archive) + ",Vocalis.Application.zip",
               "/resource:" + str(identity_path) + ",Vocalis.Identity.json",
               "/resource:" + str(inventory_path) + ",Vocalis.Previous.json",
               str(source), str(source.with_name("Updates.cs"))]
    if args.icon:
        command.insert(1, "/win32icon:" + str(args.icon.resolve(strict=True)))
    result = subprocess.run(command, text=True, encoding="utf-8", errors="replace",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    (build_dir / "compile.log").write_text(result.stdout, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(result.stdout)
    with output.open("rb") as stream:
        executable_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    result_report = {
        "build_id": build_id, "build_number": args.build_number,
        "executable": output.name, "bytes": output.stat().st_size,
        "sha256": executable_sha, "embedded_archive_sha256": digest,
        "unpacked_application_bytes": unpacked_bytes,
        "launch": "Run beside VocalisStudio to update, or explicitly confirm a new installation",
        "launcher_source_sha256": hashlib.sha256(source.read_bytes() + source.with_name("Updates.cs").read_bytes()).hexdigest(),
        "build_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "platform": "Windows 10/11 x64 (.NET Framework supplied by Windows)",
    }
    if app_identity:
        result_report.update(frontend_sha256=app_identity["frontend_sha256"], git_head=app_identity["git_head"],
                             includes_uncommitted_source=app_identity["working_tree_includes_uncommitted_changes"])
    if native_runtime and not attachment.exists():
        with attachment.open("xb") as stream:
            stream.write(guide)
    output.with_suffix(".json").write_text(json.dumps(result_report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result_report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
