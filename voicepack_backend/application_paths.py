"""Application-controlled writable data, beside the real application location.

Never derives data paths from cwd or a frozen bundle's extraction directory.
No user/machine environment is changed; callers may apply the returned mapping
to this process or to explicitly launched children only.
"""
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path


class ApplicationDataError(OSError):
    pass


PROCESS_KEYS = ("TEMP", "TMP", "TMPDIR", "XDG_CACHE_HOME", "HF_HOME", "HF_HUB_CACHE",
                "HUGGINGFACE_HUB_CACHE", "TRANSFORMERS_CACHE", "TORCH_HOME",
                "TORCH_EXTENSIONS_DIR", "NUMBA_CACHE_DIR", "TRITON_CACHE_DIR",
                "TORCHINDUCTOR_CACHE_DIR", "CUDA_CACHE_PATH", "MODELSCOPE_CACHE",
                "MPLCONFIGDIR", "PIP_CACHE_DIR", "PYTHONPYCACHEPREFIX",
                "QML_DISK_CACHE_DIR", "QSG_RHI_PIPELINE_CACHE_LOAD", "QSG_RHI_PIPELINE_CACHE_SAVE",
                "VOCALIS_SETTINGS_DIR", "VOCALIS_GSV_HF_ENV")

_HF_CACHE_KEYS = ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "HF_HOME", "XDG_CACHE_HOME")


def original_hf_environment(environment=None):
    """Read the user's cache settings before Vocalis redirects its own caches."""
    env = os.environ if environment is None else environment
    captured = env.get("VOCALIS_GSV_HF_ENV")
    if captured is not None:
        try:
            values = json.loads(captured)
        except (ValueError, TypeError):
            values = {}
        if isinstance(values, dict):
            return {k: values[k] for k in _HF_CACHE_KEYS if isinstance(values.get(k), str)}
    return {k: env[k] for k in _HF_CACHE_KEYS if k in env}


class ApplicationPaths:
    def __init__(self, app_root=None, *, data_dir=None):
        if app_root is None:
            from .tool_paths import get_tool_paths
            app_root = get_tool_paths().app_root
        self.app_root = Path(app_root).resolve()
        if data_dir is not None and not Path(data_dir).is_absolute():
            raise ApplicationDataError("程序数据目录必须是绝对路径")
        self._data_dir = Path(data_dir) if data_dir is not None else self.app_root / "user_data"

    @property
    def data_dir(self):
        return self._data_dir

    @property
    def cache_dir(self):
        return self.data_dir / "cache"

    @property
    def temp_dir(self):
        return self.data_dir / "temp"

    @property
    def logs_dir(self):
        return self.data_dir / "logs"

    @property
    def outputs_dir(self):
        return self.data_dir / "outputs"

    @property
    def projects_dir(self):
        return self.data_dir / "projects"

    def ensure_directory(self, path):
        """Probe real creation; never fall back to the OS temporary directory."""
        path = Path(path)
        probe = None
        try:
            path.mkdir(parents=True, exist_ok=True)
            descriptor, name = tempfile.mkstemp(prefix=".write-check-", dir=str(path))
            probe = Path(name)
            os.close(descriptor)
            probe.unlink()
            return path
        except OSError as exc:
            raise ApplicationDataError("程序数据目录不可写：%s。请将程序放在可写位置；未回退系统盘。%s" % (path, exc)) from exc
        finally:
            if probe is not None:
                try:
                    probe.unlink(missing_ok=True)
                except OSError:
                    pass

    def child_environment(self, base=None):
        env = dict(os.environ if base is None else base)
        # The user's GSV uses its original Hub directory. Keep it only as a
        # read-only discovery hint before redirecting our child-process caches.
        env["VOCALIS_GSV_HF_ENV"] = json.dumps(original_hf_environment(env), ensure_ascii=False)
        scratch = self.ensure_directory(self.temp_dir)
        cache = self.ensure_directory(self.cache_dir)
        for key in ("TEMP", "TMP", "TMPDIR"):
            env[key] = str(scratch)
        for key, folder in (("XDG_CACHE_HOME", ""), ("HF_HOME", "huggingface"),
                            ("HF_HUB_CACHE", "huggingface/hub"),
                            ("HUGGINGFACE_HUB_CACHE", "huggingface/hub"),
                            ("TRANSFORMERS_CACHE", "huggingface/transformers"),
                            ("TORCH_HOME", "torch"), ("TORCH_EXTENSIONS_DIR", "torch_extensions"),
                            ("TORCHINDUCTOR_CACHE_DIR", "torch_inductor"),
                            ("CUDA_CACHE_PATH", "cuda"), ("MODELSCOPE_CACHE", "modelscope"),
                            ("NUMBA_CACHE_DIR", "numba"), ("TRITON_CACHE_DIR", "triton"),
                            ("MPLCONFIGDIR", "matplotlib"), ("PIP_CACHE_DIR", "pip"),
                            ("PYTHONPYCACHEPREFIX", "python")):
            env[key] = str(cache / folder)
        # Qt/QML 的磁盘缓存也留在程序旁，不落 %LOCALAPPDATA%；设置文件同理，
        # C++/QML 前端与 Widgets 共用 user_data/vocalis-settings.ini（无注册表）。
        env["QML_DISK_CACHE_DIR"] = str(cache / "qml")
        # Qt Quick 6.7 expects a filename for each direction.
        pipeline_cache = str(cache / "qtquick-pipeline.cache")
        env["QSG_RHI_PIPELINE_CACHE_LOAD"] = pipeline_cache
        env["QSG_RHI_PIPELINE_CACHE_SAVE"] = pipeline_cache
        env["VOCALIS_SETTINGS_DIR"] = str(self.data_dir)
        return env

    def configure_current_process(self):
        """Only main() calls this; no registry, system PATH or persistent env."""
        environment = self.child_environment()
        for key in PROCESS_KEYS:
            os.environ[key] = environment[key]
        # tempfile may have cached a C: path before main() was called.
        tempfile.tempdir = str(self.temp_dir)
        sys.pycache_prefix = str(self.cache_dir / "python")
        self.ensure_directory(self.logs_dir)
        self.ensure_directory(self.outputs_dir)

    @contextmanager
    def process_environment(self):
        """Bounded CLI operation: restore the caller's process environment."""
        previous = {key: os.environ.get(key) for key in PROCESS_KEYS}
        old_temp, old_prefix = tempfile.tempdir, sys.pycache_prefix
        try:
            self.configure_current_process()
            yield
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            tempfile.tempdir, sys.pycache_prefix = old_temp, old_prefix


def get_app_paths():
    return ApplicationPaths(data_dir=os.environ.get("VOCALIS_SETTINGS_DIR") or None)


def optional_component_directory(name, version, *, data_dir=None):
    from .tool_paths import PACKAGED_RUNTIME
    data = get_app_paths().data_dir if data_dir is None else Path(data_dir)
    legacy = data / "components" / name / version
    if PACKAGED_RUNTIME is None:
        return legacy
    target = data / "tool" / name / version
    # Preserve a user's existing installation across a portable app update.
    if not target.exists() and (legacy / "install.json").is_file():
        return legacy
    return target
