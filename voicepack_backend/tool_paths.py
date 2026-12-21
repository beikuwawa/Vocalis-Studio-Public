"""Application-owned tool locations and portable model references (Python 3.9).

Audio/project paths are deliberately not handled here. No environment variable
can redirect the production GSV runtime. Tests inject an explicit application
root with ``override_tool_paths`` or pass a ``ToolPaths`` instance.
"""
# 本文件必须能在旧 3.9 GSV 运行时里被 `worker.py` import：`tuple | None` 这类 PEP 604
# 写法在 3.9 的**定义期**就报 TypeError（2026-10-27 全量套件 test_asr_backend 实测打断
# 整条 worker import 链）。这一句让注解延迟求值，运行期行为不变。
from __future__ import annotations

import copy
import ntpath
import os
import sys
from contextlib import contextmanager
from pathlib import Path

from .storage import MANIFEST_JSON_BYTES, object_hash, read_json


# Original builtin location of the old GSV tree. It exists only so model references saved by
# projects created before the copy manifest existed can be made portable again; a normal
# deployment is already covered by _historical_builtin_roots, which reads the copy manifest.
#
# No machine layout is compiled in. A deployment that still needs the old location sets
# VOICEWT_LEGACY_GSV_ROOT; this variable fills only that one compatibility mapping and cannot
# redirect the production runtime (still true: see the module docstring). When it is unset the
# value is a system-derived placeholder that cannot exist on disk, so the legacy mapping is
# inactive instead of silently pointing at someone's disk. It stays absolute on purpose:
# callers build candidate paths by joining onto it and managed_relative only rewrites
# absolute references, so a relative placeholder would silently disable those callers too.
LEGACY_GSV_ROOT_ENV = "VOICEWT_LEGACY_GSV_ROOT"
_LEGACY_GSV_ROOT_NAME = "__voicewt_legacy_gsv_root_unset__"
_LEGACY_GSV_ROOT_UNSET = Path(Path.home().anchor or "/") / _LEGACY_GSV_ROOT_NAME
_legacy_gsv_override = os.environ.get(LEGACY_GSV_ROOT_ENV, "").strip()
LEGACY_GSV_ROOT = Path(_legacy_gsv_override) if _legacy_gsv_override else _LEGACY_GSV_ROOT_UNSET
MODEL_PATH_KEYS = ("pretrained_g", "pretrained_d", "pretrained_gpt", "bert_path", "ssl_path",
                   "model_path", "funasr_path", "vad_path", "punc_path")

# Release modules live directly below the shipped runtime, including when an
# external interpreter opens one of the tagged worker bytecode files.
_MODULE_ROOT = Path(__file__).resolve().parents[1]
PACKAGED_RUNTIME = _MODULE_ROOT if __file__.endswith(".pyc") and _MODULE_ROOT.name == "runtime" else None


