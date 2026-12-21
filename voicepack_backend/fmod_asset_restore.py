"""Hold this build's original FMOD assets outside Assets until Bank delivery."""
import os
from pathlib import Path
import uuid

from . import fmod


class BuildAssetRestore:
    def __init__(self, assets_root):
        self.assets = Path(assets_root)
        self.backup = self.assets.parent / ".vocalis-asset-backups" / uuid.uuid4().hex
        self.originals = {}
        self.installed = {}
        self.report = {}

    def __enter__(self):
        return self

    def reserve(self, target, expected):
        if target in self.originals:
            return
        relative = target.relative_to(self.assets)
        if ".." in relative.parts:
            raise fmod.FmodError(f"素材不在所选工程 Assets 中：{target}")
        fmod._plain_directory_chain(target)
        try:
            current = fmod._identity(fmod._regular(target))
        except FileNotFoundError:
            current = None
        if current != expected:
            raise fmod.FmodError(f"素材在替换前发生变化：{target}")
        original = None
        if current is not None:
            original = self.backup / relative
            fmod._plain_directory_chain(original.parent)
            original.parent.mkdir(parents=True, exist_ok=True)
            target.rename(original)
        self.originals[target] = original

    def publish(self, temporary, target):
        if target not in self.originals:
            raise fmod.FmodError(f"目标未列入本次素材替换：{target}")
        # On Windows rename refuses to overwrite a file created since reserve.
        if os.path.lexists(target):
            raise fmod.FmodError(f"素材在构建期间被写入，未覆盖：{target}")
        temporary.rename(target)
        self.installed[target] = fmod._identity(target)

    def __exit__(self, exc_type, exc, traceback):
        errors = []
        for target, original in reversed(self.originals.items()):
            try:
                fmod._plain_directory_chain(target.parent)
                if os.path.lexists(target):
                    if fmod._identity(fmod._regular(target)) != self.installed.get(target):
                        raise fmod.FmodError("目标已被其他操作修改")
                    target.unlink()
                elif target in self.installed:
                    raise fmod.FmodError("本次生成的文件已被其他操作移除")
                if original is not None:
                    original.rename(target)
            except (ValueError, OSError) as error:
                errors.append(f"{target}：{error}")
        if not errors and self.backup.exists():
            try:
                for directory, _, _ in os.walk(self.backup, topdown=False):
                    Path(directory).rmdir()
            except OSError as error:
                errors.append(str(error))
        self.report.update(status="failed" if errors else "restored",
                           restored_count=sum(p is not None for p in self.originals.values()),
                           temporary_count=sum(p is None for p in self.originals.values()))
        if errors:
            detail = "；".join(errors)
            raise fmod.FmodError(f"FMOD 素材还原未完成：{detail}。原件备份位置：{self.backup}") from exc
