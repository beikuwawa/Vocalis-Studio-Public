"""新建项目的目录改名必须扛过杀软的瞬时句柄占用——B 类排除的边界修正。

``deployment.publish_extracted`` 那类「有状态大树 + journal + 续跑」保持排除（真 B 类）；
``ProjectStore.create_project`` 是新建场景：``validate_project_name`` 刚保证目标不存在，
``os.rename`` 要么整体成功要么整体失败，失败则 ``finally`` 清理 staging——重试安全。
改前实测：360 扫 ``verification/test_tmp`` 时，test_audio_workspace 的 setUp 连环爆
「创建项目失败：[WinError 5]」，一次全量 3 条 ERROR 全是这一处。

注入驱动：替身 ``os.rename`` 按谓词拒绝（真实 WinError 形状 errno 13 + winerror 5），
退避保持真实（一次拒绝只多等 0.05 秒）。断言的是盘上状态：目录就位、project.json 可读、
项目能打开、无 ``.voicepack-creating-`` 残留——不是只断言"没抛异常"。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voicepack_ui.project_store import ProjectDraft, ProjectStore


class _RenameDenier:
    """os.rename 替身：按谓词拒绝指定次数，形状是真实 WinError（errno 13 + winerror 5）。"""

    def __init__(self, predicate, denials=1, winerror=5):
        self.real = os.rename
        self.predicate = predicate
        self.denials = denials
        self.winerror = winerror
        self.hits = 0

    def __call__(self, src, dst, *args, **kwargs):
        if self.denials > 0 and self.predicate(Path(src), Path(dst)):
            self.denials -= 1
            self.hits += 1
            raise PermissionError(13, "模拟的句柄占用", None, self.winerror)
        return self.real(src, dst, *args, **kwargs)


class CreationRenameRetryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="creation_retry_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.projects = self.root / "projects"
        self.store = ProjectStore(self.root / "recent.json")

    def _create(self):
        return self.store.create_project(ProjectDraft(
            category="air", name="重试项目", parent_dir=self.projects,
            language="zh", speakers=["甲"]))

    def test_one_transient_denial_of_the_creation_rename_still_creates_the_project(self):
        denier = _RenameDenier(lambda src, dst: src.name.startswith(".voicepack-creating-"))
        with mock.patch.object(os, "rename", denier):
            destination = self._create()
        self.assertEqual(denier.hits, 1, "改名必须真的被拒绝过一次，否则用例没有取到证据")
        # 盘上状态：目录真的就位、配置真的可读、项目真的能打开。
        self.assertTrue(destination.is_dir())
        config = self.store.load_project(destination)
        self.assertEqual(config["name"], "重试项目")
        self.assertEqual(config["category"], "air")
        self.assertEqual([row["name"] for row in config["speakers"]], ["甲"])
        from voicepack_backend.project_paths import project_descriptor_path
        self.assertTrue(project_descriptor_path(destination).is_file())
        self.assertEqual(list(self.projects.glob(".voicepack-creating-*")), [],
                         "不得留下 staging 残留")

    def test_a_persistent_denial_still_cleans_staging_and_keeps_the_target_absent(self):
        denier = _RenameDenier(lambda src, dst: src.name.startswith(".voicepack-creating-"),
                               denials=99)
        with mock.patch.object(os, "rename", denier), \
                mock.patch("time.sleep", lambda seconds: None):
            with self.assertRaisesRegex(Exception, "创建项目失败"):
                self._create()
        self.assertGreaterEqual(denier.hits, 6, "重试必须真的发生（attempts=6）")
        self.assertFalse((self.projects / "重试项目").exists(), "持久失败不得留下半就位目标")
        self.assertEqual(list(self.projects.glob(".voicepack-creating-*")), [],
                         "持久失败后 staging 必须被 finally 清掉")


if __name__ == "__main__":
    unittest.main()