class ToolPaths:
    def __init__(self, app_root=None):
        if app_root is None:
            if PACKAGED_RUNTIME is not None:
                app_root = PACKAGED_RUNTIME.parent
            else:
                app_root = Path(sys.executable).parent if getattr(sys, "frozen", False) else _MODULE_ROOT
        self.app_root = Path(app_root).resolve()
        self.resource_root = (PACKAGED_RUNTIME if PACKAGED_RUNTIME is not None and self.app_root == PACKAGED_RUNTIME.parent
                              else self.app_root)

    @property
    def tool_dir(self):
        if self.resource_root != self.app_root:
            from .application_paths import get_app_paths
            return get_app_paths().data_dir / "tool"
        return self.app_root / "tool"

    @property
    def gsv_root(self):
        state = self.optional_gsv_state()
        if state is not None:
            if state.get("enabled") and state.get("active") and state.get("bindings", {}).get("gsv_root"):
                # Installation already validates the independent source trust
                # and receipt. Model workers retain the existing exact source,
                # runtime and weight checks; UI path reads do not hash GBs.
                return Path(state["bindings"]["gsv_root"])
            # An explicit disable/uninstall must not silently execute a former
            # inline copy. Absence of a registry alone preserves old installs.
            return self.tool_dir / "packages" / "_disabled" / "gsv"
        return self.tool_dir / "gsv"

    @property
    def packages_root(self):
        return self.tool_dir / "packages"

    def protected_directories(self, names):
        if self.app_root == self.resource_root:
            return [self.app_root / name for name in names]
        # The same protected data lives at different paths in the unpacked ZIP.
        roots = []
        for name in names:
            if name == ".venv":
                roots.append(self.resource_root / "python")
            elif name.startswith("."):
                roots.append(self.app_root / name)
            else:
                roots.append(self.resource_root / name)
                if name == "tool":
                    roots.append(self.tool_dir)
        return roots

    @property
    def tool_trust_path(self):
        return self.resource_root / "packaging" / "tool_trust.json"

    def optional_gsv_state(self):
        """Return a registered decision, including explicit disabled states.

        No directory discovery or executable probing occurs in the GUI. A
        malformed existing registry fails closed instead of reviving inline
        GSV. No registry means the pre-package built-in route is unchanged.
        """
        cache_key = (str(self.packages_root), str(self.tool_trust_path))
        stamp = (_registry_stamp(self.packages_root / "registry.json"),
                 _registry_stamp(self.tool_trust_path))
        cached = _GSV_STATE_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            return copy.deepcopy(cached[1])   # 与 read_registered_tools 元数据缓存同惯例：防共享突变
        state = self._read_gsv_state()
        _GSV_STATE_CACHE[cache_key] = (stamp, copy.deepcopy(state))
        return state

    def _read_gsv_state(self):
        from .tool_packages import read_registered_tools
        try:
            report = read_registered_tools(self.packages_root,
                trusted_sources=self.tool_trust_path, verify_files=False)
        except (OSError, ValueError, TypeError) as exc:
            return {"registered": True, "enabled": False, "active": None,
                    "reason": "可选工具注册记录不可用；未回退内置副本：" + str(exc)}
        return report.get("tools", {}).get("vocalis.gsv")

    def _registered_runtime(self, profile):
        state = self.optional_gsv_state()
        if state is None:
            return profile
        if not state.get("enabled") or not state.get("active") or not state.get("trusted"):
            raise ValueError(state.get("reason") or "GSV可选组件已禁用")
        if profile is None or Path(state["python"]).resolve() != profile.python.resolve():
            raise ValueError("此GSV适配包必须使用已批准统一环境；未执行包内任意入口或回退旧解释器")
        return profile

    @property
    def runtime_python(self):
        from .bundles import resolve_bundle
        return resolve_bundle().runtime_python

    @property
    def ffmpeg(self):
        from .runtime_profile import resolve_runtime
        profile = resolve_runtime(self.gsv_root)
        return profile.ffmpeg if profile is not None else self.gsv_root / "runtime" / "ffmpeg.exe"

    @property
    def ffprobe(self):
        from .runtime_profile import resolve_runtime
        profile = resolve_runtime(self.gsv_root)
        return profile.ffprobe if profile is not None else self.gsv_root / "runtime" / "ffprobe.exe"

    @property
    def export_ffmpeg(self):
        """Isolated export/preview binary; no fallback to the old GSV build."""
        return self.export_ffmpeg_dir / "ffmpeg.exe"

    @property
    def export_ffmpeg_dir(self):
        return self.resource_root / "tool" / "ffmpeg"

    @property
    def export_ffprobe(self):
        return self.export_ffmpeg.with_name("ffprobe.exe")

    @property
    def models_root(self):
        return self.gsv_root / "tools" / "asr" / "models"

    def bundle(self, version=None, bundle_id=None):
        """Select executable sources without changing shared model locations."""
        from .bundles import resolve_bundle
        return resolve_bundle(version, bundle_id=bundle_id)


_test_paths = None
_default_paths: dict = {}
_alias_cache_key = None
_alias_cache_roots = ()


def get_tool_paths():
    """默认实例记忆化，但**键是决定 `app_root` 的真实输入**（B2 热路径）。

    `ToolPaths.__init__` 唯一的成本是 `Path(app_root).resolve()`——本机实测单次 0.92ms，
    而打开一次项目的输入检查要新建 50+ 个实例（本文件下方注释记录了 2026-10-25 的
    同一观测）。但 `app_root` **不是进程常量**：它由 `sys.frozen` 与 `sys.executable`
    推出，而便携 CLI 与安装器的测试会在运行期改这两个值模拟冻结包
    （`tests/test_portable_cli_roots.py`）——把它们当恒定，被测模块就会拿回真实仓库根。
    键只读两个属性，不产生任何 IO；生产进程里实际只有 1 个键。

    注入语义不变：`override_tool_paths`（51 处测试与 Qt 后台预检共用）设置的
    `_test_paths` 永远优先，测试桩不会拿到任何默认实例。
    """
    if _test_paths is not None:
        return _test_paths
    key = (bool(getattr(sys, "frozen", False)), sys.executable)
    instance = _default_paths.get(key)
    if instance is None:
        instance = ToolPaths()
        _default_paths[key] = instance
    return instance


