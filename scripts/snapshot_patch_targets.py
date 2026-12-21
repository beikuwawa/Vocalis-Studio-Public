"""Developer-only, read-only FMOD baseline capture. Never installs or selects a default."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from voicepack_backend.patch_index import read_targets, _has_kill_event


def main():
    parser = argparse.ArgumentParser(description="核对所选 FMOD 工程的语音包目标，导出可审查的快照。")
    parser.add_argument("project", type=Path)
    parser.add_argument("--source", required=True, help="官方来源和修订标识")
    parser.add_argument("--category", choices=["air", "land"], required=True)
    parser.add_argument("--group", choices=["crew", "radio"], action="append", default=[])
    parser.add_argument("--language", choices=["zh", "jp", "en"], default="jp")
    parser.add_argument("--against", type=Path, help="上次同范围快照")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    project = args.project.resolve(strict=True)
    if not args.source.strip() or args.output.suffix.lower() != ".json" or args.output.resolve().is_relative_to(project.parent):
        parser.error("请填写准确的来源，并把快照写在 FMOD 工程外部的新 JSON 文件。")
    groups = sorted(set(args.group or ["crew", "radio"])) if args.category == "land" else []
    scope = dict(category=args.category, groups=groups, language=args.language if not groups else "")
    rows, _, eagle, version = read_targets(project, args.category, args.language, groups)
    fields = ("name", "category", "event_ids", "engine_assets", "runtime_only", "build_blocked", "reason", "target")
    targets = {r["id"]: {k: r[k] for k in fields if k in r} for r in rows}
    snapshot = dict(source=args.source, project=project.name, version=version, scope=scope,
                    optional_kill=bool(eagle and _has_kill_event(project)), targets=targets)
    if args.against:
        previous = json.loads(args.against.read_text(encoding="utf-8"))
        if scope != previous["scope"]:
            parser.error("待比较的快照范围不一致。")
        old = previous["targets"]
        snapshot["diff"] = dict(previous=previous["source"], added=sorted(targets.keys()-old.keys()),
                                removed=sorted(old.keys()-targets.keys()),
                                changed=sorted(k for k in targets.keys() & old.keys() if targets[k] != old[k]),
                                kill_changed=snapshot["optional_kill"] != previous["optional_kill"])
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(snapshot, stream, sort_keys=True, indent=2, ensure_ascii=False)
        stream.write("\n")


if __name__ == "__main__":
    main()
