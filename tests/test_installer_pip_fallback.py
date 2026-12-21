"""install.ps1 的 pip fallback 接线：三次重试失败后才介入，且永不静默。

360 主动防御拦「新出现的系统运行时同名 DLL」时，pip 重试无效（每次创建都被拒），
所以三次重试全部失败后交给 voicepack_backend.pip_fallback：它第 4 次运行 pip 拿到
可分类的错误输出，只有「Errno 13 / Permission denied / WinError 5/32 且落在
.dll/.pyd/.exe」才转手动解压 wheel；装好则继续安装流程，任何其他结果都带着模块自己的
显式 stderr 消息（白名单建议）向外抛，绝不假装成功。静态断言钉住：重试循环原样保留、
fallback 恰在第三次失败分支里调用；动态用例用假 pip_fallback 模块驱动成功、失败、
防御分支三条路径，零网络。
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "scripts" / "install.ps1"


def function_block(text, name):
    """install.ps1 顶层函数的源码：从 function 行到第 0 列的收尾大括号。"""
    lines = text.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith("function " + name)]
    if len(starts) != 1:
        raise AssertionError("function %s 应恰好出现一次，实际 %d 次" % (name, len(starts)))
    end = next(index for index in range(starts[0] + 1, len(lines)) if lines[index] == "}")
    return "\n".join(lines[starts[0]:end + 1])


def run_driver(script):
    """在子 PowerShell 里点源提取出的函数并跑驱动段；断言只认输出标记。"""
    with tempfile.TemporaryDirectory(prefix="ps_fb_") as name:
        path = Path(name) / "driver.ps1"
        # 提取的函数与驱动段保持纯 ASCII；混进非 ASCII 立刻炸。
        path.write_bytes(script.encode("ascii"))
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                               "-ExecutionPolicy", "Bypass", "-File", str(path)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=180)
    return done


def ps_quote(value):
    return "'" + value.replace("'", "''") + "'"


class StaticContractTests(unittest.TestCase):
    def setUp(self):
        # utf-8-sig：脚本带 BOM（见 test_repository_encoding 的编码护栏）。
        self.text = PS1.read_text(encoding="utf-8-sig")

    def test_invoke_pip_fallback_calls_the_backend_and_never_masquerades(self):
        block = function_block(self.text, "Invoke-PipFallback")
        self.assertIn("'voicepack_backend.pip_fallback'", block)
        self.assertIn("-TimeoutSeconds 1800", block)
        self.assertIn("ConvertFrom-Json", block)
        self.assertIn("Write-InstallMessage ('pip fallback: ' + $FallbackLine)", block)
        # 非 installed 的任何结果都必须向外抛，带原因；不装、不继续、不静默。
        self.assertIn("if ($Fallback.decision -ne 'installed') { throw", block)

    def test_the_fallback_sits_in_the_third_failure_branch_of_the_retry_loop(self):
        loop = self.text.index("for ($Attempt = 1;")
        third = self.text.index("if ($Attempt -ge 3) {", loop)
        call = self.text.index("Invoke-PipFallback $VenvExecutable", third)
        closer = self.text.index("}", call)
        self.assertLess(call, closer)
        self.assertIn("break", self.text[call:closer], "fallback 成功后必须 break 出重试循环")
        # 重试机制原样保留：退避行与复位行还在第三次失败分支之外。
        self.assertIn("$Script:ExitCode = 0", self.text[third:])
        self.assertIn("Start-Sleep -Seconds (5 * $Attempt)", self.text[loop:])
        # 整个脚本里 fallback 调用恰好一次。
        self.assertEqual(self.text.count("Invoke-PipFallback $VenvExecutable"), 1)


class DynamicContractTests(unittest.TestCase):
    def setUp(self):
        self.text = PS1.read_text(encoding="utf-8-sig")

    def driver_prefix(self, app_root, log_path):
        return "\n".join([
            "$ErrorActionPreference = 'Stop'",
            "Set-StrictMode -Version 2.0",
            function_block(self.text, "Quote-NativeArgument"),
            function_block(self.text, "Invoke-Probe"),
            function_block(self.text, "Convert-Message"),
            function_block(self.text, "Write-InstallMessage"),
            function_block(self.text, "Invoke-PipFallback"),
            "$Script:AppRoot = " + ps_quote(str(app_root)),
            "$Script:LogPath = " + ps_quote(str(log_path)),
            "$Script:Lang = 'en'",
        ])

    def fake_module_case(self, module_body):
        """临时 AppRoot 里放假 pip_fallback：-m 的人口吃 CWD，零网络驱动三条路径。"""
        with tempfile.TemporaryDirectory(prefix="ps_fb_mod_") as name:
            app_root = Path(name)
            package = app_root / "voicepack_backend"
            package.mkdir()
            (package / "pip_fallback.py").write_text(module_body, encoding="ascii")
            log_path = app_root / "bootstrap.log"
            driver = self.driver_prefix(app_root, log_path) + "\n" + "\n".join([
                "$req = Join-Path $Script:AppRoot 'requirements.txt'",
                "$pem = Join-Path $Script:AppRoot 'windows-roots.pem'",
                "$cache = Join-Path $Script:AppRoot 'pip'",
                "Invoke-PipFallback " + ps_quote(sys.executable) + " $req $pem $cache",
                "Write-Output 'FALLBACK-OK'",
            ]) + "\n"
            done = run_driver(driver)
            # 失败路径在写日志行之前就被 Invoke-Probe 抛出，日志可能不存在。
            log_text = log_path.read_text(encoding="utf-8-sig") if log_path.exists() else ""
            return done, log_text

    def test_an_installed_decision_lets_the_flow_continue(self):
        body = ("import json\n"
                "print(json.dumps({'decision': 'installed', 'via': 'manual', "
                "'skipped': [], 'reason': 'fake ok'}))\n")
        done, log_text = self.fake_module_case(body)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("FALLBACK-OK", done.stdout, done.stdout)
        self.assertIn("pip fallback:", log_text)

    def test_a_failed_module_escalates_with_the_module_own_message(self):
        # 模块 exit 3：Invoke-Probe 抛错，异常消息带着模块 stderr 里的显式建议。
        body = ("import sys\n"
                "sys.stderr.write('FALLBACK-ADVICE: add the app directory to the AV whitelist\\n')\n"
                "sys.exit(3)\n")
        done, log_text = self.fake_module_case(body)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("FALLBACK-ADVICE", done.stderr, done.stderr)
        self.assertNotIn("FALLBACK-OK", done.stdout)

    def test_a_nonzero_decision_on_exit_zero_still_throws(self):
        # 防御分支：exit 0 但 decision 不是 installed（不该发生）也必须显式失败。
        body = ("import json\n"
                "print(json.dumps({'decision': 'failed', 'reason': 'boom'}))\n")
        done, log_text = self.fake_module_case(body)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("boom", done.stderr + done.stdout)


if __name__ == "__main__":
    unittest.main()
