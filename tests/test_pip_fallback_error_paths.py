"""pip_fallback 的默认子进程助手与两条显式失败出口。

这个模块的设计契约是「绝不半真半假」：fallback 自己出错也必须返回一个显式决策，而不是
静默或报成功。所以下面两条出口的可读失败文案就是契约本身——手动解压取不到 wheel、以及
fallback 内部抛异常，都必须落成 decision=failed 加一条说清原因的话。另外两个默认的
subprocess 助手（跑 pip、验证 import）是生产路径真正用的实现，此前从未被执行到过。
全部用例零网络、不依赖本机装没装 VC++ Redist。
"""

import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import pip_fallback
from voicepack_backend.pip_fallback import (VERIFY_IMPORTS, _default_run_pip,
                                            _default_verify_imports, run_fallback)

# 真实形态：同行出现「拒绝创建」与「可执行映像后缀」。360 拦的就是这个。
AV_OUTPUT = ("  ERROR: Could not install packages due to an OSError: "
             "[Errno 13] Permission denied: "
             "'C:\\venv\\Lib\\site-packages\\shiboken6\\concrt140.dll'")


class Completed:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class DefaultRunPipTests(unittest.TestCase):
    def capture(self, completed, *args, **kwargs):
        with patch.object(pip_fallback.subprocess, "run", return_value=completed) as run:
            return run, _default_run_pip(*args, **kwargs)

    def test_returncode_and_the_two_streams_joined_into_one_text(self):
        run, (code, output) = self.capture(Completed(2, "std-out", "std-err"), ["pip", "install"])
        self.assertEqual(code, 2)
        self.assertEqual(output, "std-out\nstd-err")
        self.assertEqual(run.call_args.args[0], ["pip", "install"])
        self.assertTrue(run.call_args.kwargs["capture_output"])
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")

    def test_missing_streams_become_empty_text_instead_of_crashing_the_join(self):
        # pip 被杀软整个拦掉时子进程可能没有任何输出；None 必须在拼接前被吃掉，
        # 否则这里会 TypeError，而调用方看到的就成了「fallback 内部错误」这种误导性结论。
        _, (code, output) = self.capture(Completed(1, None, None), ["pip"])
        self.assertEqual(code, 1)
        self.assertEqual(output, "\n")


class DefaultVerifyImportsTests(unittest.TestCase):
    def test_success_is_exit_status_zero_and_the_imports_are_joined_into_one_command(self):
        with patch.object(pip_fallback.subprocess, "run", return_value=Completed(0)) as run:
            ok, detail = _default_verify_imports(list(VERIFY_IMPORTS), "C:\\python.exe")
        self.assertTrue(ok)
        self.assertEqual(detail, "")
        args = run.call_args.args[0]
        self.assertEqual(args[0], "C:\\python.exe")
        self.assertEqual(args[1], "-c")
        self.assertEqual(args[2], "import shiboken6; import PySide6")

    def test_failure_keeps_only_the_last_300_characters_of_stderr(self):
        noise = "x" * 500 + "\nTraceback: ImportError: DLL load failed"
        with patch.object(pip_fallback.subprocess, "run", return_value=Completed(1, "", noise)):
            ok, detail = _default_verify_imports(list(VERIFY_IMPORTS))
        self.assertFalse(ok)
        self.assertEqual(len(detail), 300)
        self.assertTrue(detail.endswith("DLL load failed"))

    def test_a_fallen_python_exe_is_reported_as_unverified_not_as_an_exception(self):
        with patch.object(pip_fallback.subprocess, "run", return_value=Completed(9009, "", "nope")):
            ok, detail = _default_verify_imports(["PySide6"], "C:\\missing.exe")
        self.assertFalse(ok)
        self.assertEqual(detail, "nope")


class ExplicitFailureExitsTests(unittest.TestCase):
    def test_confirmed_block_that_yields_no_wheel_reports_failure_not_fake_success(self):
        calls = []

        def run_pip(args):
            calls.append(args)
            # 第 4 次确认运行复现拦截形态，随后的 download 退出码 0 但不产出任何 wheel。
            return (1, AV_OUTPUT) if len(calls) == 1 else (0, "Successfully downloaded")

        record = run_fallback("requirements.txt", run_pip=run_pip,
                              dll_lookup=lambda name: None,
                              verify_imports=lambda names: (True, ""),
                              site_dir="C:\\venv\\Lib\\site-packages")
        self.assertEqual(len(calls), 2)
        self.assertEqual(record["decision"], "failed")
        self.assertIsNone(record["via"])
        self.assertEqual(record["reason"], "pip download 未产出任何 wheel，无法手动解压")
        self.assertEqual(record["wheels"], [])
        # 取回 wheel 必须只认二进制包，否则会退回源码编译，绕开「拦截形态已确认」这个证据。
        self.assertIn("--only-binary=:all:", calls[1])

    def test_an_internal_crash_becomes_an_explicit_failed_decision(self):
        # 214-216：fallback 自己没有能力处理的情况（这里是假 pip 直接抛），必须落成
        # 一条显式决策并带上异常本身，而不是把 traceback 甩给安装器。
        def exploding(args):
            raise RuntimeError("pip subprocess vanished")

        record = run_fallback("requirements.txt", run_pip=exploding,
                              dll_lookup=lambda name: None,
                              verify_imports=lambda names: (True, ""))
        self.assertEqual(record["decision"], "failed")
        self.assertIn("fallback 内部错误", record["reason"])
        self.assertIn("pip subprocess vanished", record["reason"])

    def test_a_crash_inside_manual_install_is_also_reported_not_propagated(self):
        # download 这一步要真的产出 wheel，否则会在「未产出任何 wheel」那条出口先返回，
        # 根本走不到手动解压，也就测不到内部异常兜底。
        staging = {"dir": None}

        def run_pip(args):
            if "install" in args:
                return 1, AV_OUTPUT
            index = args.index("--dest")
            staging["dir"] = args[index + 1]
            with zipfile.ZipFile(Path(staging["dir"]) / "shiboken6-6.7.3-py3-none-win_amd64.whl",
                                 "w") as archive:
                archive.writestr("shiboken6/__init__.py", "")
                archive.writestr("shiboken6-6.7.3.dist-info/RECORD", "")
            return 0, "Successfully downloaded shiboken6"

        with patch.object(pip_fallback, "manual_install_wheel",
                          side_effect=OSError("zip is corrupt")):
            record = run_fallback("requirements.txt", run_pip=run_pip,
                                  dll_lookup=lambda name: None,
                                  verify_imports=lambda names: (True, ""),
                                  site_dir="C:\\venv\\Lib\\site-packages")
        self.assertEqual(record["decision"], "failed")
        self.assertIn("fallback 内部错误", record["reason"])
        self.assertIn("zip is corrupt", record["reason"])
        self.assertEqual(len(record["wheels"]), 1, "已经取回的 wheel 要留在记录里")


if __name__ == "__main__":
    unittest.main()
