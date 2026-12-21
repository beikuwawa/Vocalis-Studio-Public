"""Identity gate for already loaded resident runtime and language resources.

Capture hashes once, off the GUI thread. Every request checks the exact resource
set and file identities before using cached modules/features. A stat change is
conservatively a rebuild even when bytes might happen to match; no multi-GB
runtime rehash is performed for unchanged warm requests.
"""
from concurrent.futures import ThreadPoolExecutor
import os
import stat
import sys
from pathlib import Path

from .storage import file_hash, object_hash
from .runtime_diagnostics import count, current, recording, span, timed
from .runtime_file_identity import file_change_token


def _capture_module_hash(path, measure):
    # A diagnostics context is local to its hashing thread. Report the sample
    # on the owning thread so it is attributed to the original capture span.
    if not measure:
        return file_hash(path), None
    with recording() as sample:
        digest = file_hash(path)
    return digest, sample.hashes["unscoped"]


class ResidentEnvironmentChanged(RuntimeError):
    pass


class _PathMemoUnavailable(Exception):
    """A local optimization proof failed; retain the original resolve path."""


class _EnumerationPathResolver:
    """Parent normalization proof limited to one loaded-file enumeration.

    File contents/hashes and module/loader decisions are never cached here.
    Exact directory entry names preserve Path.resolve's Windows casing and
    avoid treating an 8.3 alias as its expanded filename. Any reused directory
    is checked again before this enumeration can return its result. The proof
    never survives into a second enumeration: each request re-proves identity.
    """
    def __init__(self):
        self.parents = {}
        self.begin()

    def begin(self):
        self.parents = {}
        self.disabled = set()
        self.used = {}
        self.parent_stats = {}
        self.validated = set()

    @staticmethod
    def _stamp(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns)

    @staticmethod
    def _require(info, directory=False):
        kind = stat.S_ISDIR if directory else stat.S_ISREG
        if (not kind(info.st_mode) or not info.st_ino or not info.st_dev or
                stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400):
            raise _PathMemoUnavailable()

    @staticmethod
    def _lstat(path):
        count("resident.loaded.path_normalization.lstat_calls", 1)
        return path.lstat()

    @staticmethod
    def _original(path):
        count("resident.loaded.path_normalization.actual_resolve_calls", 1)
        return path.resolve()

    @staticmethod
    def _names(parent):
        count("resident.loaded.path_normalization.scandir_calls", 1)
        names = {}
        with os.scandir(parent) as entries:
            for entry in entries:
                count("resident.loaded.path_normalization.scandir_entries", 1)
                key = entry.name.casefold()
                if key in names:
                    raise _PathMemoUnavailable()
                names[key] = entry.name
        return names

    def _disable(self, key, reason):
        self.disabled.add(key)
        self.parents.pop(key, None)
        count("resident.loaded.path_normalization.fallback." + reason, 1)

    def resolve(self, value):
        raw = Path(value)
        key = str(raw.parent)
        if not raw.is_absolute() or ".." in raw.parts or ":" in raw.name:
            self._disable(key, "noncanonical_input")
            return self._original(raw)
        if key in self.disabled:
            count("resident.loaded.path_normalization.fallback.disabled_parent", 1)
            return self._original(raw)
        try:
            raw_file = self._lstat(raw)
            self._require(raw_file)
            parent = self.parent_stats.get(key)
            if parent is None:
                parent = self._lstat(raw.parent)
                self._require(parent, directory=True)
                self.parent_stats[key] = parent
            memo = self.parents.get(key)
            if memo is not None and key not in self.validated:
                canonical, parent_stamp, canonical_stamp, names = memo
                current_canonical = parent if str(canonical) == key else self._lstat(canonical)
                self._require(current_canonical, directory=True)
                if (self._stamp(parent) != parent_stamp or self._stamp(current_canonical) != canonical_stamp
                        or str(self._original(raw.parent)) != str(canonical)):
                    self.parents.pop(key)
                    memo = None
                    count("resident.loaded.path_normalization.parent_cache_invalidations", 1)
                else:
                    self.validated.add(key)
            if memo is not None:
                canonical, parent_stamp, canonical_stamp, names = memo
                name = names.get(raw.name.casefold())
                # Case/8.3 aliases retain the original Windows resolver; only
                # the exact enumerated leaf spelling can use a parent proof.
                if name is None or name != raw.name:
                    raise _PathMemoUnavailable()
                candidate = canonical / name
                canonical_file = raw_file if str(candidate) == str(raw) else self._lstat(candidate)
                self._require(canonical_file)
                if self._stamp(canonical_file) != self._stamp(raw_file):
                    raise _PathMemoUnavailable()
                count("resident.loaded.path_normalization.parent_cache_hits", 1)
                self.used[key] = memo
                return candidate
        except (OSError, ValueError, _PathMemoUnavailable):
            self._disable(key, "missing_or_identity_unproved")
            return self._original(raw)

        count("resident.loaded.path_normalization.parent_cache_misses", 1)
        resolved = self._original(raw)
        try:
            canonical = resolved.parent
            canonical_before = parent if str(canonical) == key else self._lstat(canonical)
            self._require(canonical_before, directory=True)
            if self._stamp(canonical_before) != self._stamp(parent):
                raise _PathMemoUnavailable()
            names = self._names(raw.parent)
            name = names.get(raw.name.casefold())
            if name is None or name != raw.name or str(canonical / name) != str(resolved):
                raise _PathMemoUnavailable()
            parent_after = self._lstat(raw.parent)
            canonical_after = parent_after if str(canonical) == key else self._lstat(canonical)
            self._require(parent_after, directory=True)
            self._require(canonical_after, directory=True)
            resolved_file = raw_file if str(resolved) == str(raw) else self._lstat(resolved)
            self._require(resolved_file)
            if (self._stamp(parent_after) != self._stamp(parent) or
                    self._stamp(canonical_after) != self._stamp(canonical_before) or
                    self._stamp(resolved_file) != self._stamp(raw_file)):
                raise _PathMemoUnavailable()
            memo = (canonical, self._stamp(parent_after), self._stamp(canonical_after), names)
            self.parents[key] = memo
            self.used[key] = memo
            self.validated.add(key)
        except (OSError, ValueError, _PathMemoUnavailable):
            self._disable(key, "unstable_parent_or_name")
        return resolved

    def verify(self):
        with span("resident.loaded.parent_memo_final_validation"):
            for key, memo in self.used.items():
                count("resident.loaded.path_normalization.parent_final_checks", 1)
                canonical, parent_stamp, canonical_stamp, names = memo
                try:
                    raw_parent = Path(key)
                    parent = self._lstat(raw_parent)
                    current_canonical = parent if str(canonical) == key else self._lstat(canonical)
                    self._require(parent, directory=True)
                    self._require(current_canonical, directory=True)
                    if (self._stamp(parent) != parent_stamp or
                            self._stamp(current_canonical) != canonical_stamp or
                            str(self._original(raw_parent)) != str(canonical) or
                            self._names(raw_parent) != names):
                        raise _PathMemoUnavailable()
                except (OSError, ValueError, RuntimeError, _PathMemoUnavailable) as exc:
                    raise ResidentEnvironmentChanged("枚举期间模块目录身份或名称发生变化，必须重建会话：%s" % key) from exc


