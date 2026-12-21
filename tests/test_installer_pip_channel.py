"""install.ps1 的 pip 传输通道选路：direct / proxy / mirror 三方决策在装机器里接得对。

backend（voicepack_backend.pip_transport）对官方源（direct/proxy 两通道）与国内镜像
（只走直连）测速后，install.ps1 按决策分流：mirror → 给 pip 追加 ``-i <index_url>``、
**不**设 NO_PROXY；direct → 只在 pip 重试窗口内设 NO_PROXY；proxy → 什么都不做。
mirror 决策下 pip 三次重试仍失败时，杀软 fallback（Invoke-PipFallback）也必须拿到
同一个索引，否则慢源日它会在默认索引上白耗几十分钟。

安全权衡在 ps1 侧的落点是「日志必须写清用了哪个镜像」：mirror 路径固定打
``pip transport: using mirror <url>``。``-i`` 是命令行参数、不受 ``--isolated`` 影响
（已实测：``--isolated -i <tuna>`` 输出 Looking in indexes: <tuna> 且下载成功）。

静态断言钉住决策分流、NO_PROXY 窗口作用域、合并而非覆盖、finally 恢复、``-i`` 只能
经 $PipIndexArgs 进入命令行；动态用例用假 pip_transport 模块驱动 mirror / direct /
回退三条路径，零网络。Get-PipTransport 注释保持 ASCII（测试按原文提取该块）。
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
    with tempfile.TemporaryDirectory(prefix="ps_pip_") as name:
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
        # read_text 的统一换行会把 CRLF 归一成 LF，断言只能落在内容与顺序上。
        self.text = PS1.read_text(encoding="utf-8-sig")

    def test_get_pip_transport_talks_to_the_backend_and_always_returns_a_decision(self):
        block = function_block(self.text, "Get-PipTransport")
        self.assertIn("'voicepack_backend.pip_transport'", block)
        self.assertIn("-TimeoutSeconds 45", block)
        self.assertIn("ConvertFrom-Json", block)
        # 供应链安全的落点之一：镜像决策必须带着 URL 打进日志，不能默默替换。
        self.assertIn("'pip transport: using mirror ' + $Decision.index_url", block)
        self.assertIn("'pip transport: direct wins", block)
        self.assertIn("'pip transport: keeping the default proxy route", block)
        # 探测崩溃/解释器起不来：回退对象必须带齐全部字段（StrictMode 下调用点要读）。
        self.assertIn("decision = 'proxy'", block)
        self.assertIn("no_proxy_hosts = ''", block)
        self.assertIn("index_url = ''", block)

    def test_the_call_site_maps_the_decision_to_no_proxy_or_index_args(self):
        self.assertEqual(self.text.count("$PipTransport = Get-PipTransport $VenvExecutable"), 1)
        self.assertIn("if ($PipTransport.decision -eq 'direct') { $PipNoProxy = [string]$PipTransport.no_proxy_hosts }",
                      self.text)
        self.assertIn("if ($PipTransport.decision -eq 'mirror') { $PipIndexArgs = @('-i', [string]$PipTransport.index_url) }",
                      self.text)
        # 决策先于窗口，窗口先于循环，恢复落在 finally。
        decision = self.text.index("$PipTransport = Get-PipTransport $VenvExecutable")
        saved = self.text.index("$SavedNoProxy = $env:NO_PROXY")
        loop = self.text.index("for ($Attempt = 1;")
        closing = self.text.index("} finally {", loop)
        restore = self.text.index("$env:NO_PROXY = $SavedNoProxy", closing)
        self.assertLess(decision, saved, "决策必须先于 NO_PROXY 窗口")
        self.assertLess(saved, loop, "NO_PROXY 必须在重试循环之前设好")
        self.assertLess(loop, closing)
        self.assertLess(closing, restore, "恢复必须落在 finally 里，pip 成败都不能漏恢复")

    def test_existing_no_proxy_values_are_merged_not_replaced(self):
        self.assertIn("@($SavedNoProxy, $PipNoProxy) | Where-Object { $_ }", self.text)

    def test_the_pip_command_line_takes_the_index_only_via_the_variable(self):
        pip_lines = [line for line in self.text.splitlines() if "@('-m', 'pip'" in line]
        self.assertTrue(pip_lines, "找不到 pip 安装命令行")
        for line in pip_lines:
            self.assertIn("+ $PipIndexArgs +", line, "镜像索引只能经 $PipIndexArgs 进命令行")
            self.assertNotIn("--proxy", line, "换道机制是 NO_PROXY / -i，不是 --proxy 空串")
            self.assertNotIn("'-i'", line, "基础参数数组里不得硬编码索引")
        # '-i' 字面量只允许出现在两处：决策映射行与 fallback 的索引透传行——
        # 都是"把决策变量接进参数"，不是硬编码某个索引。
        self.assertEqual(self.text.count("'-i'"), 2, self.text.count("'-i'"))
        self.assertIn("@('-i', [string]$PipTransport.index_url)", self.text)
        self.assertIn("@('-i', $IndexUrl)", self.text)

    def test_the_fallback_receives_the_same_mirror_index(self):
        block = function_block(self.text, "Invoke-PipFallback")
        self.assertIn("[string]$IndexUrl", block)
        self.assertIn("if ($IndexUrl) {", block)
        self.assertIn("'-i', $IndexUrl", block)
        call = [line for line in self.text.splitlines() if "Invoke-PipFallback $VenvExecutable" in line]
        self.assertEqual(len(call), 1)
        self.assertIn("$PipTransport.index_url", call[0])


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
            function_block(self.text, "Get-PipTransport"),
            "$Script:AppRoot = " + ps_quote(str(app_root)),
            "$Script:LogPath = " + ps_quote(str(log_path)),
            "$Script:Lang = 'en'",
        ])

    def fake_module_case(self, module_body):
        """临时 AppRoot 里放假 pip_transport：-m 的人口吃 CWD，零网络驱动决策解析。"""
        with tempfile.TemporaryDirectory(prefix="ps_pip_mod_") as name:
            app_root = Path(name)
            package = app_root / "voicepack_backend"
            package.mkdir()
            (package / "pip_transport.py").write_text(module_body, encoding="ascii")
            log_path = app_root / "bootstrap.log"
            driver = self.driver_prefix(app_root, log_path) + "\n" + "\n".join([
                "$decision = Get-PipTransport " + ps_quote(sys.executable),
                "Write-Output ('RESULT:' + $decision.decision + '|' + $decision.no_proxy_hosts "
                "+ '|' + $decision.index_url)",
            ]) + "\n"
            done = run_driver(driver)
            # 失败路径在写日志行之前就可能抛出，日志可能不存在。
            log_text = log_path.read_text(encoding="utf-8-sig") if log_path.exists() else ""
            return done, log_text

    def test_a_mirror_decision_names_the_index_and_is_logged(self):
        body = ("import json\n"
                "print(json.dumps({'decision': 'mirror', 'no_proxy_hosts': '', "
                "'index_url': 'https://pypi.tuna.tsinghua.edu.cn/simple', "
                "'reason': 'fake probe'}))\n")
        done, log_text = self.fake_module_case(body)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("RESULT:mirror||https://pypi.tuna.tsinghua.edu.cn/simple", done.stdout,
                      done.stdout)
        self.assertIn("using mirror https://pypi.tuna.tsinghua.edu.cn/simple", log_text)

    def test_a_direct_decision_carries_the_no_proxy_hosts(self):
        body = ("import json\n"
                "print(json.dumps({'decision': 'direct', "
                "'no_proxy_hosts': 'pypi.org,files.pythonhosted.org', "
                "'index_url': '', 'reason': 'fake probe'}))\n")
        done, log_text = self.fake_module_case(body)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("RESULT:direct|pypi.org,files.pythonhosted.org|", done.stdout, done.stdout)
        self.assertIn("direct wins", log_text)

    def test_a_broken_interpreter_falls_back_to_the_default_route(self):
        # 进程都起不来的解释器路径：Invoke-Probe 的 Start() 直接抛，必须回退成 proxy 决策。
        with tempfile.TemporaryDirectory(prefix="ps_pip_log_") as name:
            log_path = Path(name) / "bootstrap.log"
            driver = self.driver_prefix(ROOT, log_path) + "\n" + "\n".join([
                "$decision = Get-PipTransport 'Z:\\no-such-python.exe'",
                "Write-Output ('RESULT:' + $decision.decision + '|' + $decision.no_proxy_hosts "
                "+ '|' + $decision.index_url)",
            ]) + "\n"
            done = run_driver(driver)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("RESULT:proxy||", done.stdout, done.stdout)
            self.assertIn("probe unavailable", log_path.read_text(encoding="utf-8-sig"))


if __name__ == "__main__":
    unittest.main()