# optional_gsv_state 的结果级缓存：{(packages_root, trust): (指纹, state)}。指纹取
# registry.json 与 trust 文件的 (mtime_ns, size)——组件安装/卸载/激活都必然改写
# registry.json（mtime 失效），GUI 进程内其余派生只读。read_registered_tools 自带的
# 元数据缓存键计算本身要对每个 active 版本 stat 安装目录（热态 ~4-5ms/次），而
# gsv_root 是每次访问都现读的 property——打开项目的输入检查一次要新建 50+ 个
# ToolPaths 并触发 60+ 次这样的解析（2026-10-25 静态复核实测每遍 ~240ms、每次
# 打开跑两遍）。本缓存让热路径完全绕开注册表重读。测试桩（_test_paths）不经
# 此路径；安装器是独立进程，写 registry 后本进程按指纹自动失效。
_GSV_STATE_CACHE: dict = {}


def _registry_stamp(path) -> tuple | None:
    import os as _os

    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return (stat.st_mtime_ns, stat.st_size)


def require_optional_gsv_execution(bundle, kind, version=None):
    """Known host adapter only; never launch an arbitrary package entry.

    Package installation is independently source-authorized and verifies every
    byte. Before launching its runtime, the existing app-pinned profile checks
    the executable/DLL/_pth. Source/model/task gates continue in the worker.
    Missing optional tools affect model actions, never ordinary project I/O.
    """
    state = require_optional_gsv_runtime(bundle)
    if state is None:
        return
    if kind not in state.get("capabilities", ()) or kind != "asr" and version not in state.get("versions", ()):
        raise ValueError("已注册GSV适配包没有声明本次版本／任务能力")


def require_optional_gsv_runtime(bundle):
    """Execution gate also used by non-task device probes, never a UI query."""
    paths = get_tool_paths()
    state = paths.optional_gsv_state()
    if state is None:
        return None
    if (not state.get("enabled") or not state.get("active") or not state.get("trusted")
            or state.get("bindings", {}).get("adapter") != "vocalis.gsv.v1"):
        raise ValueError(state.get("reason") or "GSV可选组件不可用")
    if Path(state["bindings"]["gsv_root"]).resolve() != bundle.shared_root.resolve():
        raise ValueError("冻结请求不属于当前已注册GSV组件；未回退其他组件")
    from .runtime_profile import resolve_runtime
    profile = paths._registered_runtime(resolve_runtime(bundle.shared_root))
    # Qt's current Windows CreateProcess route cannot launch an executable at
    # MAX_PATH, and native dependencies can be deeper than python.exe. This
    # is a launch/load-chain limit, not an NTFS storage limitation.
    from .tool_packages import validate_windows_runtime_path
    native_paths = (profile.directory / relative for relative in getattr(profile, "files", {})
                    if Path(relative).suffix.lower() in {".dll", ".pyd", ".exe"})
    validate_windows_runtime_path(profile.python, native_paths=native_paths)
    return state


@contextmanager
def override_tool_paths(app_root):
    """Explicit scoped injection, shared with Qt's background preflight threads."""
    global _test_paths
    previous = _test_paths
    _test_paths = app_root if isinstance(app_root, ToolPaths) else ToolPaths(app_root)
    try:
        yield _test_paths
    finally:
        _test_paths = previous


def _historical_builtin_roots(paths):
    """Classify saved refs after moving the app; execution proves bytes later.

    The full copy manifest may be large. Cache its immutable root metadata by
    file stat rather than rebuilding the backend's per-file proof in UI calls.
    """
    global _alias_cache_key, _alias_cache_roots
    manifest = paths.tool_dir / "component_manifest.json"
    from .source_baselines import LEGACY_BASELINE_NAMES, legacy_baselines
    try:
        baseline_paths = [Path(__file__).with_name(name) for name in LEGACY_BASELINE_NAMES]
        stat = manifest.stat()
        baseline_stats = tuple((str(path), path.stat().st_size, path.stat().st_mtime_ns)
                               for path in baseline_paths if path.is_file())
        key = (str(manifest.resolve()), stat.st_size, stat.st_mtime_ns,
               baseline_stats)
        if key == _alias_cache_key:
            return _alias_cache_roots
        document = read_json(manifest, limit=MANIFEST_JSON_BYTES)
        fingerprints = {entry[2] for entry in legacy_baselines()}
        target = document.get("target_root")
        root = ntpath.normpath(target) if isinstance(target, str) else ""
        parts = tuple(part.casefold() for part in root.replace("\\", "/").split("/"))
        valid = (document.get("schema_version") == 1 and document.get("component") == "gsv"
                 and document.get("source_fingerprint") in fingerprints
                 and isinstance(document.get("files"), dict) and bool(document["files"])
                 and ntpath.isabs(root) and parts[-2:] == ("tool", "gsv"))
        roots = (root,) if valid else ()
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ()
    _alias_cache_key, _alias_cache_roots = key, roots
    return roots


