"""Build the audited two-model portable component without changing tool/gsv.

Run prepare first, review the plan and licenses, then build the frozen inputs.
The existing package writer hashes the source stream and the exact final ZIP.
"""
import argparse
import copy
import csv
import json
from pathlib import Path
import sys
import time
import zipfile

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from voicepack_backend.gsv_profile import OFFLINE_BASELINE, OFFLINE_PROFILE_ID, OFFLINE_VERSIONS
from voicepack_backend.storage import file_hash, object_hash, read_json, write_json
from voicepack_backend.tool_packages import build_development_package

OUTPUT = APP / "verification/offline_release_20261114"
RUNTIME_SOURCE = "unified-py312-cu128-v1"
RUNTIME_PORTABLE = "py312-cu128-test1"
RUNTIME_EXCLUDED = (
    "resources/copy_receipt.json",
    "runtime/Lib/site-packages/faster_whisper-1.1.1.dist-info/direct_url.json",
)
RUNTIME_EXCLUDED_DISTRIBUTIONS = (
    "kaldiio-2.18.0.dist-info", "pytorch_wpe-0.0.1.dist-info", "funasr-1.0.27.dist-info",
)
MODEL_FILES = (
    "GPT_SoVITS/pretrained_models/s1v3.ckpt",
    "GPT_SoVITS/pretrained_models/v2Pro/s2Gv2ProPlus.pth",
    "GPT_SoVITS/pretrained_models/v2Pro/s2Dv2ProPlus.pth",
    "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/s2Gv4.pth",
    "GPT_SoVITS/pretrained_models/gsv-v4-pretrained/vocoder.pth",
    "GPT_SoVITS/pretrained_models/sv/pretrained_eres2netv2w24s4ep4.ckpt",
    "GPT_SoVITS/pretrained_models/fast_langdetect/lid.176.bin",
    "tools/AP_BWE_main/24kto48k/g_24kto48k.zip",
)
RESOURCE_DIRS = (
    "GPT_SoVITS/pretrained_models/chinese-hubert-base",
    "GPT_SoVITS/pretrained_models/chinese-roberta-wwm-ext-large",
    "GPT_SoVITS/text/G2PWModel",
    "tools/asr/models/faster-whisper-large-v3",
    "retained_licenses",
)


