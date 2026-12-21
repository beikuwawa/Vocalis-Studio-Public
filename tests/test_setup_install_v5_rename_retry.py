"""V5 源码就位的目录改名必须扛过瞬时句柄占用——新建场景，非 B 类。

``setup_install.Installer._ensure_v5_source`` 的 ``os.rename(source, self.v5)``：改名前
一行刚确认目标不存在（出现安装竞争直接报错不覆盖），改名是新建场景的最后一步，整体
成功或整体失败，失败时校验过的暂存树原样保留、交给既有续跑路径。与
``deployment.publish_extracted`` 的 B 类排除不同——这里改名之前没有 journal 要保，
重试不会掩盖"该交给续跑处理"的中断：耗尽后抛的还是同一个原始异常。

注入驱动：替身 ``os.rename`` 按谓词拒绝（真实 WinError 形状），``v5_deployment.source``
与 ``read_json``、``_baseline`` 打桩，不下载、不拷贝真树。断言的是盘上状态：目标树真的
就位、暂存树真的被移走。
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voicepack_backend import setup_install, v5_deployment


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


class V5SourceRenameRetryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="v5_rename_retry_")
        self.addCleanup(temporary.cleanup)
        self.installer = setup_install.Installer(Path(temporary.name) / "应用")
        # _ensure_v5_source 的邻居步骤按测试边界打桩：基线对拍恒等、清单恒匹配，
        # 只有 rename 这一步是本用例的对象。
        self.installer._baseline = lambda target, v5=False: ({"files": []}, "指纹")
        # Projection/identity is tested separately with a real source fixture;
        # this case injects only the Windows rename failure boundary.
        self.installer._project_owned_source = lambda target, v5=False: Path("unused baseline")
        self.manifest = {"bundle_id": v5_deployment.BUNDLE_ID,
                         "commit": v5_deployment.COMMIT, "source_fingerprint": "指纹"}
        self.shadow_bundle = (self.installer.stage / "v5-source-app" / "tool/gsv/bundles"
                              / v5_deployment.BUNDLE_ID)

    def _fake_v5_source(self, shadow):
        source = shadow / "tool/gsv/bundles" / v5_deployment.BUNDLE_ID
        (source / "GPT_SoVITS").mkdir(parents=True)
        (source / "GPT_SoVITS" / "marker.txt").write_text("fake source", encoding="utf-8")
        # 改名成功后 _v5_source() 会检查清单文件的存在性（内容走打桩的 read_json）。
        (source / "component_manifest.json").write_text("{}", encoding="utf-8")

    def _run(self, denier):
        with mock.patch.object(v5_deployment, "source", side_effect=self._fake_v5_source), \
                mock.patch.object(setup_install, "read_json", return_value=self.manifest), \
                mock.patch.object(os, "rename", denier):
            return self.installer._ensure_v5_source()

    def test_one_transient_denial_of_the_v5_rename_still_publishes(self):
        denier = _RenameDenier(lambda src, dst: Path(dst).name == v5_deployment.BUNDLE_ID)
        self.assertEqual(self._run(denier), "installed")
        self.assertEqual(denier.hits, 1, "改名必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertTrue((self.installer.v5 / "GPT_SoVITS" / "marker.txt").is_file(),
                        "盘上必须真的就位")
        self.assertFalse(self.shadow_bundle.exists(), "改名必须真的把暂存树移走")

    def test_a_persistent_denial_keeps_the_staged_source_for_the_resume_path(self):
        denier = _RenameDenier(lambda src, dst: Path(dst).name == v5_deployment.BUNDLE_ID,
                               denials=99)
        with mock.patch("time.sleep", lambda seconds: None), \
                self.assertRaises(PermissionError):
            self._run(denier)
        self.assertGreaterEqual(denier.hits, 6, "重试必须真的发生（attempts=6）")
        self.assertTrue(self.shadow_bundle.is_dir(), "持久失败时校验过的暂存树必须原样保留")
        self.assertFalse(self.installer.v5.exists(), "目标不得半就位")


if __name__ == "__main__":
    unittest.main()
