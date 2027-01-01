"""Keep Python-side writes from Vocalis-owned native children out of the selected GSV."""
import os
import sys
from contextlib import contextmanager, nullcontext
from pathlib import Path


_protected = set()


@contextmanager
def native_import_directory(root):
    """Only for startup imports in a dedicated GSV child, before serving requests."""
    previous = Path.cwd()
    os.chdir(root)
    try:
        yield
    finally:
        os.chdir(previous)


def initialize_gsv_i18n(root):
    """Bind the selected checkout's locale before process_ckpt or TTS imports it."""
    root = Path(root).resolve(strict=True)
    expected = root / "tools" / "i18n" / "i18n.py"
    module = sys.modules.get("tools.i18n.i18n")
    if module is None:
        if not expected.is_file():  # Some older overlays do not use this module.
            return
        previous = sys.path[:]
        try:
            sys.path[:0] = [str(root), str(root / "GPT_SoVITS")]
            # Upstream computes relpath(__file__) at import time. No relative
            # path exists between different Windows drives.
            different_drive = root.drive.casefold() != Path.cwd().drive.casefold()
            with native_import_directory(root) if different_drive else nullcontext():
                from tools.i18n import i18n as module
        finally:
            sys.path[:] = previous
    if Path(module.__file__).resolve() != expected.resolve():
        raise ValueError("已加载的 GSV 语言资源不属于本次冻结来源：" + str(module.__file__))
    if hasattr(module, "I18N_JSON_DIR"):
        module.I18N_JSON_DIR = str(expected.with_name("locale").resolve(strict=True))


def protect_gsv_root(root):
    root = os.path.normcase(os.path.realpath(root))
    if root in _protected:
        return
    prefix = root.rstrip(os.sep) + os.sep

    def check(path):
        if not isinstance(path, (str, bytes, os.PathLike)):
            return
        actual = os.path.normcase(os.path.realpath(os.fsdecode(path)))
        if actual == root or actual.startswith(prefix):
            raise PermissionError("原生 GSV 任务尝试写入所选安装目录：" + actual)

    def audit(event, args):
        if event == "open":
            if args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                check(args[0])
        elif event == "os.mkdir":
            # os.makedirs(..., exist_ok=True) tries mkdir even on an existing directory.
            if not os.path.isdir(args[0]):
                check(args[0])
        elif event in ("os.remove", "os.rmdir", "os.utime", "os.chmod", "os.truncate"):
            check(args[0])
        elif event == "os.rename":
            check(args[0])
            check(args[1])
        elif event in ("os.link", "os.symlink"):
            check(args[1])

    sys.addaudithook(audit)
    _protected.add(root)