def managed_relative(value, paths=None):
    """Make only known managed absolute GSV paths portable; preserve custom refs."""
    if not value:
        return value
    raw = str(value)
    paths = paths or get_tool_paths()
    # ntpath accepts both separators and drive letters on either app runtime.
    normalized = ntpath.normpath(raw)
    if not ntpath.isabs(normalized):
        return raw
    roots = (paths.gsv_root, LEGACY_GSV_ROOT)
    # Custom paths normally do not resemble an old builtin location. Avoid
    # reading the large copy manifest for those ordinary external models.
    for root in roots:
        managed = ntpath.normpath(str(root))
        try:
            relative = ntpath.relpath(normalized, managed)
        except ValueError:  # Different drives are external/custom paths.
            continue
        if relative == ".":
            return "."
        if relative != ".." and not relative.startswith(".." + ntpath.sep):
            return relative.replace("\\", "/")
    if "/tool/gsv" in normalized.replace("\\", "/").casefold():
        for root in _historical_builtin_roots(paths):
            try:
                relative = ntpath.relpath(normalized, root)
            except ValueError:
                continue
            if relative == ".":
                return "."
            if relative != ".." and not relative.startswith(".." + ntpath.sep):
                return relative.replace("\\", "/")
    return raw


# resolve_tool_reference 的结果缓存：{(value, gsv_root): 解析文本}。纯函数——
# 输出只由引用文本与 gsv_root 决定；慢在 Path.resolve() 的 Windows 规范化调用
# （~2ms/次）。输入检查一次构建 6 份 payload × 8 个模型键 = 60+ 次重复解析同一
# 批路径（2026-10-25 实测 ~130ms/遍，每次打开跑两遍）。测试桩 gsv_root 不同则
# 键自然区分；resolve 的规范化形式在本进程生命周期内视为稳定（执行前 worker
# 仍会校验真实路径）。
_TOOL_REFERENCE_CACHE: dict = {}
# gsv_root 文本的指纹缓存：{packages_root: (指纹, root文本)}。热路径每次走
# ToolPaths.gsv_root property 都要重算 optional_gsv_state（含指纹 stat 与 state
# 深拷贝，~1-2ms/次）；60 次重复解析省到只剩失效检测的两次 stat。
_GSV_ROOT_TEXT_CACHE: dict = {}


def _gsv_root_text(paths) -> str:
    cache_key = str(paths.packages_root)
    stamp = (_registry_stamp(paths.packages_root / "registry.json"),
             _registry_stamp(paths.tool_trust_path))
    cached = _GSV_ROOT_TEXT_CACHE.get(cache_key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    root_text = str(paths.gsv_root)
    _GSV_ROOT_TEXT_CACHE[cache_key] = (stamp, root_text)
    return root_text


def resolve_tool_reference(value, paths=None):
    """Resolve a model reference for execution, keeping external paths intact."""
    if not value:
        return ""
    paths = paths or get_tool_paths()
    root_text = _gsv_root_text(paths)
    cache_key = (str(value), root_text)
    cached = _TOOL_REFERENCE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    reference = managed_relative(value, paths)
    if ntpath.isabs(str(reference)):
        resolved = str(reference)
    else:
        resolved = str((Path(root_text) / str(reference).replace("\\", "/")).resolve())
    _TOOL_REFERENCE_CACHE[cache_key] = resolved
    return resolved


def portable_model_paths(values, paths=None):
    """Copy a profile, converting only its explicitly named model path fields."""
    result = dict(values)
    for key in MODEL_PATH_KEYS:
        if key in result and isinstance(result[key], str):
            result[key] = managed_relative(result[key], paths)
    return result


def resolve_models(values, paths=None, *, shared_root=None):
    result = dict(values)
    for key in MODEL_PATH_KEYS:
        if key in result:
            value = result[key]
            if shared_root is None:
                result[key] = resolve_tool_reference(value, paths)
            elif value and not (ntpath.isabs(str(value)) or Path(value).is_absolute()):
                result[key] = str((Path(shared_root) / str(value).replace("\\", "/")).resolve())
    return result
