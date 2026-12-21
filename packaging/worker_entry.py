"""Installed under the name of the individual worker, in runtime/workers."""
import importlib.machinery
import importlib.util
from pathlib import Path
import runpy
import sys


class WorkerModules:
    def __init__(self, root, tag):
        self.root = root
        self.suffix = "." + tag + ".pyc"

    def find_spec(self, fullname, path=None, target=None):
        parts = fullname.split(".")
        if parts[0] not in ("voicepack_backend", "voicepack_ui"):
            return None
        base = self.root.joinpath(*parts)
        package = base.is_dir()
        file = base / ("__init__" + self.suffix) if package else base.with_suffix(self.suffix)
        if not file.is_file():
            raise ModuleNotFoundError(f"Vocalis worker module {fullname} is unavailable for {sys.implementation.cache_tag}")
        loader = importlib.machinery.SourcelessFileLoader(fullname, str(file))
        return importlib.util.spec_from_file_location(
            fullname, file, loader=loader, submodule_search_locations=[str(base)] if package else None)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    if sys.implementation.cache_tag != "cpython-311":
        sys.meta_path.insert(0, WorkerModules(root, sys.implementation.cache_tag))
    runpy.run_module("voicepack_backend." + Path(__file__).stem, run_name="__main__", alter_sys=True)
