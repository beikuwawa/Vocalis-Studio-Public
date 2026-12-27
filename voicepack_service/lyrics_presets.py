"""Named reusable workbooks live in the same local data directory as settings."""
import re
import stat
from pathlib import Path, PureWindowsPath

from voicepack_backend.project_paths import AIR_LANGUAGES
from voicepack_service.project_ops import ProjectOpsError


def _name(raw):
    if (not isinstance(raw, str) or not raw or raw != raw.strip()
            or raw.startswith((".", "~$")) or raw.endswith(".")
            or re.search(r'[<>:"/\\|?*\x00-\x1f\x7f\ud800-\udfff]', raw)
            or PureWindowsPath(raw).is_reserved() or raw.split(".", 1)[0].upper() == "CLOCK$"
            or len((raw + ".xlsx").encode("utf-16-le")) // 2 > 255):
        raise ProjectOpsError("lyrics_preset_invalid_name", {})
    return raw


def _unlinked(path):
    # Check before resolving. In particular the hidden backup directory may be
    # a junction even when the workbook itself is a normal file.
    for entry in (*reversed(path.parents), path):
        try:
            info = entry.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("台词预设目录不能包含链接或重解析点：" + str(entry))
        if stat.S_ISREG(info.st_mode) and info.st_nlink > 1:
            raise ValueError("不能将外部硬链接用作台词预设：" + str(entry))
    return path


class LyricsPresets:
    def __init__(self, settings_dir, project_ops):
        self._settings_dir = settings_dir
        self._projects = project_ops
        self._current = {}

    def _root(self):
        directory = self._settings_dir
        if directory is None:
            settings = getattr(getattr(self._projects, "store", None), "settings_store", None)
            directory = getattr(settings, "directory", None)
        if not directory or not Path(directory).is_absolute():
            raise ValueError("本机资料目录不可用。")
        return Path(directory) / "lyrics_presets"

    def _folder(self, category, language):
        root = self._root()
        if category == "land" and not language:
            folder = root / "land"
        elif category == "air" and language in AIR_LANGUAGES:
            folder = root / "air" / language
        else:
            raise ValueError("台词预设类别或语种无效。")
        _unlinked(folder).mkdir(parents=True, exist_ok=True)
        return _unlinked(folder)

    def list(self, category, language=""):
        try:
            folder = self._folder(category, language)
            result = []
            for entry in folder.iterdir():
                if entry.name.startswith((".", "~$")) or entry.suffix.lower() != ".xlsx":
                    continue
                _unlinked(entry)
                if entry.is_file():
                    result.append({"name": _name(entry.stem), "path": str(entry)})
            return {"presets": sorted(result, key=lambda x: x["name"].casefold())}
        except (ValueError, OSError) as exc:
            raise ProjectOpsError(category + "_lyrics_write_failed", {"detail": str(exc)}) from exc

    def path(self, payload, category, language=""):
        if "path" in payload:
            raise ProjectOpsError("bad_params", {"field": "path/preset_name"})
        raw_name = payload.get("preset_name")
        name = _name(raw_name[:-5] if isinstance(raw_name, str) and raw_name.lower().endswith(".xlsx") else raw_name)
        try:
            folder = self._folder(category, language)
            _unlinked(folder / ".vocalis-lyrics-backups")
            target = _unlinked(folder / (name + ".xlsx"))
            if target.exists() and not target.is_file():
                raise ValueError("预设位置不是文件：" + str(target))
            return target
        except (ValueError, OSError) as exc:
            raise ProjectOpsError(category + "_lyrics_write_failed", {"detail": str(exc)}) from exc

    def check_read_path(self, path, category, language=""):
        # Opening an ordinary user-selected workbook keeps its original rules.
        # Recheck listed paths when the menu is used, not just when populated.
        try:
            base = self._root()
        except ValueError:
            return path
        if not path.is_relative_to(base):
            return path
        candidate = self.path({"preset_name": path.name}, category, language)
        if candidate != path:
            raise ProjectOpsError("bad_params", {"field": "preset_name"})
        return candidate

    def create_path(self, payload, category, language=""):
        """A named preset is a new copy, never an overwrite confirmation."""
        target = self.path(payload, category, language)
        if target.exists():
            raise ProjectOpsError("lyrics_preset_exists", {})
        return target

    def _settings(self):
        from voicepack_backend.app_settings import AppSettingsStore
        return AppSettingsStore(self._root().parent)

    def selection_path(self, identifier, category, language=""):
        prefix = category + "/" + (language + "/" if category == "air" else "")
        if not isinstance(identifier, str) or not identifier.startswith(prefix):
            raise ProjectOpsError("bad_params", {"field": "id"})
        name = identifier[len(prefix):]
        if not name.lower().endswith(".xlsx"):
            raise ProjectOpsError("bad_params", {"field": "id"})
        _name(name[:-5])
        return _unlinked(self._root() / prefix / name)

    def selection_status(self, scope):
        return {"current": self._current.get(tuple(scope), {"id": "", "name": "", "builtin": False}),
                "remembered_id": self._settings().lyrics_default(scope)}

    def selection_list(self, scope):
        _, category, language = scope[:3]
        prefix = category + "/" + (language + "/" if category == "air" else "")
        folder = _unlinked(self._root() / prefix)
        entries = []
        if folder.exists():
            for path in folder.iterdir():
                if path.name.startswith((".", "~$")) or path.suffix.lower() != ".xlsx":
                    continue
                _unlinked(path)
                if path.is_file():
                    entries.append({"id": prefix + path.name, "name": _name(path.stem), "path": str(path)})
        return {"presets": sorted(entries, key=lambda row: row["name"].casefold()), **self.selection_status(scope)}

    def apply_selection(self, scope, identifier, remember, store_path, apply):
        from voicepack_backend.storage import write_text_atomic
        original = store_path.read_bytes()

        def rollback():
            if store_path.read_bytes() != original:
                write_text_atomic(store_path, original.decode("utf-8"), newline="")

        result, remembered = self._settings().apply_lyrics_choice(scope, identifier, remember, apply, rollback)
        current = {"id": identifier, "name": Path(identifier).stem if identifier else "", "builtin": not identifier}
        self._current[tuple(scope)] = current
        return result, {"current": current, "remembered_id": remembered}
