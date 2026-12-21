"""安装器的交互提示必须跟随开场的中英文选择切换。

三个交互提示曾固定英文，中文用户在 22:21 的真实装机里看到的是
``Delete these cache files now? [y/N]`` 这类没翻译的句子：

- ``install.ps1`` 的 ``Continue? [y/N]`` 与 ``Delete these cache files now? [y/N]``
  —— 这两处直接接上 Convert-Message/$Script:Zh 机制即可；
- ``install.bat`` 的 ``Open the GUI now? [y/N]`` —— 批处理文件按项目约定必须纯
  ASCII（编码守卫强制），没法写中文，所以由 install.ps1 在退出前按当前语言打一条
  **双语预告**（预告文本里逐字包含 bat 的原句，用户能对上号）。

静态断言钉住：Read-Host 一律走 Convert-Message（开场语言选择器除外——那时用户
还没选）；Zh 表必须有两条翻译；预告行与 bat 原句同时存在。
"""

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PS1 = ROOT / "scripts" / "install.ps1"
BAT = ROOT / "install.bat"


class PromptBilingualTests(unittest.TestCase):
    def setUp(self):
        # utf-8-sig：脚本带 BOM（见 test_repository_encoding 的编码护栏）。
        self.text = PS1.read_text(encoding="utf-8-sig")

    def read_host_lines(self):
        return [line.strip() for line in self.text.splitlines() if "Read-Host" in line]

    def test_every_read_host_prompt_goes_through_convert_message(self):
        prompts = [line for line in self.read_host_lines() if "E/C (press Enter" not in line]
        self.assertTrue(prompts, "找不到交互提示")
        for line in prompts:
            self.assertIn("Convert-Message", line,
                          "交互提示必须走语言翻译机制：" + line)

    def test_the_zh_table_carries_the_two_prompt_translations(self):
        self.assertIn("'Continue? [y/N]'", self.text)
        self.assertIn("'Delete these cache files now? [y/N]'", self.text)

    def test_the_gui_question_is_announced_bilingually_before_the_bat_asks_it(self):
        # bat 侧保持英文原句 + 纯 ASCII；ps1 侧在退出前按当前语言预告同一句。
        bat = BAT.read_bytes().decode("ascii")
        self.assertIn("Open the GUI now? [y/N]", bat)
        key = ("Next the installer will ask whether to open the GUI: "
               "Open the GUI now? [y/N] (y = launch the GUI).")
        self.assertIn("'" + key + "'", self.text, "Zh 表必须有预告键")
        self.assertIn("Write-Text '" + key + "'", self.text, "交互分支必须真的打预告")
        # 预告只在交互安装的收尾出现：--yes 的脚本化运行永不被询问，也不该多说话。
        tail = self.text[self.text.index("$Script:ExitCode = 0"):]
        self.assertIn(key, tail)


if __name__ == "__main__":
    unittest.main()
