"""The selected Studio project's asset scope; no audio content is cached here."""

from pathlib import Path

from . import fmod
from .air_distribution_rules import STANDARD_TRIGGER_IDS, build_distribution_sets, confirmed_air_scope
from .project_access import project_write_scope
from .project_paths import processing_path
from .storage import read_json, write_json


def _vws_scope(air_targets=None):
    scope = confirmed_air_scope(air_targets)
    roles = build_distribution_sets(
        ({"trigger_id": key, "filename": key + ".wav"} for key in STANDARD_TRIGGER_IDS
         if scope is None or key in scope), scope=scope
    )
    return {role: [row["filename"] for row in rows]
            for role, rows in roles.items() if role != "all"}


def ensure_asset_index(project, category, info, cancelled=None, *, air_targets=None):
    """Reuse the selected scope, never its association-time file contents."""
    studio = Path(info["project_path"])
    assets = studio.parent / "Assets"
    if Path(info["asset_mapping"]["assets_root"]) != assets:
        raise fmod.FmodError(f"素材还原仅支持所选工程自身的 Assets：{assets}")
    if category == "land":
        from .land_fmod_assets import land_target_audio, land_target_scope
        scope = land_target_scope()
    else:
        scope = _vws_scope(air_targets)
    key = {"version": 1, "project": str(studio), "category": category, "scope": scope}
    path = processing_path(project, "cache/fmod_asset_scope.json")
    fmod._plain_directory_chain(path)
    if path.is_relative_to(assets):
        raise fmod.FmodError(f"项目缓存位于所选 FMOD Assets 内，无法保存素材索引：{path}")
    with fmod._lock(path):
        if path.is_file():
            saved = read_json(path)
            if isinstance(saved, dict) and all(saved.get(k) == v for k, v in key.items()):
                return saved["scope"]
        if category == "land":
            paths = land_target_audio(assets, cancelled, scope=scope)
        else:
            paths = []
            for role, names in scope.items():
                fmod._cancel_assets(cancelled)
                folder = assets / "vws" / role
                fmod._plain_directory_chain(folder)
                wanted = {name.casefold() for name in names}
                if folder.is_dir():
                    for item in folder.iterdir():
                        if item.name.casefold() in wanted:
                            paths.append(fmod._regular(item))
        # Group by directory to keep the land index compact. Recheck actual
        # occupancy and capture the user's current bytes at build time.
        present = {}
        for item in sorted(paths):
            relative = item.relative_to(assets)
            present.setdefault(relative.parent.as_posix(), []).append(relative.name)
        fmod._cancel_assets(cancelled)
        with project_write_scope(project):
            write_json(path, dict(key, present=present))
    return scope