class ResidentEnvironment:
    def __init__(self, runtime_root, source_root, shared_root, overlay_root, *, local_source=None):
        self.runtime_root = Path(runtime_root).resolve()
        self.source_root = Path(source_root).resolve()
        self.shared_root = Path(shared_root).resolve()
        self.overlay_root = Path(overlay_root).resolve()
        self.local_source = local_source
        self.module_roots = (self.runtime_root, self.overlay_root, Path(__file__).resolve().parent)
        self.files = {}
        self.resources = set()
        self._path_resolver = _EnumerationPathResolver()
        self._resource_hashes = {}
        self._loaded_snapshot = None
        self._loaded_paths = set()
        self._loaded_module_paths = {}
        self._loaded_library_paths = {}
        self._loaded_executable = None

    def _within(self, path, roots):
        for root in roots:
            try:
                path.relative_to(root)
                return True
            except ValueError:
                pass
        return False

    def _resource_hash(self, path):
        path = Path(path).resolve()
        token = file_change_token(path)
        previous = self._resource_hashes.get(path)
        if token is not None and previous is not None and previous[0] == token:
            count("resident.resources.hash_cache_hits", 1)
            return previous[1]
        count("resident.resources.hash_cache_misses", 1)
        digest = file_hash(path)
        if token is not None and file_change_token(path) == token:
            self._resource_hashes[path] = (token, digest)
        else:
            self._resource_hashes.pop(path, None)
        return digest

    @timed("resident.resources")
    def _resource_files(self):
        from .language_resources import language_environment, verify_language_resources
        # Presence and fixed digests are checked each request. Only actual SHA
        # results bound to an unchanged Windows file token can be reused.
        with span("resident.resources.language_gate"):
            env = language_environment(self.source_root, self.shared_root, local_source=self.local_source)
            verify_language_resources(self.source_root, hash_provider=self._resource_hash, local_source=self.local_source)
        result = set()
        g2pw = self.shared_root / "GPT_SoVITS/text/G2PWModel"
        required = ("g2pW.onnx", "config.py", "POLYPHONIC_CHARS.txt", "MONOPHONIC_CHARS.txt",
                    "bopomofo_to_pinyin_wo_tune_dict.json", "char_bopomofo_dict.json")
        with span("resident.resources.g2pw"):
            count("resident.resources.g2pw.required_files", len(required))
            for name in required:
                path = g2pw / name
                if not path.is_file() or not path.stat().st_size:
                    raise ResidentEnvironmentChanged("会话语言资源缺失，不能复用旧前端：%s" % path)
            for path in g2pw.iterdir():
                count("resident.resources.g2pw.enumerated_entries", 1)
                if path.is_file() and (path.suffix.lower() in (".onnx", ".py", ".txt", ".json") or path.name == "version"):
                    result.add(path.resolve())
        directories = [Path(value) for value in env.get("NLTK_DATA", "").split(os.pathsep) if value]
        if env.get("OPEN_JTALK_DICT_DIR"):
            directories.append(Path(env["OPEN_JTALK_DICT_DIR"]))
        with span("resident.resources.language_data_walk"):
            count("resident.resources.language_data.roots", len(directories))
            for directory in directories:
                for path in directory.rglob("*"):
                    count("resident.resources.language_data.enumerated_entries", 1)
                    if path.is_file() and "__pycache__" not in path.parts and path.suffix.lower() not in (".log", ".pyc"):
                        result.add(path.resolve())
        # Frontends also load data outside Python source modules. Keep the
        # existing bundled dictionaries/G2p_en checkpoint in this same gate.
        site = self.runtime_root / "Lib/site-packages"
        with span("resident.resources.site_data"):
            for relative in ("jieba/dict.txt", "jieba/analyse/idf.txt", "jieba_fast/dict.txt",
                             "jieba_fast/analyse/idf.txt", "g2p_en/checkpoint20.npz"):
                count("resident.resources.site_data.checked_paths", 1)
                path = site / relative
                if path.is_file():
                    result.add(path.resolve())
        with span("resident.resources.overlay_walk"):
            for path in self.overlay_root.rglob("*"):
                count("resident.resources.overlay.enumerated_entries", 1)
                if path.is_file() and path.suffix.lower() in (".txt", ".json", ".yaml", ".yml") and "__pycache__" not in path.parts:
                    result.add(path.resolve())
        count("resident.resources.unique_output_files_per_call_sum", len(result))
        return result

    @timed("resident.loaded")
    def _loaded_files(self, *, reuse=False):
        from .portable_runtime import native_library_paths
        with span("resident.loaded.observe_sources"):
            descriptors = []
            modules = list(sys.modules.values())
            for module in modules:
                value = getattr(module, "__file__", None)
                if not value:
                    continue
                spec = getattr(module, "__spec__", None)
                archives = tuple(str(archive) for loader in (getattr(spec, "loader", None),
                                 getattr(module, "__loader__", None))
                                 if (archive := getattr(loader, "archive", None)))
                descriptors.append((str(value), getattr(spec, "origin", None), archives))
            count("resident.loaded.observed_modules", len(modules))
        libraries = None
        if reuse:
            # The reuse fast path needs the whole snapshot up front to skip resolution.
            libraries = native_library_paths(only_ml=False)
            count("resident.loaded.observed_native_libraries", len(libraries))
            snapshot = (tuple(descriptors), tuple(libraries), sys.executable)
            if snapshot == self._loaded_snapshot:
                count("resident.loaded.unchanged_snapshot", 1)
                return self._loaded_paths.copy()
        result = set()
        resolver = self._path_resolver
        resolver.begin()
        module_paths = self._loaded_module_paths.copy() if reuse else {}
        library_paths = self._loaded_library_paths.copy() if reuse else {}
        executable = (self._loaded_executable[1] if reuse and self._loaded_executable is not None
                      and self._loaded_executable[0] == sys.executable else resolver.resolve(sys.executable))
        with span("resident.loaded.modules"):
            count("resident.loaded.modules.input_count", len(modules))
            for descriptor in descriptors:
                if descriptor in module_paths:
                    count("resident.loaded.modules.descriptor_cache_hits", 1)
                    tracked = module_paths[descriptor]
                    if tracked is not None:
                        result.add(tracked)
                    continue
                value, origin, archives = descriptor
                count("resident.loaded.modules.paths_resolved", 1)
                path = resolver.resolve(value)
                tracked = None
                if self._within(path, self.module_roots):
                    count("resident.loaded.modules.within_roots", 1)
                    if origin == "frozen":
                        # CPython frozen stdlib may report a nonexistent Lib/*.py
                        # source path. Its implementation is in the Python DLL.
                        binary = self.runtime_root / ("python%s%s.dll" % sys.version_info[:2])
                        tracked = binary if binary.is_file() else executable
                    else:
                        # zipimport can use .egg or any filename, not only .zip. Its
                        # loader names the actual container behind a virtual __file__.
                        # Track a missing container too, so capture fails closed rather
                        # than dropping an already imported module from the identity.
                        for archive in archives:
                            count("resident.loaded.modules.archive_paths_resolved", 1)
                            candidate = resolver.resolve(archive)
                            if not candidate.is_dir():
                                tracked = candidate
                                break
                        if tracked is None:
                            # Retain the embedded-stdlib fallback when loader metadata is
                            # absent. Directory eggs and ordinary source stay source files.
                            archives = [parent for parent in path.parents if parent.suffix.lower() == ".zip" and parent.is_file()]
                            tracked = archives[0] if archives else path
                module_paths[descriptor] = tracked
                if tracked is not None:
                    result.add(tracked)
        if libraries is None:
            # Observe native libraries after the module proof so the fail-closed
            # enumeration window keeps its original ordering: directory changes
            # introduced while observing sources are caught by resolver.verify().
            libraries = native_library_paths(only_ml=False)
            count("resident.loaded.observed_native_libraries", len(libraries))
        # Include loaded BLAS/OpenMP/runtime DLLs, not merely named CUDA DLLs.
        with span("resident.loaded.native_libraries"):
            count("resident.loaded.native_libraries.input_count", len(libraries))
            for value in libraries:
                if value in library_paths:
                    count("resident.loaded.native_libraries.descriptor_cache_hits", 1)
                    tracked = library_paths[value]
                    if tracked is not None:
                        result.add(tracked)
                    continue
                count("resident.loaded.native_libraries.paths_resolved", 1)
                path = resolver.resolve(value)
                name = path.name.lower()
                tracked = path if (self._within(path, (self.runtime_root, self.shared_root)) or
                                   any(token in name for token in ("cuda", "cudnn", "cublas", "nvrtc"))) else None
                library_paths[value] = tracked
                if tracked is not None:
                    result.add(tracked)
        result.add(executable)
        resolver.verify()
        snapshot = (tuple(descriptors), tuple(libraries), sys.executable)
        self._loaded_module_paths, self._loaded_library_paths = module_paths, library_paths
        self._loaded_executable = sys.executable, executable
        self._loaded_snapshot, self._loaded_paths = snapshot, result.copy()
        count("resident.loaded.unique_output_files_per_call_sum", len(result))
        return result

    @staticmethod
    def _stat(path):
        count("resident.stat.calls", 1)
        try:
            info = path.stat()
        except (FileNotFoundError, NotADirectoryError):
            info = None
        if info is None or not stat.S_ISREG(info.st_mode):
            raise ResidentEnvironmentChanged("驻留环境文件已丢失，必须重建会话：%s" % path)
        return info.st_size, info.st_mtime_ns

    @timed("resident.environment.verify")
    def verify(self):
        resources = self._resource_files()
        if self.files and resources != self.resources:
            changed = sorted(str(path) for path in resources ^ self.resources)
            raise ResidentEnvironmentChanged("会话语言资源集合已变化，已拒绝旧参考缓存：%s" % ", ".join(changed[:3]))
        with span("resident.environment.verify_metadata"):
            count("resident.environment.verify_metadata.files", len(self.files))
            for value, row in self.files.items():
                try:
                    current = self._stat(Path(value))
                except OSError as exc:
                    raise ResidentEnvironmentChanged("驻留环境文件不可读取：%s：%s" % (value, exc))
                if current != (row["size"], row["mtime_ns"]):
                    raise ResidentEnvironmentChanged("驻留模块、DLL或语言资源已变化，必须重建会话：%s" % value)
        return True

    @timed("resident.environment.capture")
    def capture(self):
        if self.files:
            self.verify()
        resources = self._resource_files()
        loaded = self._loaded_files()
        self._capture_files(resources | loaded, resources)
        self.resources = resources
        return self.info()

    def _capture_files(self, paths, resources):
        with span("resident.environment.capture_files"):
            measurement = current()
            pending = []

            def save(path, size, mtime, digest):
                if self._stat(path) != (size, mtime):
                    raise ResidentEnvironmentChanged("记录会话身份时文件发生变化：%s" % path)
                self.files[str(path)] = {"size": size, "mtime_ns": mtime, "sha256": digest,
                    "role": "language_resource" if path in resources else "loaded_module_or_library"}

            # The few large native binaries dominate SHA time; leave small
            # modules and the resource hash cache on the owning thread.
            with ThreadPoolExecutor(max_workers=4) as pool:
                for path in sorted(paths):
                    if str(path) in self.files:
                        count("resident.environment.capture_files.existing", 1)
                        continue
                    count("resident.environment.capture_files.new", 1)
                    size, mtime = self._stat(path)
                    count("resident.environment.capture_files.expected_hash_bytes", size)
                    if path not in resources and size >= 8 * 1024 * 1024:
                        pending.append((path, size, mtime, pool.submit(_capture_module_hash, path, measurement is not None)))
                    else:
                        digest = self._resource_hash(path) if path in resources else file_hash(path)
                        save(path, size, mtime, digest)
                for path, size, mtime, future in pending:
                    digest, sample = future.result()
                    if sample is not None:
                        measurement.hash_read(sample["bytes_read"], sample["read_calls"], sample["seconds"])
                    save(path, size, mtime, digest)

    @timed("resident.environment.capture_new_loaded")
    def capture_new_loaded(self):
        loaded = self._loaded_files(reuse=True)
        added = {path for path in loaded if str(path) not in self.files}
        if not added:
            count("resident.environment.capture_new_loaded.unchanged", 1)
            return None
        self._capture_files(added, self.resources)
        return self.info()

    @property
    def loaded_native_libraries(self):
        return self._loaded_snapshot[1]

    @timed("resident.environment.info")
    def info(self):
        return {"schema_version": 1, "fingerprint": object_hash(self.files), "files": self.files.copy(),
                "file_count": len(self.files), "language_resource_count": len(self.resources),
                "verification": "captured SHA-256 plus conservative size/mtime gate each request; resource presence and fixed SHA checked each request, reusing actual resource hashes only with unchanged Windows file tokens"}
