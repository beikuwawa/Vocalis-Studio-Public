"""Portable package bootstrap also used by freshly spawned training children."""
import importlib.machinery
from pathlib import Path
import runpy
import sys


def _load_package():
    package = Path(__file__).resolve().parent
    tag = sys.implementation.cache_tag
    if tag == "cpython-311":
        compiled = package / "__init__.pyc"
    else:
        # multiprocessing.spawn restores sys.path from the parent process, but
        # starts a new interpreter without its application module finder.
        entry = package.parent / "workers" / "worker.py"
        finder = runpy.run_path(str(entry))["WorkerModules"]
        sys.meta_path.insert(0, finder(package.parent, tag))
        compiled = package / ("__init__." + tag + ".pyc")
    loader = importlib.machinery.SourcelessFileLoader(__name__, str(compiled))
    exec(loader.get_code(__name__), globals())


_load_package()
del _load_package
