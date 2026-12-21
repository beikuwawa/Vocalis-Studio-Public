"""Per-target acceptance and owned FMOD mirrors in the update project's all/."""
from contextlib import ExitStack, contextmanager
import json
from functools import cached_property
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import uuid

from . import fmod, patch_publish, product_context
from .export_settings import ExportSettingsStore
from .project_access import project_write_scope
from .storage import file_hash


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS acceptance(
        slot TEXT PRIMARY KEY, rejected TEXT, approved TEXT, outputs TEXT NOT NULL,
        error TEXT NOT NULL, todo INTEGER NOT NULL, observed TEXT, converted INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS acceptance_todo ON acceptance(todo,slot)")


def _path(project, name):
    relative = fmod._asset_relative(name)
    if relative.parts[0] != "Assets" or relative.suffix.lower() != ".wav":
        raise ValueError("工程未提供可交付的 WAV 相对路径：" + name)
    path = project / "all" / relative
    fmod._plain_directory_chain(path)
    return path


def _stamp(path):
    return list(product_context.file_identity(path.stat()))


def _take_back(path, identity):
    if path.exists() and _stamp(path) == identity:
        path.unlink()


class Batch:
    """Stage once per slot. Undo file moves if a write or the SQLite commit fails."""
    def __init__(self, db, folder, settings, cancelled, scratch, rollback):
        self.db, self.settings = db, settings
        self.work = folder / settings["name"]
        self.scratch, self.rollback, self.cancelled = scratch, rollback, cancelled
        self.warnings = []
        self.changed = False
        self.tracks = {}
        self.published_rows = ()

    @cached_property
    def export(self):
        return ExportSettingsStore(self.work).load()[0]

    @cached_property
    def placeholder(self):
        return Path(patch_publish._placeholder(self.work, self.export))

    def _track_delivery(self, row):
        item, track = self.tracks[row["id"]]
        return patch_publish.audio_tracks.render_track_delivery(
            self.work, item, track, self.export, None, work_directory=self.scratch,
            cancelled=self.cancelled, direct_track_export=True)

    def _source(self, row):
        if row.get("track_path"):
            return Path(self._track_delivery(row)["path"])
        if row["status"] == "silence":
            return self.placeholder
        return patch_publish._source(Path(self.settings["audioDir"]), row)

    @cached_property
    def _silence_hash(self):
        return file_hash(self.placeholder)

    @cached_property
    def _published_paths(self):
        if not self.published_rows:
            return {}
        return patch_publish._routes(self.work, self.settings["category"], self.settings["language"],
                                     self.export, self.published_rows)

    def _reference_hash(self, row, converted):
        """Use the approved version, never another same-named file in all/."""
        if row.get("track_path"):
            delivery = self._track_delivery(row)
            return delivery["sha256"] or file_hash(delivery["path"])
        if row["status"] == "silence":
            return self._silence_hash
        if not converted:
            try:
                return file_hash(self._source(row))
            except FileNotFoundError:
                pass
        # A missing or encoded source is not byte-comparable. Only use its
        # registered project publication, without re-running FFmpeg.
        target = self._published_paths.get(row["id"])
        if target:
            fmod._plain_directory_chain(target)
            return file_hash(target)
        return None

    def _verified_outputs(self, row, outputs, converted, *, rebind):
        """Refresh only changed file IDs on open, after verifying every affected mirror."""
        moved = {}
        expected = None
        for name, saved in outputs.items():
            path = _path(self.work, name)
            if not path.is_file():
                return None
            actual = _stamp(path)
            if actual == saved:
                continue
            if not rebind or actual[:2] == saved[:2] or actual[2] != saved[2]:
                return None
            patch_publish._check(self.cancelled)
            try:
                expected = expected or self._reference_hash(row, converted)
                if not expected or file_hash(path) != expected or _stamp(path) != actual:
                    return None
            except (OSError, ValueError):
                return None
            moved[name] = actual
        return moved

    def _withdraw(self, outputs, undo):
        for name, identity in outputs.items():
            target = _path(self.work, name)
            if not target.exists() or _stamp(target) != identity:
                continue  # Not ours any more. Never move or replace a foreign file.
            held = self.scratch / uuid.uuid4().hex
            target.rename(held)
            undo.callback(held.rename, target)

    def remove(self, slot):
        old = self.db.execute("SELECT outputs FROM acceptance WHERE slot=?", (slot,)).fetchone()
        if old:
            self._withdraw(json.loads(old[0]), self.rollback)
            self.db.execute("DELETE FROM acceptance WHERE slot=?", (slot,))
            self.changed = True

    def _write(self, row):
        targets = {name: _path(self.work, name) for name in row["destinations"]}
        if not targets:
            raise ValueError("工程未确认此条目的音频相对路径。")
        for path in targets.values():
            if path.exists():
                raise ValueError(f"同名文件不属于本次更新或已在外部修改，未覆盖：{path}")
        source = self._source(row)
        staged = self.scratch / (uuid.uuid4().hex + ".wav")
        if row["status"] == "silence" or row.get("track_path"):
            shutil.copyfile(source, staged)
        else:
            row["converted"] = patch_publish._copy_audio(source, staged,
                self.export, self.cancelled, self.scratch)
        outputs = {}
        with ExitStack() as undo:
            for pos, (name, target) in enumerate(targets.items()):
                patch_publish._check(self.cancelled)
                target.parent.mkdir(parents=True, exist_ok=True)
                if pos:
                    copy = self.scratch / (uuid.uuid4().hex + ".wav")
                    shutil.copyfile(staged, copy)
                else:
                    copy = staged
                # Windows rename fails if another writer has since created target.
                copy.rename(target)
                outputs[name] = _stamp(target)
                undo.callback(_take_back, target, outputs[name])
                if not pos:
                    staged = target
            self.rollback.callback(undo.pop_all().close)
        return outputs

    def apply(self, row, op):
        if row.get("runtime_only") or row.get("build_blocked") or row["status"] == "optional":
            if op in ("invalidate", "undo", "pass", "map"):
                raise ValueError("该目标没有可操作的工程路径。")
            self.remove(row["id"])
            return
        slot = row["id"]
        prior = self.db.execute("SELECT rejected,approved,outputs,error,todo,observed,converted FROM acceptance WHERE slot=?",
                                (slot,)).fetchone()
        rejected, approved, stored, error, _, observed, converted = prior or (None, None, "{}", "", 0, None, 0)
        outputs = json.loads(stored)
        version = row["version"]
        if version != observed:
            error, converted = "", 0
        if op == "invalidate":
            if not approved or approved != version:
                raise ValueError("仅可标记已通过的当前成品。")
            rejected, error = version, ""
        elif op == "undo":
            if rejected is None or rejected != version:
                raise ValueError("音轨或对应关系已变化，请核对新版本。")
            rejected = None
        elif op in ("map", "silence"):
            rejected = None
        can_write = row["status"] in ("made", "manual", "matched", "silence")
        replacement = rejected is not None and version != rejected and bool(row.get("track_path"))
        if op == "pass":
            if not can_write or (rejected is not None and not replacement):
                raise ValueError("请先完成新的音轨，不能通过原失效来源。")
            rejected = None
        rebound = False
        if approved:
            moved = None
            if (rejected is None and approved == version and can_write and outputs
                    and set(outputs) == set(row["destinations"])):
                moved = self._verified_outputs(row, outputs, converted, rebind=op == "open")
            if moved is None:
                self._withdraw(outputs, self.rollback)
                outputs, approved = {}, None
            elif moved:
                outputs.update(moved)
                rebound = True
        if (not approved and rejected is None and can_write
                and (op in ("pass", "undo", "map", "silence")
                     or (op in ("index", "open") and not row.get("track_path") and not error))):
            try:
                outputs = self._write(row)
                approved, error = version, ""
                converted = int(row.get("converted", False))
            except (ValueError, OSError) as exc:
                patch_publish._check(self.cancelled)
                error = f"{row['name']} 写入 all 失败：{exc}"
                self.warnings.append(error)
        todo = not approved and (row["status"] != "review" or row.get("track_error", False))
        values = (rejected, approved, json.dumps(outputs, ensure_ascii=False), error, int(todo), version, converted)
        if prior != values:
            self.db.execute("INSERT OR REPLACE INTO acceptance VALUES (?,?,?,?,?,?,?,?)", (slot, *values))
            if not rebound:  # A verified move alone does not invalidate the publication.
                self.changed = True
        row.update(passed=bool(approved), invalid=rejected is not None and not replacement,
                   todo=bool(todo), can_pass=bool(todo and can_write and (rejected is None or replacement)))
        row["silence_eligible"] = bool(todo and not row["can_pass"] and not row.get("track_error")
                                        and row["category"] != "kill")
        if row["invalid"]:
            row.update(status="invalid", reason="原音频已标记失效，请重新制作或撤销。")
        if error:
            row["reason"] = error
        if approved:
            name = next(iter(outputs))
            row.update(accepted_file=str(self.work / "all" / name),
                       accepted_identity=outputs[name], converted=bool(converted))


@contextmanager
def batch(db, folder, settings, cancelled):
    work = folder / settings["name"]
    with project_write_scope(work), TemporaryDirectory(dir=work, prefix=".patch-") as scratch, ExitStack() as undo:
        result = Batch(db, folder, settings, cancelled, Path(scratch), undo)
        with db:
            yield result
            patch_publish._check(cancelled)
        undo.pop_all()
