"""Keep Python-side writes from Vocalis-owned native children out of the selected GSV."""
import os
import sys


_protected = set()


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