def prepare():
    generated = OUTPUT / "gsv_generated"
    generated.mkdir(parents=True, exist_ok=True)
    source = APP / "tool/gsv"
    baseline = read_json(APP / "voicepack_backend/source_baseline_core_legacy_original.json")
    baseline["profile_id"] = OFFLINE_PROFILE_ID
    baseline["retained_versions"] = list(OFFLINE_VERSIONS)
    baseline_path = APP / "voicepack_backend" / OFFLINE_BASELINE
    write_json(baseline_path, baseline)
    receipt = {
        "schema_version": 1, "profile_id": OFFLINE_PROFILE_ID, "kind": "legacy",
        "retained_versions": list(OFFLINE_VERSIONS),
        "upstream_baseline": baseline["upstream_baseline"],
        "upstream_fingerprint": baseline["upstream_fingerprint"],
        "source_fingerprint": object_hash(baseline["files"]),
        "baseline_sha256": file_hash(baseline_path),
        "removed_source_paths": baseline["removed_source_files"],
    }
    write_json(generated / "gsv_profile.json", receipt)
    runtime_root = source / "runtimes" / RUNTIME_SOURCE
    runtime = read_json(runtime_root / "profile.json", limit=32 * 1024 ** 2)
    identity = copy.deepcopy(runtime["identity"])
    identity.update(profile_id=RUNTIME_PORTABLE, source_profile=OFFLINE_PROFILE_ID,
                    validated_models=list(OFFLINE_VERSIONS))
    for name in RUNTIME_EXCLUDED:
        del identity["files"][name]
    omitted = []
    site_packages = runtime_root / "runtime/Lib/site-packages"
    for distribution in RUNTIME_EXCLUDED_DISTRIBUTIONS:
        with (site_packages / distribution / "RECORD").open(encoding="utf-8", newline="") as handle:
            for record in csv.reader(handle):
                name = (site_packages / record[0]).resolve().relative_to(runtime_root.resolve()).as_posix()
                if name in identity["files"]:
                    del identity["files"][name]
                    omitted.append(name)
    fingerprint = object_hash(identity)
    write_json(generated / "profile.json", {
        "identity": identity,
        "projection": {"parent_profile": RUNTIME_SOURCE,
                       "parent_fingerprint": object_hash(runtime["identity"]),
                       "excluded_non_execution_metadata": list(RUNTIME_EXCLUDED),
                       "excluded_license_restricted_dependencies": ["kaldiio 2.18.0", "pytorch_wpe 0.0.1"],
                       "unavailable_asr_engine": "FunASR requires kaldiio; only Faster-Whisper is included in this test package.",
                       "runtime_binaries_changed": False},
    })
    runtime_baseline_path = APP / "voicepack_backend/runtime_profile_baseline.json"
    runtime_baseline = read_json(runtime_baseline_path)
    runtime_baseline["profiles"].pop("unified-py312-cu128-portable-v1", None)
    runtime_baseline["profiles"][RUNTIME_PORTABLE] = {
        "fingerprint": fingerprint, "file_count": len(identity["files"]),
        "python": identity["python"], "torch": identity["torch"],
    }
    write_json(runtime_baseline_path, runtime_baseline)
    write_json(generated / "runtime_selection.json", {
        "schema_version": 1, "profile_id": RUNTIME_PORTABLE,
        "path": "runtimes/" + RUNTIME_PORTABLE, "fingerprint": fingerprint,
    })
    paths, expected = {}, {}
    for relative, sha in baseline["files"].items():
        target = "gsv/" + relative
        paths[target] = "tool/gsv/" + relative
        expected[target] = {"size": (source / relative).stat().st_size, "sha256": sha}
    for relative, row in identity["files"].items():
        target = "gsv/runtimes/" + RUNTIME_PORTABLE + "/" + relative
        paths[target] = "tool/gsv/runtimes/" + RUNTIME_SOURCE + "/" + relative
        expected[target] = row
    for name in MODEL_FILES:
        paths["gsv/" + name] = "tool/gsv/" + name
    # These are upstream resource trees, never user project/model directories.
    for directory in RESOURCE_DIRS:
        for path in (source / directory).rglob("*"):
            if not path.is_file() or path.suffix == ".pyc" or "__pycache__" in path.parts:
                continue
            if path.name in ("record.log", ".DS_Store", ".mdl", ".msc", ".gitignore"):
                continue
            relative = path.relative_to(source).as_posix()
            paths["gsv/" + relative] = path.relative_to(APP).as_posix()
    for name in ("LICENSE", "requirements.txt", "tools/asr/config.py",
                 "tools/asr/fasterwhisper_asr.py"):
        paths["gsv/" + name] = "tool/gsv/" + name
    paths["adapter/worker.py"] = "voicepack_backend/worker.py"
    for target, name in (("gsv/gsv_profile.json", "gsv_profile.json"),
                         ("gsv/runtime_selection.json", "runtime_selection.json"),
                         ("gsv/runtimes/" + RUNTIME_PORTABLE + "/profile.json", "profile.json")):
        paths[target] = (generated / name).relative_to(APP).as_posix()
    licenses = ["gsv/LICENSE"]
    license_root = OUTPUT / "licenses/gsv"
    if license_root.is_dir():
        for path in sorted(license_root.rglob("*")):
            if path.is_file():
                target = "licenses/" + path.relative_to(license_root).as_posix()
                paths[target] = path.relative_to(APP).as_posix()
                licenses.append(target)
    missing = [name for name in paths.values() if not (APP / name).is_file()]
    if missing:
        raise ValueError("Missing audited input files: " + ", ".join(missing))
    manifest = {
        "schema_version": 1, "tool_id": "vocalis.gsv", "version": "20261114.1",
        "name": "GSV v2ProPlus + v4 · Python 3.12 / CUDA 12.8",
        "description": "Offline test component; v2ProPlus and v4 share one Python 3.12.10 / PyTorch 2.7.1+cu128 runtime. Faster-Whisper ASR included. FunASR is unavailable because its dependency is not redistributable. Other GSV versions are not included.",
        "protocol": {"task": 1, "session": 1},
        "capabilities": ["inference", "asr", "dataset_1a", "dataset_1b", "dataset_1c", "dataset_all", "sovits_train", "gpt_train"],
        "platform": {"os": ["Windows"], "arch": ["AMD64", "x86_64"]},
        "hardware": {"cpu": True, "cuda": True, "precisions": ["float32", "float16", "bfloat16"]},
        "runtime": {"python": "gsv/runtimes/" + RUNTIME_PORTABLE + "/runtime/python.exe", "python_version": "3.12.10"},
        "entry": {"path": "adapter/worker.py", "mode": "json-stdio"},
        "host_binding": {"adapter": "vocalis.gsv.v1", "gsv_root": "gsv", "versions": list(OFFLINE_VERSIONS),
                         "asr_engines": ["faster_whisper"]},
        "licenses": licenses,
    }
    plan = {"schema_version": 1, "manifest": manifest, "source_paths": paths,
            "expected_files": expected, "file_count": len(paths),
            "unpacked_bytes": sum((APP / value).stat().st_size for value in paths.values()),
            "excluded": ["V5 bundles/weights", "CPUFast bundle", "historical runtime", "user projects/audio/weights/logs", "FunASR and dedicated models; NTT restricted dependencies"] + list(RUNTIME_EXCLUDED),
            "excluded_runtime_files": omitted}
    write_json(OUTPUT / "gsv_package_plan.json", plan)
    print(json.dumps({key: plan[key] for key in ("file_count", "unpacked_bytes", "excluded")}, ensure_ascii=False), flush=True)


