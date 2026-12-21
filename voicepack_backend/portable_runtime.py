"""Process-local native DLL paths and diagnostics; no model imports."""

import ctypes
import ntpath
import os
import sys
from pathlib import Path

_handles = []
_directories = []


def isolate_source_imports(local_source):
    if local_source is None:
        return
    # Some portable interpreters append their whole model tree through a .pth.
    # Allow third-party packages from the selected interpreter and GSV code
    # only after the caller installs the privately audited overlay.
    app_root = Path(__file__).resolve().parent.parent
    roots = (Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve())
    paths = []
    for value in sys.path:
        if not value:
            continue
        path = Path(value).resolve()
        if path == app_root or any(path.is_relative_to(root) for root in roots):
            paths.append(value)
    sys.path[:] = paths


def _cpufast_directories(root):
    """CPUFast 源码包自带 venv：只用包内目录，不混入全局统一运行时的 torch/CUDA DLL。"""
    root = Path(root).resolve()
    runtime = root / "runtime"
    return [runtime, runtime / "Lib/site-packages/torch/lib",
            runtime / "Lib/site-packages/ctranslate2"]


def _is_cpufast(root):
    from .bundles import CPUFAST_BUNDLE
    root = Path(root).resolve()
    return root.name == CPUFAST_BUNDLE and root.parent.name == "bundles"


def runtime_directories(root, *, local_source=None, standalone=False):
    if standalone:
        runtime = Path(root)
        site = runtime / "Lib/site-packages"
        return [runtime, runtime / "cuda/bin", site / "torch/lib", site / "ctranslate2", site / "av.libs"]
    if local_source is not None:
        from .local_gsv import local_runtime_directories
        return local_runtime_directories(local_source)
    root = Path(root).resolve()
    if _is_cpufast(root):
        return _cpufast_directories(root)
    from .runtime_profile import resolve_runtime
    profile = resolve_runtime(root)
    runtime = profile.runtime_dir if profile is not None else root / "runtime"
    return [runtime, runtime / "Lib/site-packages/torch/lib",
            runtime / "Lib/site-packages/ctranslate2"]


def runtime_path(root, inherited="", *, local_source=None, standalone=False):
    if local_source is not None or standalone:
        system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
        if os.name == "nt" and not system_root:
            raise ValueError("本地 GSV 缺少 Windows 系统目录，不能继承其它 Python 的 DLL 搜索路径。")
        system = Path(system_root) if system_root else None
        system_paths = [system / "System32", system] if system is not None else []
        paths = runtime_directories(root, local_source=local_source, standalone=standalone) + system_paths
        return os.pathsep.join(dict.fromkeys(str(path) for path in paths if path.is_dir()))
    if _is_cpufast(root):
        # 与统一运行时同口径：不继承 GUI 进程的 PATH（可能含别的 Python 的
        # BLAS/CUDA DLL），只用包内 DLL 目录 + Windows 系统目录；FFmpeg 走绝对路径。
        system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
        if not system_root:
            raise ValueError("CPUFast运行环境缺少Windows系统目录，已阻止继承其他运行库路径")
        system = Path(system_root)
        operating_system = [system / "System32", system, system / "System32/Wbem",
                            system / "System32/WindowsPowerShell/v1.0"]
        return os.pathsep.join([str(path) for path in runtime_directories(root) if path.is_dir()] +
                              [str(path) for path in operating_system if path.is_dir()])
    from .runtime_profile import resolve_runtime
    profile = resolve_runtime(root)
    if profile is not None:
        # The verified single-runtime profile must never borrow Conda/another
        # Python's BLAS, SVML or CUDA DLLs from the GUI's inherited environment.
        # FFmpeg utilities are invoked by absolute path, not found through PATH.
        system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
        if not system_root:
            raise ValueError("统一GSV运行环境缺少Windows系统目录，已阻止继承其他运行库路径")
        system = Path(system_root)
        operating_system = [system / "System32", system, system / "System32/Wbem",
                            system / "System32/WindowsPowerShell/v1.0"]
        return os.pathsep.join([str(path) for path in runtime_directories(root) if path.is_dir()] +
                              [str(path) for path in operating_system if path.is_dir()])
    from .tool_paths import LEGACY_GSV_ROOT
    previous = [LEGACY_GSV_ROOT.absolute()]
    from .bundles import source_bundle, V5_BUNDLE
    bundle = source_bundle(root)
    if bundle.bundle_id == V5_BUNDLE:
        # Never mix the old torch/CT2 DLL directories into a new Python worker.
        # FFmpeg is invoked by its absolute shared utility path instead.
        previous.append(bundle.shared_root)
    manifest = Path(root).resolve().parent / "component_manifest.json"
    if manifest.is_file():
        from .relocation import ComponentProof
        proof = ComponentProof(root)
        previous.extend(old for old in (proof.source, proof.historical_target) if old != proof.root)
    retained = []
    path_module = ntpath if os.name == "nt" else os.path
    previous_names = [path_module.normcase(path_module.abspath(str(old))) for old in previous]
    for raw in inherited.split(os.pathsep):
        if not raw:
            continue
        # PATH can contain inaccessible WindowsApps reparse directories. A
        # lexical boundary check removes old tool entries without opening any
        # unrelated directory or resolving its links.
        name = path_module.normcase(path_module.abspath(raw.strip('"')))
        if not any(name == old or name.startswith(old.rstrip(path_module.sep) + path_module.sep)
                   for old in previous_names):
            retained.append(raw)
    return os.pathsep.join([str(path) for path in runtime_directories(root) if path.is_dir()] + retained)


