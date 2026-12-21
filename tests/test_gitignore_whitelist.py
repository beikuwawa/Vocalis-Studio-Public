""".gitignore 的白名单契约：写法要一致，且根目录不得出现未发布条目。

本仓库的 .gitignore 是「/* 全忽略 + ! 逐个放行」的白名单模式，docs 的放行行都写在
/docs/* 之下，且相邻行全部写成 !/docs/<name>。含斜杠的模式本就被锚定到 .gitignore
所在目录，所以带不带前导斜杠行为等价——这是纯风格契约；但白名单区里混进一条无锚定
写法，会让下一个照抄的人分不清哪种才是约定。

另一半是隐私：工作树根目录还放着若干本机才有的东西——开发工具自己的状态目录、本地笔记、
覆盖率与 lint 缓存、隔离测试产物、截图目录——它们里面带的是完整的本机路径，一旦被跟踪
就不可撤销地公开。守卫刻意**不去点这些目录的名字**（写进跟踪文件本身就是一次公开），而是
反过来用一份「允许发布的根条目清单」做正向断言：清单之外的任何根条目都不许被跟踪、不许
被放行行点名、并且必须仍然被忽略。这样既盖住今天这些目录，也盖住以后新冒出来的同类目录。
"""

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# 允许出现在版本库根部的条目。third_party 仅随附许可和来源说明。
PUBLISHED_ROOT_ENTRIES = frozenset({
    ".gitattributes", ".gitignore", ".vscode",
    "AGENTS.md", "LICENSE", "README.md", "THIRD_PARTY_NOTICES.md", "main.py",
    "requirements.txt", "ruff.toml",
    "docs", "frontend_cpp", "packaging", "scripts", "tests", "third_party", "tool",
    "voicepack_backend", "voicepack_service", "voicepack_ui",
    "install.bat", "start.bat",
})


class GitignoreWhitelistTests(unittest.TestCase):
    def setUp(self):
        self.lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=str(ROOT), capture_output=True,
                              text=True, encoding="utf-8", errors="replace")

    def require_git(self):
        if shutil.which("git") is None:
            self.skipTest("git 不可用，无法查询忽略与跟踪状态")
        if not (ROOT / ".git").exists():
            # 从压缩包或备份还原的裸目录没有版本库信息，此时断言会平凡为真，守卫空转。
            self.skipTest("工作树没有版本库信息，忽略状态与跟踪清单无从判定")

    def tracked_root_entries(self):
        # 用 -z：普通模式下 git 会把含非 ASCII 的路径整个加引号并八进制转义，
        # 直接按 "/" 切分会切出以引号开头的伪条目。
        entries = set()
        for path in self.git("ls-files", "-z").stdout.split("\0"):
            path = path.replace("\\", "/").strip()
            if path:
                entries.add(path.split("/")[0])
        return entries

    def negated_root_entries(self):
        """每条 ! 放行行所点名的根级条目名。"""
        entries = set()
        for line in self.lines:
            if not line.startswith("!"):
                continue
            name = line[1:].strip().lstrip("/").split("/")[0]
            if name:
                entries.add(name)
        return entries

    # ---- 风格契约 ----

    def test_docs_whitelist_lines_are_anchored_to_the_repo_root(self):
        docs_negations = [line for line in self.lines
                          if line.startswith("!") and "/docs/" in line]
        self.assertTrue(docs_negations, "未找到 docs 白名单行，守卫已空转")
        for line in docs_negations:
            self.assertTrue(line.startswith("!/docs/"), line)

    def test_the_removed_privacy_docs_stay_out_of_the_whitelist(self):
        # eb7660f：两份含本机用户名/盘符/代理端口的文档已移出版本库（另存本地文档目录），
        # .gitignore 白名单同步还原到上游版。这里钉住该隐私决策：不得被无意重新加白
        # （重新加白 = 重新入库外传）。
        joined = "\n".join(self.lines)
        for name in ("source_selection_design_v3.md", "handover_2026-10-15.md"):
            self.assertNotIn(name, joined, "%s 被重新写回了白名单" % name)

    # ---- 正向白名单契约：不点名任何本机目录也照样守住 ----

    def test_tracked_tree_exposes_no_unpublished_root_entry(self):
        self.require_git()
        tracked = self.tracked_root_entries()
        self.assertIn("main.py", tracked, "跟踪清单没取到内容，守卫已空转")
        extra = sorted(tracked - PUBLISHED_ROOT_ENTRIES)
        self.assertEqual(extra, [], "根目录下这些条目已被跟踪，会随仓库公开：%s" % extra)

    def test_only_reviewed_third_party_notices_and_readme_images_are_tracked(self):
        self.require_git()
        files = self.git("ls-files", "-z", "--", "third_party", "docs/*.png")
        self.assertEqual(files.returncode, 0, files.stderr)
        self.assertEqual(set(files.stdout.rstrip("\0").split("\0")), {
            "third_party/huskarui/LICENSE", "third_party/huskarui/README.md",
            "docs/vocalis.png", "docs/workbench.png",
        })

    def test_whitelist_opens_no_unpublished_root_entry(self):
        self.require_git()
        negated = self.negated_root_entries()
        self.assertIn("voicepack_ui", negated, "没解析出任何放行条目，守卫已空转")
        extra = sorted(negated - PUBLISHED_ROOT_ENTRIES)
        self.assertEqual(extra, [], "这些根条目被放行行点名，等于被加白：%s" % extra)

    def test_every_local_root_entry_outside_the_published_set_is_ignored(self):
        self.require_git()
        # 这条是本机才有价值的：任何新出现的工具目录或临时产物，只要不在发布清单里，
        # 就必须仍然被忽略规则挡住。不点名，所以既盖今天也盖以后。
        local = {p.name for p in ROOT.iterdir()} | {p.name for p in ROOT.glob(".*") if p.is_dir()}
        outside = sorted(local - PUBLISHED_ROOT_ENTRIES - {".git", ".github"})
        if not outside:
            # 干净克隆里可能一个清单外条目都没有：那是平凡为真，不该记成通过，显式跳过。
            self.skipTest("工作树根目录没有清单外条目，本条本轮无适用对象")
        for name in outside:
            with self.subTest(entry=name):
                self.assertEqual(self.git("check-ignore", "-q", name).returncode, 0,
                                 "%s 未被忽略，一次全量 add 就会把它带进公开面" % name)


if __name__ == "__main__":
    unittest.main()
