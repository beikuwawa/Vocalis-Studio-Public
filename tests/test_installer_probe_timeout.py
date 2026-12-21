"""install.ps1 的探测超时必须可按调用点设定，且 GUI 探测失败必须可判定而不是裸 throw。

Get-GuiState 跑在 pip 装完 PySide6 之后的首次 import 上：热缓存实测完整探测 ~1.0 s
（对照 Get-PythonInfo 的探测 0.38 s），但这次 import 要从盘上首次打开 462.3 MiB 的
PySide6/shiboken6 DLL（2621 个文件）——冷盘加杀软首扫正是 15 秒默认值可能吃满的场景，
而那时安装其实已经成功。旧代码 Invoke-Probe 超时直接 throw，Get-GuiState 又没有
try/catch（Get-PythonInfo 有），异常一路穿透到脚本外层 catch，装成功的安装被报成
ERROR: + exit 1。

动态用例真的起一个慢子进程复现超时（2 秒档），并驱动 Get-GuiState 的失败回退；
静态用例把参数默认值、Get-GuiState 的 60 秒档与回退对象的形状钉住——回退不能是
$null：脚本开了 Set-StrictMode 2.0，调用点读 $Gui.version/$Gui.usable/$Gui.error，
对 $null 取属性在 StrictMode 下是终错。
"""

import os
import re
import subprocess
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
    with tempfile.TemporaryDirectory(prefix="ps_probe_") as name:
        path = Path(name) / "driver.ps1"
        # install.ps1 的这三个函数是纯 ASCII；驱动段也是。用 ascii 写死，混进非 ASCII 立刻炸。
        path.write_bytes(script.encode("ascii"))
        done = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive",
                               "-ExecutionPolicy", "Bypass", "-File", str(path)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=90)
    return done


class ProbeTimeoutTests(unittest.TestCase):
    def setUp(self):
        # utf-8-sig：脚本带 BOM（见 test_repository_encoding 的编码护栏）。
        self.text = PS1.read_text(encoding="utf-8-sig")

    def test_invoke_probe_takes_a_configurable_timeout_with_the_historical_default(self):
        signature = ("function Invoke-Probe([string]$Executable, [string[]]$Arguments, "
                     "[int]$TimeoutSeconds = 15) {")
        self.assertIn(signature, self.text)
        self.assertIn("$Process.WaitForExit($TimeoutSeconds * 1000)", self.text)
        # 旧的两个字面量必须消失：一个是毫秒预算，一个是写死 15 秒的异常文案。
        self.assertNotIn("15000", self.text)
        self.assertNotIn("'Python probe timed out after 15 seconds.'", self.text)

    def test_get_gui_state_buys_headroom_and_returns_a_decidable_state(self):
        block = function_block(self.text, "Get-GuiState")
        self.assertIn("-TimeoutSeconds 60", block)
        self.assertIn("catch", block)
        for field in ("version = $null", "usable = $false", "error = $_.Exception.Message"):
            self.assertIn(field, block, field)
        # 不对称是故意的：Get-PythonInfo 的调用点用 $null 判定，Get-GuiState 的调用点要读字段。
        self.assertIn("catch { return $null }", function_block(self.text, "Get-PythonInfo"))

    def test_a_slow_probe_child_is_killed_and_reports_the_configured_budget(self):
        driver = "\n".join([
            "$ErrorActionPreference = 'Stop'",
            function_block(self.text, "Quote-NativeArgument"),
            function_block(self.text, "Invoke-Probe"),
            "$Self = (Get-Process -Id $PID).Path",
            "$threw = ''",
            "try {",
            "    Invoke-Probe $Self @('-NoProfile', '-Command', 'Start-Sleep -Seconds 60') "
            "-TimeoutSeconds 2 | Out-Null",
            "} catch {",
            "    $threw = $_.Exception.Message",
            "}",
            "if ($threw -notlike '*timed out after 2 seconds*') { "
            "Write-Output ('BAD-TIMEOUT: ' + $threw); exit 2 }",
            "Write-Output 'TIMEOUT-OK'",
        ]) + "\n"
        done = run_driver(driver)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("TIMEOUT-OK", done.stdout)

    def test_get_gui_state_failure_is_a_usable_false_state_not_a_throw(self):
        # 拿 powershell.exe 冒充探测解释器：它不认 -I -B，必然失败——正好驱动回退分支。
        driver = "\n".join([
            "$ErrorActionPreference = 'Stop'",
            function_block(self.text, "Quote-NativeArgument"),
            function_block(self.text, "Invoke-Probe"),
            function_block(self.text, "Get-GuiState"),
            "$Self = (Get-Process -Id $PID).Path",
            "$state = Get-GuiState $Self",
            "Write-Output ('STATE: {0} | {1} | {2}' -f $state.usable, $state.version, $state.error)",
        ]) + "\n"
        done = run_driver(driver)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        state = re.search(r"^STATE: (.+)$", done.stdout, re.M)
        self.assertIsNotNone(state, done.stdout)
        fields = [field.strip() for field in state.group(1).split("|")]
        self.assertEqual(fields[0], "False")
        self.assertEqual(fields[1], "")          # version 缺席时必须是 $null，而不是缺字段
        self.assertTrue(fields[2], "error 必须带着原因")


if __name__ == "__main__":
    unittest.main()
