"""工作树编码与入口脚本不变量（修复方案 #24 与 #29）。

断言的是**工作树**而不是 git blob：blob 里 .bat 存的是 LF，按 blob 断 CRLF 必然假红。
`.gitattributes` 的 `eol=crlf` / `eol=lf` 只在 `git checkout` 时施加，所以 .bat/.ps1 的
CRLF 强断言以工作树里存在 `.git` 为前提；从 ZIP／备份还原的裸目录可能是纯 LF，此时只断
"行尾不得 LF/CR 混排、不得有单独 CR"这条恒成立的不变量，不误判为红。

缺文件一律 fail，不 skip：这些脚本是发布物的入口，缺失就是发布缺损。
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOM = b"\xef\xbb\xbf"
# 仓外/受控第三方树与隔离测试产物不属于本仓库的源码约定。常见虚拟环境名（.venv、venv、
# .venvs、env）都排除：第三方解释器树里带着 BOM 或 CRLF 的 *.py 不是本仓库能改的源码约定，
# 逐个点名 .venv 之外的名字会漏判；tool/ 与 verification/ 依旧排除。
PYTHON_SCAN_SKIP = {".venv", ".venvs", "venv", "env", "tool", "verification",
                    "__pycache__", ".git", "node_modules"}
PS1 = "scripts/install.ps1"
INSTALL_BAT = "install.bat"
START_BAT = "start.bat"


class RepositoryEncodingTests(unittest.TestCase):
    """字节级护栏：BOM 只许在 ps1 开头出现一次，行尾按 .gitattributes 分工。"""

    def working_tree_bytes(self, relative):
        path = ROOT / relative
        if not path.is_file():
            self.fail("工作树缺少 " + relative + "（" + str(path) + "）")
        data = path.read_bytes()
        if not data:
            self.fail(relative + " 是空文件")
        return data

    def test_install_ps1_leads_with_exactly_one_utf8_bom(self):
        raw = self.working_tree_bytes(PS1)
        # BOM 丢失会让 install.ps1 的中文注释在 Windows PowerShell 5.1 下按 GBK 解码。
        self.assertEqual(raw[:3], BOM)
        self.assertEqual(raw.count(BOM), 1)

    def test_script_files_have_consistent_line_endings(self):
        for relative in (PS1, INSTALL_BAT, START_BAT):
            with self.subTest(script=relative):
                raw = self.working_tree_bytes(relative)
                crlf = raw.count(b"\r\n")
                lone_lf = raw.count(b"\n") - crlf
                lone_cr = raw.count(b"\r") - crlf
                # 恒成立不变量：绝不允许单独 CR；行尾要么全 CRLF 要么全 LF，不得 LF/CR 混排。
                self.assertEqual(lone_cr, 0, relative + " 含单独的 CR")
                self.assertTrue(lone_lf == 0 or crlf == 0,
                                relative + " 混排了 LF 与 CRLF 行尾")
                # CRLF 强断言只在能确认按 .gitattributes 检出的工作树成立（有 .git 才会被
                # git checkout 施加 eol=crlf）；ZIP/备份还原的裸目录本就是 LF，不能因此判红。
                if (ROOT / ".git").exists():
                    self.assertGreater(crlf, 0)
                    # splitlines() 只在最后一行以 CRLF 收尾时才等于 crlf 数量。
                    self.assertEqual(crlf, len(raw.splitlines()),
                                     relative + " 未做到全 CRLF（含末行）")

    def test_entry_batch_files_are_pure_ascii(self):
        # cmd.exe 在多数代码页下会把非 ASCII 字节渲染成垃圾，甚至拆坏命令。
        for relative in (INSTALL_BAT, START_BAT):
            with self.subTest(script=relative):
                self.working_tree_bytes(relative).decode("ascii")

    def test_python_sources_have_no_bom_and_no_carriage_return(self):
        offenders = []
        scanned = 0
        for path in sorted(ROOT.rglob("*.py")):
            if PYTHON_SCAN_SKIP.intersection(path.relative_to(ROOT).parts):
                continue
            scanned += 1
            raw = path.read_bytes()
            if raw.startswith(BOM) or b"\r" in raw:
                offenders.append(path.relative_to(ROOT).as_posix())
        self.assertGreater(scanned, 100)
        self.assertEqual(offenders, [])

    def test_gitattributes_declares_the_per_kind_line_endings(self):
        # 只断内容行：.gitattributes 自己在 "* text=auto" 下受 autocrlf 影响，行尾不固定。
        attributes = self.working_tree_bytes(".gitattributes").decode("utf-8")
        lines = [line.strip() for line in attributes.splitlines()]
        for expected in ("*.ps1 text eol=crlf", "*.bat text eol=crlf", "*.py text eol=lf"):
            self.assertIn(expected, lines)

    def test_install_ps1_keeps_the_single_certificate_implementation(self):
        # 证书导出只允许存在一处实现：voicepack_backend.windows_certificates。
        text = self.working_tree_bytes(PS1).decode("utf-8-sig")
        self.assertIn("voicepack_backend.windows_certificates", text)
        self.assertNotIn(r"Cert:\LocalMachine\Root", text)
        # 标记校验交给后端，ps1 不再自查组件状态。
        self.assertNotIn("function Get-ComponentState", text)
        # 交互次数文案（#25）：不再承诺"确认一次"。
        self.assertNotIn("confirm once", text.lower())
        self.assertNotIn("确认一次", text)

    def test_install_ps1_pins_the_pip_network_timeout(self):
        # pip 在 --isolated 下忽略 PIP_* 环境变量，超时只能写在命令行数组里。
        # 允许 '--timeout', '60' 与 '--timeout=60' 两种排版，但都要求它落在同一条 pip
        # 调用行内 —— 这样"超时确实传给了 pip"的原意照样守得住。
        text = self.working_tree_bytes(PS1).decode("utf-8-sig")
        pip_lines = [line for line in text.splitlines() if re.search(r"'pip'", line)]
        self.assertTrue(pip_lines, "install.ps1 没有以参数数组调用 pip 的行")
        timeout = re.compile(r"'--timeout'[,\s]+'60'|'--timeout=60'")
        self.assertTrue(any(timeout.search(line) for line in pip_lines),
                        "pip 调用行缺少 --timeout 60")


class InstallerEntryPointTests(unittest.TestCase):
    """#29：双击入口的转发链在测试里也必须是可失败的（结构断言，不锁死整行排版）。"""

    def ascii_text(self, relative):
        path = ROOT / relative
        if not path.is_file():
            self.fail("工作树缺少 " + relative + "（" + str(path) + "）")
        return path.read_bytes().decode("ascii").splitlines()

    def test_install_bat_invokes_the_script_by_file_and_forwards_every_argument(self):
        lines = self.ascii_text(INSTALL_BAT)
        # 按 powershell.exe 子串筛，加个 call/& 前缀仍算同一行，不会因此判红。
        launches = [line for line in lines if "powershell.exe" in line.lower()]
        self.assertEqual(len(launches), 1, "install.bat 应恰有一行用 powershell.exe 启动脚本")
        launch = launches[0]
        self.assertIn("-File", launch)          # 按文件而非内联命令启动
        self.assertIn("install.ps1", launch)    # 目标脚本
        self.assertIn("%*", launch)             # 转发所有参数

    def test_start_bat_hands_over_to_install_bat(self):
        lines = self.ascii_text(START_BAT)
        handover = [line for line in lines
                    if "install.bat" in line.lower() and "%*" in line]
        self.assertTrue(handover, "start.bat 没有把参数转发给 install.bat 的行")

    def test_start_bat_advertises_the_component_panel(self):
        # #26：安装分支收尾必须提示如何打开组件面板（installer_gui.py），防止被悄悄删掉。
        lines = self.ascii_text(START_BAT)
        panel = [line for line in lines
                 if line.strip().lower().startswith("echo") and "installer_gui.py" in line]
        self.assertTrue(panel, "start.bat 缺少打开组件面板（installer_gui.py）的 echo 提示")


if __name__ == "__main__":
    unittest.main()