def build():
    plan = read_json(OUTPUT / "gsv_package_plan.json", limit=48 * 1024 ** 2)
    approval = OUTPUT / "licenses/gsv_license_approval.json"
    audited = read_json(approval)
    if audited.get("approved") is not True:
        raise ValueError("GSV resource license audit is not approved: " + str(approval))
    archive = OUTPUT / "Vocalis-GSV-v2ProPlus-v4-Windows-x64.zip"
    start, last = time.monotonic(), [0]

    def progress(event):
        now = time.monotonic()
        if now - last[0] >= 5 or event.get("current") == event.get("total"):
            print(json.dumps({"elapsed_s": round(now - start, 2), **event}, ensure_ascii=False), flush=True)
            last[0] = now

    report = build_development_package(APP, archive, manifest=plan["manifest"],
        files=sorted(plan["source_paths"]), source_paths=plan["source_paths"],
        expected_files=plan["expected_files"], compression=zipfile.ZIP_DEFLATED,
        compresslevel=1, progress=progress)
    with zipfile.ZipFile(archive) as handle:
        unpacked_bytes = sum(entry.file_size for entry in handle.infolist())
        manifest_bytes = handle.getinfo("vocalis_tool.json").file_size
    trust = {"schema_version": 1, "packages": [{
        "tool_id": report["manifest"]["tool_id"], "version": report["manifest"]["version"],
        "archive_sha256": report["archive_sha256"], "manifest_sha256": report["manifest_sha256"],
        "publisher": "Vocalis Studio local offline test build",
        "source": "User-authorized local audited component build 2026-11-14",
    }]}
    write_json(OUTPUT / "tool_trust.json", trust)
    write_json(OUTPUT / "gsv_build_result.json", {
        "archive": str(archive), "archive_bytes": archive.stat().st_size,
        "unpacked_bytes": unpacked_bytes, "payload_bytes": plan["unpacked_bytes"],
        "manifest_bytes": manifest_bytes, "files": plan["file_count"],
        "files_with_manifest": plan["file_count"] + 1,
        "archive_sha256": report["archive_sha256"], "manifest_sha256": report["manifest_sha256"],
        "elapsed_seconds": time.monotonic() - start,
        "source_reads": "One stream per file; SHA accumulated while writing ZIP; fixed baselines compared in the same pass.",
        "archive_reads": "One final archive digest through existing inspect_package; decompression occurs only during install.",
        "deployment_verified": False,
    })
    print(str(archive), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "build"))
    args = parser.parse_args()
    prepare() if args.action == "prepare" else build()
