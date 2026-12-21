"""Per-enumeration path proofs: real small Windows files, no model or GPU."""

import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend import resident_environment as module
from voicepack_backend.resident_environment import (ResidentEnvironment, ResidentEnvironmentChanged,
                                                   _EnumerationPathResolver)
from voicepack_backend.runtime_diagnostics import recording


def original_loaded_files(environment, runtime_sys, native):
    """Frozen pre-experiment algorithm; compare strings, not only Path equality."""
    result = set()
    for imported in list(runtime_sys.modules.values()):
        value = getattr(imported, "__file__", None)
        if not value:
            continue
        path = Path(value).resolve()
        if environment._within(path, environment.module_roots):
            if getattr(getattr(imported, "__spec__", None), "origin", None) == "frozen":
                binary = environment.runtime_root / ("python%s%s.dll" % runtime_sys.version_info[:2])
                result.add(binary if binary.is_file() else Path(runtime_sys.executable).resolve())
                continue
            container = None
            for loader in (getattr(getattr(imported, "__spec__", None), "loader", None),
                           getattr(imported, "__loader__", None)):
                archive = getattr(loader, "archive", None)
                if archive:
                    candidate = Path(archive).resolve()
                    if not candidate.is_dir():
                        container = candidate
                        break
            if container is not None:
                result.add(container)
                continue
            archives = [parent for parent in path.parents if parent.suffix.lower() == ".zip" and parent.is_file()]
            result.add(archives[0] if archives else path)
    for value in native:
        path = Path(value).resolve()
        if environment._within(path, (environment.runtime_root, environment.shared_root)) or any(
                token in path.name.lower() for token in ("cuda", "cudnn", "cublas", "nvrtc")):
            result.add(path)
    result.add(Path(runtime_sys.executable).resolve())
    return result


class LoadedPathNormalizationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="模块路径 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.runtime, self.overlay = self.root / "runtime", self.root / "overlay"
        self.runtime.mkdir()
        self.overlay.mkdir()
        self.package = self.runtime / "Lib/site-packages/Package_Name"
        self.package.mkdir(parents=True)
        self.python = self.runtime / "python.exe"
        self.python.write_bytes(b"not executable; fixture")
        self.environment = ResidentEnvironment(self.runtime, self.root, self.root, self.overlay)

    def source(self, name):
        path = self.package / name
        path.write_bytes(b"module fixture\n")
        return path

    def fake_sys(self, modules):
        return SimpleNamespace(modules={str(i): value for i, value in enumerate(modules)},
                               version_info=sys.version_info, executable=str(self.python))

    def collect(self, imported, native=(), callback=None):
        runtime_sys = self.fake_sys(imported)
        expected = original_loaded_files(self.environment, runtime_sys, native)
        with patch.object(module, "sys", runtime_sys), \
                patch("voicepack_backend.portable_runtime.native_library_paths",
                      side_effect=callback or (lambda **kwargs: list(native))):
            with recording({"test": self.id()}) as measured:
                found = self.environment._loaded_files()
        self.assertEqual(found, expected)
        self.assertEqual(sorted(str(path) for path in found), sorted(str(path) for path in expected))
        return found, measured.report()

    def test_many_files_and_aliases_preserve_exact_paths_with_fewer_resolves(self):
        paths = [self.source("Source_%02d.py" % index) for index in range(10)]
        imported = [SimpleNamespace(__file__=str(path)) for path in paths]
        imported.extend([imported[0], SimpleNamespace(__file__=str(paths[0]))])
        _, measured = self.collect(imported)
        counters = measured["counters"]
        self.assertGreaterEqual(counters["resident.loaded.path_normalization.parent_cache_hits"], 9)
        self.assertLess(counters["resident.loaded.path_normalization.actual_resolve_calls"], len(imported) + 1)

    @unittest.skipUnless(os.name == "nt", "Windows case-insensitive path spelling")
    def test_raw_filename_case_alias_preserves_original_resolved_string(self):
        path = self.source("Actual_Name.py")
        alias = path.with_name("ACTUAL_NAME.PY")
        found, _ = self.collect([SimpleNamespace(__file__=str(path)), SimpleNamespace(__file__=str(alias))])
        self.assertIn(str(path.resolve()), {str(value) for value in found})
        self.assertNotIn(str(alias), {str(value) for value in found})

    def test_same_file_with_different_frozen_origin_keeps_both_identities(self):
        path = self.source("same_file.py")
        binary = self.runtime / ("python%s%s.dll" % sys.version_info[:2])
        binary.write_bytes(b"frozen binary fixture")
        found, _ = self.collect([SimpleNamespace(__file__=str(path)),
                                 SimpleNamespace(__file__=str(path), __spec__=SimpleNamespace(origin="frozen"))])
        self.assertIn(path.resolve(), found)
        self.assertIn(binary, found)

    def test_same_file_different_loader_archives_are_not_deduplicated_as_modules(self):
        path = self.source("shared_virtual_member.py")
        first, second = self.source("one.bundle"), self.source("two.egg")
        imported = [SimpleNamespace(__file__=str(path), __spec__=SimpleNamespace(loader=SimpleNamespace(archive=str(first)))),
                    SimpleNamespace(__file__=str(path), __spec__=SimpleNamespace(loader=None),
                                    __loader__=SimpleNamespace(archive=str(second)))]
        found, _ = self.collect(imported)
        self.assertIn(first.resolve(), found)
        self.assertIn(second.resolve(), found)
        self.assertNotIn(path.resolve(), found)

    def test_virtual_zip_members_and_missing_source_preserve_fail_closed_paths(self):
        archive = self.source("python312.zip")
        missing = self.package / "missing_source.py"
        found, _ = self.collect([SimpleNamespace(__file__=str(archive / "virtual.py")),
                                 SimpleNamespace(__file__=str(missing))])
        self.assertIn(archive.resolve(), found)
        self.assertIn(missing.resolve(), found)
        with patch.object(self.environment, "_resource_files", return_value=set()), \
                patch.object(self.environment, "_loaded_files", return_value=found):
            with self.assertRaises(ResidentEnvironmentChanged):
                self.environment.capture()

    def test_directory_egg_remains_a_directory_not_an_archive_file(self):
        directory = self.package / "directory.egg"
        directory.mkdir()
        path = directory / "member.py"
        path.write_bytes(b"member fixture")
        found, _ = self.collect([SimpleNamespace(__file__=str(path),
                                 __loader__=SimpleNamespace(archive=str(directory)))])
        self.assertIn(path.resolve(), found)
        self.assertNotIn(directory.resolve(), found)

    def test_relative_and_dotdot_paths_use_original_resolve(self):
        path = self.source("relative.py")
        relative = os.path.relpath(path, Path.cwd())
        dotted = path.parent / ".." / path.parent.name / path.name
        with recording() as measured:
            resolver = _EnumerationPathResolver()
            self.assertEqual(str(resolver.resolve(relative)), str(Path(relative).resolve()))
            self.assertEqual(str(resolver.resolve(dotted)), str(dotted.resolve()))
            resolver.verify()
        self.assertEqual(measured.report()["counters"]["resident.loaded.path_normalization.actual_resolve_calls"], 2)

    def test_symlink_file_and_reparse_parent_fall_back_without_skipping(self):
        path = self.source("target.py")
        link = self.package / "linked.py"
        link.symlink_to(path)
        resolver = _EnumerationPathResolver()
        self.assertEqual(str(resolver.resolve(link)), str(link.resolve()))
        resolver.verify()
        directory = self.root / "linked_package"
        directory.symlink_to(self.package, target_is_directory=True)
        resolver = _EnumerationPathResolver()
        raw = directory / path.name
        self.assertEqual(str(resolver.resolve(raw)), str(raw.resolve()))
        resolver.verify()

    def test_zero_file_id_and_lstat_error_fall_back_to_original(self):
        path = self.source("identity.py")
        original_lstat = Path.lstat
        original = original_lstat(path)
        zero = SimpleNamespace(st_dev=original.st_dev, st_ino=0, st_mode=stat.S_IFREG,
                               st_file_attributes=0)
        for failure in (zero, OSError("injected metadata unavailable")):
            def lstat(value, *args, **kwargs):
                if value == path:
                    if isinstance(failure, OSError):
                        raise failure
                    return failure
                return original_lstat(value, *args, **kwargs)
            with patch.object(Path, "lstat", lstat):
                resolver = _EnumerationPathResolver()
                self.assertEqual(str(resolver.resolve(path)), str(path.resolve()))
                resolver.verify()

    def test_scandir_failure_does_not_replace_original_path(self):
        path = self.source("scan_error.py")
        with patch.object(module.os, "scandir", side_effect=PermissionError("injected directory read")):
            resolver = _EnumerationPathResolver()
            self.assertEqual(str(resolver.resolve(path)), str(path.resolve()))
            resolver.verify()

    def test_new_file_during_enumeration_is_rejected_even_when_parent_time_restored(self):
        path = self.source("loaded.py")
        before = self.package.stat()
        def mutate(**kwargs):
            self.source("added_unrelated.py")
            os.utime(self.package, ns=(before.st_atime_ns, before.st_mtime_ns))
            return []
        with self.assertRaises(ResidentEnvironmentChanged):
            self.collect([SimpleNamespace(__file__=str(path))], callback=mutate)

    def test_deleted_file_during_enumeration_is_rejected(self):
        path = self.source("loaded.py")
        other = self.source("will_be_deleted.py")
        def mutate(**kwargs):
            other.unlink()
            return []
        with self.assertRaises(ResidentEnvironmentChanged):
            self.collect([SimpleNamespace(__file__=str(path))], callback=mutate)

    @unittest.skipUnless(os.name == "nt", "Windows case-only rename")
    def test_file_case_only_rename_is_rejected_with_unchanged_parent_mtime(self):
        path = self.source("ActualCase.py")
        before = self.package.stat()
        def mutate(**kwargs):
            intermediate = path.with_name("case_transition.py")
            path.rename(intermediate)
            intermediate.rename(path.with_name("actualcase.py"))
            os.utime(self.package, ns=(before.st_atime_ns, before.st_mtime_ns))
            return []
        with self.assertRaises(ResidentEnvironmentChanged):
            self.collect([SimpleNamespace(__file__=str(path))], callback=mutate)

    @unittest.skipUnless(os.name == "nt", "Windows parent spelling")
    def test_parent_case_only_rename_preserves_original_api_exact_strings(self):
        path = self.source("loaded.py")
        old_parent = self.package
        original_paths = []
        outcome = {"spelling_kept": None, "called": False}

        def mutate(**kwargs):
            intermediate = self.package.with_name("parent_transition")
            self.package.rename(intermediate)
            intermediate.rename(self.package.with_name("PACKAGE_NAME"))
            outcome["called"] = True
            # 「resolve(旧拼写) 在只做大小写改名后是否保留旧拼写」不是跨版本不变的 Windows
            # 行为：Windows（10.0.26200）测得返回新拼写（逐条件输出只有条件3
            # resolve!=canonical 翻，三项 stamp 都没变＝目录身份未变）。两种平台结果都
            # 必须给出「有定义、不静默」的行为，所以按测得结果分流，不押某一种。
            outcome["spelling_kept"] = str(Path(str(old_parent)).resolve()) == str(old_parent)
            original_paths.extend(original_loaded_files(
                self.environment, self.fake_sys([SimpleNamespace(__file__=str(path))]), []))
            return []

        try:
            found, _ = self.collect([SimpleNamespace(__file__=str(path))], callback=mutate)
        except ResidentEnvironmentChanged:
            self.assertTrue(outcome["called"], "改名回调必须真的跑过，否则这条等于没测")
            self.assertFalse(outcome["spelling_kept"],
                             "resolve 仍保留旧拼写时不得把纯大小写改名判成环境已变化")
            self.assertIn("PACKAGE_NAME", [p.name for p in old_parent.parent.iterdir()])
            return
        self.assertTrue(outcome["called"], "改名回调必须真的跑过，否则这条等于没测")
        self.assertTrue(outcome["spelling_kept"],
                        "resolve 已返回新拼写却没有任何声张＝静默跳过，必须报错")
        self.assertEqual(sorted(map(str, found)), sorted(map(str, original_paths)))
        self.assertIn("PACKAGE_NAME", [p.name for p in old_parent.parent.iterdir()])

    def test_real_ancestor_replacement_is_rejected(self):
        path = self.source("loaded.py")
        old_parent = self.package.with_name("original_package_preserved")
        def mutate(**kwargs):
            self.package.rename(old_parent)
            self.package.mkdir()
            path.write_bytes((old_parent / path.name).read_bytes())
            return []
        with self.assertRaises(ResidentEnvironmentChanged):
            self.collect([SimpleNamespace(__file__=str(path))], callback=mutate)

    def test_ancestor_replacement_with_injected_same_leaf_file_id_is_rejected(self):
        """Fault injection only: sandbox does not permit real hardlink creation."""
        path = self.source("loaded.py")
        old_parent = self.package.with_name("preserved_for_simulated_leaf_id")
        original_lstat = Path.lstat
        original_leaf = original_lstat(path)
        replaced = False
        def mutate(**kwargs):
            nonlocal replaced
            self.package.rename(old_parent)
            self.package.mkdir()
            path.write_bytes((old_parent / path.name).read_bytes())
            replaced = True
            return []
        def injected_lstat(value, *args, **kwargs):
            if replaced and value == path:
                return original_leaf
            return original_lstat(value, *args, **kwargs)
        with patch.object(Path, "lstat", injected_lstat):
            with self.assertRaises(ResidentEnvironmentChanged):
                self.collect([SimpleNamespace(__file__=str(path))], callback=mutate)

    def test_directory_memo_does_not_survive_a_second_loaded_file_enumeration(self):
        path = self.source("loaded.py")
        imported = [SimpleNamespace(__file__=str(path))]
        first, first_report = self.collect(imported)
        path.write_bytes(b"modified between requests")
        second, second_report = self.collect(imported)
        self.assertEqual({str(p) for p in first}, {str(p) for p in second})
        key = "resident.loaded.path_normalization.parent_cache_misses"
        self.assertGreater(first_report["counters"][key], 0)
        self.assertGreater(second_report["counters"][key], 0)


if __name__ == "__main__":
    unittest.main()