def install_dll_directories(root, *, local_source=None, standalone=False):
    if os.name == "nt":
        if standalone and (Path(root) / "cuda/bin").is_dir():
            # The component probe and the worker can both invoke native LoadLibrary by name.
            os.environ["PATH"] = runtime_path(root, standalone=True)
        for directory in runtime_directories(root, local_source=local_source, standalone=standalone):
            if directory.is_dir() and str(directory) not in _directories:
                _handles.append(os.add_dll_directory(str(directory)))
                _directories.append(str(directory))
    return list(_directories)


def _ml_library_paths(paths):
    tokens = ("torch", "cuda", "cudnn", "cublas", "ctranslate", "iomp", "onnxruntime", "nvrtc", "svml")
    return sorted({value for value in paths if any(token in value.lower() for token in tokens)})


def native_library_paths(only_ml=True):
    if os.name != "nt":
        return []
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    api = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    api.EnumProcessModulesEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong,
                                        ctypes.POINTER(ctypes.c_ulong), ctypes.c_ulong]
    api.EnumProcessModulesEx.restype = ctypes.c_int
    api.GetModuleFileNameExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_ulong]
    api.GetModuleFileNameExW.restype = ctypes.c_ulong
    process = kernel.GetCurrentProcess()
    count, needed = 256, ctypes.c_ulong()
    while True:
        modules = (ctypes.c_void_p * count)()
        if not api.EnumProcessModulesEx(process, modules, ctypes.sizeof(modules), ctypes.byref(needed), 3):
            raise OSError(ctypes.get_last_error(), "无法读取当前任务进程DLL来源")
        if needed.value <= ctypes.sizeof(modules):
            break
        count = needed.value // ctypes.sizeof(ctypes.c_void_p) + 64
    paths = []
    for module in modules[:needed.value // ctypes.sizeof(ctypes.c_void_p)]:
        name = ctypes.create_unicode_buffer(32768)
        if api.GetModuleFileNameExW(process, module, name, len(name)):
            paths.append(name.value)
    return _ml_library_paths(paths) if only_ml else sorted(set(paths))


def runtime_locations(root, *, loaded_native_libraries=None, local_source=None, standalone=False):
    report = {"sys_executable": sys.executable, "sys_prefix": sys.prefix,
              "sys_path": list(sys.path), "dll_search_directories": list(_directories),
              "modules": {name: getattr(sys.modules[name], "__file__", None)
                          for name in ("torch", "torch._C", "ctranslate2", "ctranslate2._ext", "faster_whisper", "funasr", "numpy", "scipy", "onnxruntime")
                          if name in sys.modules},
              "native_libraries": (native_library_paths() if loaded_native_libraries is None
                                   else _ml_library_paths(loaded_native_libraries))}
    report["executable"] = report["sys_executable"]
    report["loaded_dlls"] = report["native_libraries"]
    if standalone:
        return report
    if local_source is not None:
        report["local_source_identity"] = local_source["identity"]
        return report
    from .runtime_profile import resolve_runtime
    profile = resolve_runtime(root)
    if profile is not None:
        report["runtime_profile"] = {"profile_id": profile.profile_id,
                                     "fingerprint": profile.fingerprint,
                                     "runtime_dir": str(profile.runtime_dir)}
    manifest = Path(root).resolve().parent / "component_manifest.json"
    if manifest.is_file():
        from .relocation import ComponentProof
        proof = ComponentProof(root)
        for old in (proof.source, proof.historical_target):
            if old == proof.root:
                continue
            for value in ([report["sys_executable"]] + report["sys_path"]
                          + list(report["modules"].values()) + report["native_libraries"]):
                if value and Path(value).resolve().is_relative_to(old):
                    raise ValueError("任务仍引用原GSV目录，迁移验证失败：%s" % value)
    return report
