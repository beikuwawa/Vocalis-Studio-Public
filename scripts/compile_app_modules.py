"""Build relocatable CPython bytecode with the interpreter that will load it."""
import argparse
import ast
import py_compile
from pathlib import Path
import re
import sys


def runtime_sources(root, entries):
    """Follow first-party imports, including named subprocess / generated overlay imports."""
    modules = {}
    for package in ("voicepack_backend", "voicepack_ui", "voicepack_service"):
        for path in (root / package).glob("*.py"):
            name = package if path.stem == "__init__" else package + "." + path.stem
            modules[name] = path
    pending = list(entries)
    visited = set()
    while pending:
        name = pending.pop()
        if name in visited:
            continue
        visited.add(name)
        source = modules[name]
        package = name.split(".")[0]
        dependencies = {package}
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8-sig"))):
            if isinstance(node, ast.Import):
                dependencies.update(item.name for item in node.names)
            elif isinstance(node, ast.ImportFrom):
                origin = node.module or ""
                if node.level:
                    origin = package + ("." + origin if origin else "")
                dependencies.add(origin)
                dependencies.update(origin + "." + item.name for item in node.names)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                dependencies.update(re.findall(r"\bvoicepack_(?:backend|ui|service)\.\w+", node.value))
        pending.extend(dependencies.intersection(modules).difference(visited))
    return sorted(modules[name] for name in visited)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("stage", type=Path)
    parser.add_argument("--worker-only", action="store_true")
    parser.add_argument("--entry", action="append", required=True)
    args = parser.parse_args()
    tag = sys.implementation.cache_tag
    if not args.worker_only and tag != "cpython-311":
        parser.error("The application runtime requires CPython 3.11")
    sources = runtime_sources(args.root, args.entry)
    suffix = "." + tag + ".pyc" if args.worker_only else ".pyc"
    for source in sources:
        relative = source.relative_to(args.root)
        target = (args.stage / relative).with_suffix(suffix)
        target.parent.mkdir(exist_ok=True, parents=True)
        py_compile.compile(str(source), cfile=str(target), dfile=relative.as_posix(), doraise=True,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)
    print(tag, "compiled", len(sources), "application modules")


if __name__ == "__main__":
    main()
