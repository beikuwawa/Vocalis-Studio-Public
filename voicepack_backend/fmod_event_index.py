"""Shared FMOD metadata only. Never cache source audio, projects or build decisions."""
from contextlib import contextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from threading import Lock
import xml.etree.ElementTree as ET

from . import fmod
from .application_paths import get_app_paths
from .fmod_vws_async import _played_instruments, _refs
from .land_fmod_keys import _EVENT_BANKS, _keys_reached_by


_locks = {}


def _cache_path(project):
    folder = get_app_paths().cache_dir / "fmod"
    folder.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(os.fsencode(os.path.normcase(project.resolve()))).hexdigest()
    return folder / (key + ".sqlite")


class EventIndex:
    def __init__(self, project):
        self.project = project
        self.metadata = project.parent / "Metadata"

    @contextmanager
    def refresh(self, cancelled=None):
        """Coalesce the settings warm-up and an immediate update in the same service."""
        target = _cache_path(self.project)
        lock = _locks.setdefault(target, Lock())
        while not lock.acquire(timeout=.1):
            fmod._cancel_assets(cancelled)
        try:
            with closing(sqlite3.connect(target)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS metadata(path TEXT PRIMARY KEY, "
                           "size INTEGER, mtime INTEGER, created INTEGER, value TEXT)")
                self.previous = {p: (s, m, c, v) for p, s, m, c, v in db.execute("SELECT * FROM metadata")}
                self.updates = {}
                self.removed = set()
                self.banks = {}
                self.kinds = {}
                folder = self.metadata / "Bank"
                fmod._plain_directory_chain(folder)
                for path in folder.glob("*.xml"):
                    fmod._cancel_assets(cancelled)
                    doc = self.xml(path, lambda: fmod._read_xml(path, {}))
                    self.banks[path] = doc
                    for bank in doc.findall("./object[@class='Bank']"):
                        name = fmod._property(bank, "name")
                        if name == fmod.AIRCRAFT_GUI_BANK or name in _EVENT_BANKS:
                            self.kinds[bank.get("id")] = name
                yield self
                fmod._cancel_assets(cancelled)
                if self.updates or self.removed:
                    with db:
                        db.executemany("INSERT OR REPLACE INTO metadata VALUES(?,?,?,?,?)",
                                       ((k, *v) for k, v in self.updates.items()))
                        db.executemany("DELETE FROM metadata WHERE path=?", ((k,) for k in self.removed))
        finally:
            lock.release()

    def xml(self, path, load):
        """Small Bank, folder and AudioFile registrations. Never store the Event XML."""
        key = path.parent.name + "/" + path.name
        stat = path.lstat()
        stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
        previous = self.updates.get(key) or self.previous.get(key)
        if previous and previous[:3] == stamp:
            return ET.fromstring(previous[3])
        node = load()
        self.updates[key] = (*stamp, ET.tostring(node, encoding="unicode"))
        return node

    def events(self, cancelled=None):
        folder = self.metadata / "Event"
        fmod._plain_directory_chain(folder)
        unseen = {k for k in self.previous if k.startswith("Event/")}
        with os.scandir(folder) as entries:
            for entry in entries:
                fmod._cancel_assets(cancelled)
                if not entry.name.lower().endswith(".xml"):
                    continue
                key = "Event/" + entry.name
                unseen.discard(key)
                stat = entry.stat(follow_symlinks=False)
                stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                previous = self.previous.get(key)
                rows = json.loads(previous[3]) if previous and previous[:3] == stamp else None
                # A changed Bank identity only invalidates events referencing it.
                if rows is None or any(self._kinds(row[2]) != row[3] for row in rows):
                    rows = self._read(Path(entry.path))
                    self.updates[key] = (*stamp, json.dumps(rows, ensure_ascii=False, separators=(",", ":")))
                yield entry.name, stamp[:2], rows
        self.removed.update(unseen)

    def _kinds(self, banks):
        return {bank: self.kinds[bank] for bank in banks if bank in self.kinds}

    def _read(self, path):
        doc = fmod._read_xml(path, {})
        rows = []
        for event in doc.findall("./object[@class='Event']"):
            banks = _refs(event, "banks")
            kinds = self._kinds(banks)
            sounds, keys = [], []
            if fmod.AIRCRAFT_GUI_BANK in kinds.values():
                try:
                    sounds = [g for item in _played_instruments(doc, event) for g in _refs(item, "audioFile")]
                except KeyError:
                    # A broken aircraft reference must not block a land-only request.
                    sounds = None
            if _EVENT_BANKS.keys() & set(kinds.values()):
                objects = {o.get("id"): o for o in doc.findall("object")}
                keys = list(_keys_reached_by(event, objects, include_empty=True))
            rows.append((event.get("id"), fmod._property(event, "name"), banks, kinds,
                         _refs(event, "folder"), sounds, keys))
        return rows


def warm_project(value, cancelled=None, *, ready=None, force=False):
    project = fmod._absolute(value)
    fmod._plain_directory_chain(project)
    info = fmod._project_info(project, count_audio_files=False)
    if Path(info["asset_mapping"]["assets_root"]) != project.parent / "Assets":
        raise fmod.FmodError("请使用工程内的 Assets 素材目录。")
    fmod._cancel_assets(cancelled)
    if ready:
        ready()
    # On restart the update reader will stat dependencies when it actually needs them.
    target = _cache_path(project)
    if not force and target.is_file():
        # A cancelled first pass can leave an empty schema with no committed events.
        with closing(sqlite3.connect(target)) as db:
            if db.execute("SELECT 1 FROM metadata WHERE path GLOB 'Event/*' LIMIT 1").fetchone():
                return
    with EventIndex(project).refresh(cancelled) as cache:
        for _ in cache.events(cancelled):
            pass
