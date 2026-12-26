"""只读工作流画布投影（project.workspace.canvas）的聚合与降级测试。

覆盖：真实数据聚合、缺数据/坏数据降级、聚合前后项目目录零写入。
"""
from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from voicepack_backend.air_voicepack import save_air_store
from voicepack_backend.project_paths import project_record, speaker_path
from voicepack_backend.storage import read_json, write_json
from voicepack_backend.workspace_canvas import STATIONS, canvas_overview
from voicepack_ui.project_store import ProjectDraft, ProjectStore


def tree_hash(root: Path) -> str:
    """项目目录一致性指纹：相对路径 + 文件字节 + mtime。"""
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file():
            stat = path.stat()
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
            digest.update(str(stat.st_mtime_ns).encode("ascii"))
            digest.update(b"\0")
    return digest.hexdigest()


class WorkspaceCanvasTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="canvas overview ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.store = ProjectStore(self.root / "recent.json")
        self.project = self.store.create_project(ProjectDraft(
            category="air", name="画布聚合验收", parent_dir=self.root / "projects",
            language="zh", speakers=["甲", "乙"], lyrics_mode="later"))
        self.config = self.store.load_project(self.project)
        self.speaker_ids = [row["id"] for row in self.config["speakers"]]

    # 真实数据聚合
    def _seed_dataset(self, speaker_id: str, count: int) -> None:
        dataset = speaker_path(self.project, speaker_id, "raw_dataset")
        dataset.mkdir(parents=True, exist_ok=True)
        for index in range(count):
            (dataset / ("样本%02d.wav" % index)).write_bytes(b"RIFF" + bytes([index]))

    def _seed_annotations(self, speaker_id: str) -> None:
        dataset = speaker_path(self.project, speaker_id, "dataset")
        annotations = dataset / "annotations"
        annotations.mkdir(parents=True, exist_ok=True)
        revision = "r1"
        write_json(annotations / "index.json", {
            "schema_version": 1,
            "project_id": self.config["project_id"],
            "speaker_id": speaker_id,
            "active_revision": revision,
            "revisions": {revision: {
                "revision": revision,
                "stats": {"succeeded": 3, "failed": 0, "pending": 1, "skipped": 0},
            }},
        })

    def _seed_format(self, speaker_id: str) -> None:
        formatted = speaker_path(self.project, speaker_id, "formatted") / "v1" / "dataset-1"
        formatted.mkdir(parents=True, exist_ok=True)
        write_json(formatted / "manifest.json", {"stages": {
            "1a": {"validated": True, "artifacts": ["2-name2text.txt"]},
            "1b": {"validated": False, "artifacts": []},
            "1c": {"validated": False, "artifacts": []},
        }})

    def _seed_production(self, speaker_id: str) -> None:
        items = {}
        order = []
        for index in range(4):
            key = "trigger_%d" % index
            order.append(key)
            items[key] = {
                "trigger_id": key,
                "filename": key + ".wav",
                "language": "zh",
                "text": "台词 %d" % index,
                "ready": True,
                "current_audio": ({"path": "语音/zh/%s/%s.wav" % (speaker_id, key)}
                                  if index == 0 else None),
            }
        save_air_store(self.project, {
            "schema_version": 1,
            "project_id": self.config["project_id"],
            "languages": {"zh": {"order": order, "items": items}},
        })

    def test_aggregates_real_project_data_and_never_writes_project(self):
        speaker = self.speaker_ids[0]
        self._seed_dataset(speaker, 5)
        self._seed_annotations(speaker)
        self._seed_format(speaker)
        self._seed_production(speaker)
        before = tree_hash(self.project)

        overview = canvas_overview(self.project)

        self.assertEqual(tree_hash(self.project), before, "只读聚合不得改动项目任何文件")
        self.assertTrue(overview["available"])
        self.assertEqual(overview["project"]["category"], "air")
        self.assertEqual(len(overview["lanes"]), 2)
        stations = overview["lanes"][0]["stations"]
        self.assertEqual(set(stations), set(STATIONS))
        self.assertEqual(stations["dataset"]["state"], "active")
        self.assertEqual(stations["dataset"]["count"], 5)
        self.assertEqual(stations["asr"]["count"], 3)
        self.assertEqual(stations["asr"]["state"], "active")
        self.assertEqual(stations["format"]["state"], "active")
        self.assertEqual(stations["format"]["count"], 1)
        self.assertEqual(stations["format"]["total"], 3)
        self.assertEqual(stations["production"]["state"], "active")
        self.assertEqual(stations["production"]["count"], 1)
        self.assertEqual(stations["production"]["total"], 4)
        # 第二说话人没有数据集/标注数据：真实 0，不编造；空战台词与成品是
        other = overview["lanes"][1]["stations"]
        self.assertEqual(other["dataset"]["count"], 0)
        self.assertEqual(other["asr"]["state"], "idle")
        self.assertEqual(other["production"]["count"], 1)
        self.assertEqual(other["production"]["total"], 4)

    def test_legacy_air_json_is_read_without_migration(self):
        from voicepack_backend import audio_state_migration
        audio_state_migration.rollback(self.project)
        self._seed_production(self.speaker_ids[0])
        before = tree_hash(self.project)
        production = canvas_overview(self.project)["production"]
        self.assertEqual((production["count"], production["total"]), (1, 4))
        self.assertEqual(tree_hash(self.project), before)

    # 降级
    def test_empty_project_degrades_to_idle_or_unknown_without_error(self):
        overview = canvas_overview(self.project)
        self.assertTrue(overview["available"])
        for lane in overview["lanes"]:
            for key in STATIONS:
                station = lane["stations"][key]
                self.assertIn(station["state"], ("idle", "active", "done", "unknown"))
                self.assertNotEqual(station["state"], "done")
        self.assertEqual(overview["lanes"][0]["stations"]["audit"]["state"], "unknown")
        self.assertEqual(overview["lanes"][0]["stations"]["build"]["state"], "unknown")

    @staticmethod
    def _wav(path):
        import wave
        path.parent.mkdir(exist_ok=True, parents=True)
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, 48000, 0, "NONE", ""))
            f.writeframes(b"\\x11\\x00" * 2400)

    def test_air_formal_and_unassigned_slots_and_scoped_audit(self):
        from voicepack_backend.export_settings import ExportSettingsStore, export_directory, resolve_export_root
        from voicepack_backend.product_context import land_export_header
        self._seed_production(self.speaker_ids[0])
        settings, _ = ExportSettingsStore(self.project).load()
        output = export_directory(self.project, self.config, settings, language="zh", air=True)
        path = output / "trigger_1.wav"
        self._wav(path)
        data = dict(path=str(self.project), category="air", language="zh", project_id=self.config["project_id"],
                    audit=dict(state="ready", alignment_ok=False, ready=1, total=4, signature="audit",
                               root=str(resolve_export_root(self.project, settings))),
                    audit_items=[dict(item_id="trigger_1", status="ready", fingerprint=land_export_header(path))]
                                + [dict(status="missing")] * 3)
        state = canvas_overview(self.project, packaging=data)
        p = state["production"]
        self.assertEqual((p["not_generated"], p["not_exported"], p["exported"]), (2, 1, 1))
        self.assertEqual(state["shared"]["audit"]["state"], "blocked")
        self.assertEqual(state["lanes"][1]["production"]["total"], -1)
        self.assertTrue(canvas_overview(self.project, packaging=dict(data, language="jp"))["shared"]["audit"]["stale"])
        path.unlink()
        updated = canvas_overview(self.project, packaging=data)
        self.assertEqual(updated["production"]["exported"], 0)
        self.assertEqual(updated["shared"]["audit"]["detail"], "stale")

    def test_partial_workflow_update_reuses_authority_and_does_not_read_training(self):
        from unittest.mock import patch
        self._seed_production(self.speaker_ids[0])
        full = canvas_overview(self.project, records=())
        before = tree_hash(self.project)
        with patch("voicepack_backend.workspace_canvas._lane", side_effect=AssertionError), \
             patch("voicepack_backend.workspace_canvas._blockers_training", side_effect=AssertionError) as training:
            view = canvas_overview(self.project, records=(), production_only=True,
                                   on_lanes=lambda *_: self.fail("partial request sent the initial lanes"))
        training.assert_not_called()
        self.assertEqual(view["shared"], full["shared"])
        self.assertEqual(view["production"], full["production"])
        self.assertEqual(view["project"], full["project"])
        self.assertEqual(view["blockers"], [r for r in full["blockers"]
                                            if r["key"] in ("lyrics", "production", "audit")])
        self.assertEqual([lane["id"] for lane in view["lanes"]], self.speaker_ids)
        for lane, original in zip(view["lanes"], full["lanes"]):
            self.assertEqual(lane["production"], original["production"])
            self.assertEqual(lane["stations"], {key: original["stations"][key]
                                                  for key in ("production", "audit", "build")})
            self.assertNotIn("model", lane)
        self.assertEqual(before, tree_hash(self.project))

    def test_land_production_and_previous_delivery_follow_selected_groups(self):
        from voicepack_backend.export_settings import ExportSettingsStore, land_export_path_candidates
        from voicepack_backend.land_voicepack import ensure_land_store
        from voicepack_backend.land_display_groups import display_section
        from voicepack_backend.project_paths import project_descriptor_path
        from voicepack_backend.fmod import LAND_GROUP_BANKS
        project = self.store.create_project(ProjectDraft(
            category="land", name="范围", parent_dir=self.root / "projects",
            language="jp", speakers=["甲"], lyrics_mode="later"))
        config = self.store.load_project(project)
        doc = project_descriptor_path(project)
        store = ensure_land_store(project, config["project_id"])
        crew = [row for row in store["items"].values() if display_section(row) == "crew"]
        settings = ExportSettingsStore(project).load()[0]
        paths = land_export_path_candidates(project, settings, crew[:1], store=store)
        self._wav(next(iter(paths.values()))[0])
        directory = project / "Bank" / "land" / "Desktop"
        directory.mkdir(parents=True)
        files = [directory / (LAND_GROUP_BANKS["crew"] + ext) for ext in (".bank", ".assets.bank")]
        for file in files:
            file.write_bytes(b"bank receipt fixture")
        write_json(project_record(project, "packaging.json"), {
            "schema_version": 1, "revision": 1, "bank_deliveries": {"land": {
                "directory": str(directory), "outputs": list(map(str, files))}}})
        for group in ("crew", "radio"):
            write_json(doc, dict(read_json(doc), land_production_groups=[group]))
            state = canvas_overview(project, records=())
            total = sum(display_section(row) == group for row in store["items"].values())
            self.assertEqual(state["production"]["total"], total)
            self.assertEqual(state["production"]["exported"], int(group == "crew"))
            self.assertEqual(state["shared"]["build"]["historical"], group == "crew")
            self.assertNotEqual(state["shared"]["build"]["state"], "done")

    def test_current_tasks_do_not_follow_speaker_names_or_late_projects(self):
        from voicepack_backend.gsv_task_contract import TaskRequest, TaskKind, TaskStatus
        from voicepack_backend.gsv_task_manager import TaskRecord
        def record(key, speaker_id, path):
            request = TaskRequest(TaskKind(key), self.config["project_id"], path, speaker_id, "v4", {}, {})
            return TaskRecord(key, request, self.root, status=TaskStatus.RUNNING, progress=0.25)
        a, b = self.speaker_ids
        records = [record("gpt_train", a, self.project), record("sovits_train", b, self.project),
                   record("sovits_train", a, self.root), record("dataset_1a", b, self.project)]
        lanes = canvas_overview(self.project, records=records)["lanes"]
        self.assertEqual(lanes[0]["stations"]["gpt"]["progress"], 0.25)
        self.assertEqual(lanes[0]["stations"]["sovits"]["state"], "idle")
        self.assertEqual(lanes[1]["stations"]["sovits"]["state"], "running")
        self.assertEqual(lanes[1]["stations"]["format"]["stages"]["1a"], "running")

    def test_fresh_project_reports_official_range_without_initializing(self):
        from voicepack_backend.air_voicepack import _load_bundled_air_template
        template, _ = _load_bundled_air_template(language=self.config["language"])
        before = tree_hash(self.project)
        first = canvas_overview(self.project, records=())
        production = first["production"]
        self.assertEqual((production["count"], production["total"]), (0, len(template["entries"])))
        self.assertEqual(production["not_generated"], production["total"])
        self.assertEqual(tree_hash(self.project), before)

    def test_preselection_returns_only_changed_speaker_without_old_version_or_shared_stations(self):
        from unittest.mock import patch
        from voicepack_backend.project_paths import project_descriptor_path
        from voicepack_service.project_ops import ProjectOps, ProjectOpsError
        from voicepack_service.training_ops import TrainingOps

        sid, other = self.speaker_ids
        self.config["tts_engine"] = "gpt_sovits"
        for speaker in self.config["speakers"]:
            speaker["model_training_version"] = "v2ProPlus"
        write_json(project_descriptor_path(self.project), self.config)
        base = speaker_path(self.project, sid, "formatted")
        write_json(base / "v2ProPlus" / "dataset-1" / "manifest.json", {
            "dataset_id": "old", "stages": {"1a": {"validated": True}}})
        old, other_before = canvas_overview(self.project)["lanes"]
        self.assertEqual(old["stations"]["format"]["dataset_id"], "old")

        projects = ProjectOps(self.store)
        projects.opened = {"path": self.project, "config": self.config}
        training = TrainingOps(projects)
        payload = {"path": str(self.project), "project_id": self.config["project_id"],
                   "engine": "gpt_sovits", "speaker_id": sid, "expected_version": "v2ProPlus", "version": "v4"}
        options = {"engines": [{"id": "gpt_sovits", "name": "GPT-SoVITS"}], "versions": ["v2ProPlus", "v4"]}
        with patch.object(projects, "tts_options", return_value=options), \
             patch("voicepack_backend.workspace_canvas._production_station", side_effect=AssertionError), \
             patch("voicepack_backend.workspace_canvas._dataset_station", side_effect=AssertionError):
            result = training.project_tts(payload, save=True)
            patch_row = result["canvas_lane"]
            self.assertEqual((patch_row["id"], patch_row["version"]), (sid, "v4"))
            self.assertEqual([s["version"] for s in result["speakers"]], ["v4", "v2ProPlus"])
            self.assertNotIn("dataset_id", patch_row["stations"]["format"])
            self.assertFalse(patch_row["model"]["configured"])
            self.assertFalse(set(patch_row["stations"]) & {"dataset", "production", "audit", "build"})
            with self.assertRaises(ProjectOpsError) as conflict:
                training.project_tts(payload, save=True)
            self.assertEqual(conflict.exception.code, "draft_conflict")
        current, untouched = canvas_overview(self.project)["lanes"]
        self.assertEqual(untouched["id"], other)
        self.assertEqual(untouched, other_before)
        self.assertEqual(current["version"], patch_row["version"])
        self.assertEqual(current["model"], patch_row["model"])
        self.assertEqual(current["stations"], {**old["stations"], **patch_row["stations"]})

    def test_single_station_progress_failure_and_reentry_match(self):
        from voicepack_backend.gsv_task_contract import TaskRequest, TaskKind, TaskStatus
        from voicepack_backend.gsv_task_manager import TaskRecord
        from voicepack_backend.workspace_canvas import task_station_change

        sid = self.speaker_ids[0]
        req = TaskRequest(TaskKind.GPT_TRAIN, self.config["project_id"], self.project, sid, "v4", {}, {})
        record = TaskRecord("train", req, self.root, status=TaskStatus.RUNNING, progress=0.0)
        first = task_station_change(record)
        self.assertEqual((first["key"], first["version"], first["fields"]["progress"]), ("gpt", "v4", 0))
        record.progress = None
        record.message = "正在验证权重"
        self.assertIsNone(task_station_change(record)["fields"]["progress"])
        record.status, record.error = TaskStatus.FAILED, "验证失败"
        fields = task_station_change(record)["fields"]
        self.assertEqual((fields["state"], fields["error"]), ("failed", "验证失败"))
        restored = canvas_overview(self.project, records=[record])["lanes"][0]["stations"]["gpt"]
        self.assertEqual(fields, {key: restored[key] for key in fields})
        record.status, record.error = TaskStatus.SUCCEEDED, ""
        self.assertNotEqual(task_station_change(record)["fields"]["state"], "done")

    def test_annotation_receipt_uses_active_revision_not_reference_asr(self):
        from voicepack_backend.gsv_task_contract import TaskRequest, TaskKind, TaskStatus
        from voicepack_backend.gsv_task_manager import TaskRecord
        from voicepack_backend.workspace_canvas import task_station_change

        sid = self.speaker_ids[0]
        self._seed_annotations(sid)
        req = TaskRequest(TaskKind.ASR, self.config["project_id"], self.project, sid, "v4", {}, {})
        record = TaskRecord("asr", req, self.root, status=TaskStatus.SUCCEEDED)
        fields = task_station_change(record)["fields"]
        self.assertEqual((fields["state"], fields["count"], fields["total"]), ("active", 3, 4))
        req.parameters["purpose"] = "reference"
        self.assertIsNone(task_station_change(record))

    def test_invalid_inputs_never_raise(self):
        self.assertFalse(canvas_overview("")["available"])
        self.assertEqual(canvas_overview("")["blockers"], [])
        self.assertFalse(canvas_overview(self.root / "不存在")["available"])
        broken = self.root / "broken"
        broken.mkdir()
        (broken / "info").mkdir()
        (broken / "info" / "project.json").write_text("{", encoding="utf-8")
        self.assertFalse(canvas_overview(broken)["available"])

    def test_corrupt_sidecars_isolate_single_station(self):
        speaker = self.speaker_ids[0]
        dataset = speaker_path(self.project, speaker, "dataset")
        annotations = dataset / "annotations"
        annotations.mkdir(parents=True, exist_ok=True)
        (annotations / "index.json").write_text("{not json", encoding="utf-8")
        overview = canvas_overview(self.project)
        self.assertTrue(overview["available"])
        stations = overview["lanes"][0]["stations"]
        # 坏标注索引只降级 ASR 站；数据集站仍按真实目录读数。
        self.assertEqual(stations["asr"]["state"], "unknown")
        self.assertEqual(stations["dataset"]["state"], "idle")

    def test_missing_language_partition_is_not_invented(self):
        save_air_store(self.project, {
            "schema_version": 1,
            "project_id": self.config["project_id"],
            "languages": {},
        })
        overview = canvas_overview(self.project)
        production = overview["lanes"][0]["stations"]["production"]
        self.assertEqual(production["state"], "unknown")
        self.assertIsNone(production["total"])

    def test_repeated_reads_are_stable(self):
        speaker = self.speaker_ids[0]
        self._seed_dataset(speaker, 2)
        first = canvas_overview(self.project)
        second = canvas_overview(self.project)
        self.assertEqual(first["lanes"], second["lanes"])
        self.assertTrue(read_json(self.project / "info" / "project.json")["project_id"])

    # 阻塞项（blockers）：只读派生，缺数据不判定
    def _seed_annotations_complete(self, speaker_id: str) -> None:
        dataset = speaker_path(self.project, speaker_id, "dataset")
        annotations = dataset / "annotations"
        annotations.mkdir(parents=True, exist_ok=True)
        revision = "r1"
        write_json(annotations / "index.json", {
            "schema_version": 1,
            "project_id": self.config["project_id"],
            "speaker_id": speaker_id,
            "active_revision": revision,
            "revisions": {revision: {
                "revision": revision,
                "stats": {"succeeded": 4, "failed": 0, "pending": 0, "skipped": 0},
            }},
        })

    def _seed_format_complete(self, speaker_id: str) -> None:
        formatted = speaker_path(self.project, speaker_id, "formatted") / "v1" / "dataset-1"
        formatted.mkdir(parents=True, exist_ok=True)
        write_json(formatted / "manifest.json", {"stages": {
            "1a": {"validated": True},
            "1b": {"validated": True},
            "1c": {"validated": True},
        }})

    def _seed_production_complete(self, speaker_id: str) -> None:
        items = {}
        order = []
        for index in range(4):
            key = "trigger_%d" % index
            order.append(key)
            items[key] = {
                "trigger_id": key,
                "filename": key + ".wav",
                "language": "zh",
                "text": "台词 %d" % index,
                "ready": True,
                "current_audio": {"path": "语音/zh/%s/%s.wav" % (speaker_id, key)},
            }
        save_air_store(self.project, {
            "schema_version": 1,
            "project_id": self.config["project_id"],
            "languages": {"zh": {"order": order, "items": items}},
        })

    def test_blockers_empty_when_all_persisted_records_are_complete(self):
        speaker = self.speaker_ids[0]
        self._seed_dataset(speaker, 2)
        self._seed_annotations_complete(speaker)
        self._seed_format_complete(speaker)
        self._seed_production_complete(speaker)
        self.assertEqual(canvas_overview(self.project)["blockers"], [])

    def test_blockers_derive_real_records_and_never_write_project(self):
        speaker = self.speaker_ids[0]
        self._seed_dataset(speaker, 5)
        self._seed_annotations(speaker)   # 1 条未完成
        self._seed_format(speaker)        # 1 / 3 阶段已验证
        self._seed_production(speaker)    # 4 个槽位只生成 1 个
        before = tree_hash(self.project)
        overview = canvas_overview(self.project)
        self.assertEqual(tree_hash(self.project), before, "阻塞派生不得写项目")
        blockers = overview["blockers"]
        by_key = {row["key"]: row for row in blockers}
        self.assertEqual(set(by_key), {"asr", "format", "production"})
        for row in blockers:
            self.assertEqual(set(row), {"key", "stage", "action", "severity", "params"})
            self.assertIn(row["severity"], ("warn", "error"))
            self.assertTrue(row["stage"])
            self.assertTrue(row["action"])
            self.assertIsInstance(row["params"], dict)
        self.assertEqual(by_key["asr"]["params"], {"count": 1})
        self.assertEqual(by_key["format"]["params"], {"done": 1, "total": 3})
        self.assertEqual(by_key["production"]["params"], {"missing": 3, "total": 4})
        self.assertEqual([row["key"] for row in blockers], ["asr", "format", "production"])

    def test_blockers_failure_record_becomes_an_error_entry(self):
        speaker = self.speaker_ids[0]
        task = speaker_path(self.project, speaker, "tasks") / "task-1"
        task.mkdir(parents=True, exist_ok=True)
        write_json(task / "state.json", {"status": "failed", "error": "CUDA out of memory"})
        blockers = canvas_overview(self.project)["blockers"]
        self.assertEqual(blockers[0]["key"], "training")
        self.assertEqual(blockers[0]["severity"], "error")
        self.assertEqual(blockers[0]["params"], {"reason": "CUDA out of memory"})

    def test_blockers_corrupt_records_degrade_without_raising(self):
        speaker = self.speaker_ids[0]
        task = speaker_path(self.project, speaker, "tasks") / "task-1"
        task.mkdir(parents=True, exist_ok=True)
        (task / "state.json").write_text("{not json", encoding="utf-8")
        overview = canvas_overview(self.project)
        self.assertTrue(overview["available"])
        self.assertIsInstance(overview["blockers"], list)


if __name__ == "__main__":
    unittest.main()
