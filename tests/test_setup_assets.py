"""只覆盖 setup_assets 的写路径与收据校验；真实下载/发布链由 verification 下的人工验收覆盖。

全部离线：零网络、零子进程，tmp 目录 + addCleanup（风格照 tests/test_deployment.py）。
已知的不测边界与理由：
- _safe_extract 的 resolve/符号链接越界分支（_under 的 is_symlink 检查）在 Windows 上
  需要特权或开发者模式才能造符号链接，不在本机 CI 复现，不测；
- ensure_shared_assets 的 complete 分支要求对约 1.9 GB 固定资产做真哈希，
  patch 掉 file_hash 等于没测，放弃；其 conflict 早退分支在此覆盖，
  而 "先部署旧GSV" 守卫已由 tests/test_component_plan.py:135 覆盖，不重复；
- ensure_extractor 的 :384 缺 exe 分支在 :381 的 _require 之后不可达，不测；
- _safe_extract 的 10000 成员上限分支需要大夹具（0.3-1 s 制造），低价值，不测。
"""

import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import setup_assets


class TempAppCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="setup_assets_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


class PublishMissingTests(TempAppCase):
    def test_hard_link_publishes_verified_bytes(self):
        staged = self.root / "stage/pinned.bin"
        staged.parent.mkdir()
        staged.write_bytes(b"pinned payload")
        destination = self.root / "tool/gsv/target.bin"
        setup_assets._publish_missing(staged, destination)
        self.assertEqual(destination.read_bytes(), b"pinned payload")

    def test_existing_identical_target_is_left_untouched_silently(self):
        staged = self.root / "stage/pinned.bin"
        staged.parent.mkdir()
        staged.write_bytes(b"pinned payload")
        destination = self.root / "tool/gsv/target.bin"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"pinned payload")
        with patch.object(setup_assets.os, "link", side_effect=FileExistsError):
            setup_assets._publish_missing(staged, destination)  # 静默返回，不抛不覆盖
        self.assertEqual(destination.read_bytes(), b"pinned payload")

    def test_existing_different_target_raises_competition_and_keeps_it(self):
        staged = self.root / "stage/pinned.bin"
        staged.parent.mkdir()
        staged.write_bytes(b"pinned payload")
        destination = self.root / "tool/gsv/target.bin"
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b"user content")
        with patch.object(setup_assets.os, "link", side_effect=FileExistsError):
            with self.assertRaisesRegex(setup_assets.AssetError, "发布竞争"):
                setup_assets._publish_missing(staged, destination)
        self.assertEqual(destination.read_bytes(), b"user content")

    @unittest.skipUnless(os.name == "nt", "os.rename 回落分支只在 Windows 上启用")
    def test_denied_link_falls_back_to_rename(self):
        staged = self.root / "stage/pinned.bin"
        staged.parent.mkdir()
        staged.write_bytes(b"pinned payload")
        destination = self.root / "tool/gsv/target.bin"
        with patch.object(setup_assets.os, "link", side_effect=PermissionError):
            setup_assets._publish_missing(staged, destination)
        self.assertEqual(destination.read_bytes(), b"pinned payload")
        # 注意：nt 回落用 os.rename，它会吃掉 staged 文件本身。
        self.assertFalse(staged.exists())


class SafeExtractTests(TempAppCase):
    def make_zip(self, name, members):
        path = self.root / name
        with zipfile.ZipFile(path, "w") as archive:
            for member, payload in members:
                archive.writestr(member, payload)
        return path

    def make_tar_gz(self, name, members):
        path = self.root / name
        with tarfile.open(path, "w:gz") as archive:
            for member, payload in members:
                data = payload.encode() if isinstance(payload, str) else payload
                info = tarfile.TarInfo(member)
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
        return path

    def test_case_colliding_duplicate_member_is_refused(self):
        archive = self.make_zip("dup.zip", [("a.txt", "one"), ("A.TXT", "two")])
        with self.assertRaisesRegex(setup_assets.AssetError, "重复或大小写冲突"):
            setup_assets._safe_extract(archive, self.root / "out")

    def test_traversal_member_is_refused(self):
        archive = self.make_tar_gz("evil.tar.gz", [("../escape.txt", "nope")])
        with self.assertRaisesRegex(setup_assets.AssetError, "拒绝不安全资源路径"):
            setup_assets._safe_extract(archive, self.root / "out")

    def test_expansion_beyond_the_limit_is_refused(self):
        archive = self.make_zip("fat.zip", [("a.txt", "two")])  # 2 字节 > limit=1
        with self.assertRaisesRegex(setup_assets.AssetError, "展开量超出预期上限"):
            setup_assets._safe_extract(archive, self.root / "out", limit=1)

    def test_clean_tar_gz_extracts_every_regular_member(self):
        archive = self.make_tar_gz("good.tar.gz", [("pkg/a.txt", "one"), ("pkg/b.txt", "two")])
        out = self.root / "out"
        self.assertEqual(setup_assets._safe_extract(archive, out), out)
        self.assertEqual((out / "pkg/a.txt").read_bytes(), b"one")
        self.assertEqual((out / "pkg/b.txt").read_bytes(), b"two")


class EnsureExtractorReceiptTests(TempAppCase):
    # ensure_extractor :381 用真实 SEVEN_ZIP_EXECUTABLE 身份校验，收据条目与 patch 的
    # file_hash 必须返回同一个固定摘要才能走"匹配"分支。
    SHA = setup_assets.SEVEN_ZIP_EXECUTABLE["sha256"]

    def build_component(self, **overrides):
        target = self.root / "tool/7zip"
        (target / "x64").mkdir(parents=True, exist_ok=True)  # subTest 复用同一 tmp 根
        (target / "x64/7za.exe").write_bytes(b"\0" * setup_assets.SEVEN_ZIP_EXECUTABLE["size"])
        receipt = {
            "schema_version": 1, "component": "7zip", "release": "25.01",
            "origin": setup_assets.SEVEN_ZIP_RELEASE,
            "asset_identities": {name: {"size": size, "sha256": digest}
                                 for name, (size, digest) in setup_assets.SEVEN_ZIP_FILES.items()},
            "files": {"x64/7za.exe": dict(setup_assets.SEVEN_ZIP_EXECUTABLE)},
            "published_at": "2026-01-01T00:00:00Z",
        }
        receipt.update(overrides)
        (target / "component_manifest.json").write_text(json.dumps(receipt), encoding="utf8")
        return target

    def test_matching_receipt_returns_the_executable_offline(self):
        target = self.build_component()
        with patch.object(setup_assets, "file_hash", return_value=self.SHA):
            executable = setup_assets.ensure_extractor(self.root)
        self.assertEqual(executable, target / "x64/7za.exe")

    def test_missing_receipt_keeps_the_foreign_component(self):
        target = self.root / "tool/7zip"
        target.mkdir(parents=True)
        (target / "foreign.bin").write_bytes(b"unknown content")
        with self.assertRaisesRegex(setup_assets.AssetError, "没有来源清单"):
            setup_assets.ensure_extractor(self.root)
        self.assertTrue((target / "foreign.bin").is_file())

    def test_mismatched_receipts_raise_and_keep_the_component_intact(self):
        broken = {
            "component": "other", "release": "24.09", "origin": "https://example.invalid/tag",
            "asset_identities": {"7zr.exe": {"size": 1, "sha256": "0" * 64}},
            "files": {"readme.txt": {"size": 1, "sha256": "0" * 64}},  # 不含 x64/7za.exe
        }
        for key, wrong in broken.items():
            with self.subTest(field=key):
                target = self.build_component(**{key: wrong})
                with patch.object(setup_assets, "file_hash", return_value=self.SHA):
                    with self.assertRaises(setup_assets.AssetError):
                        setup_assets.ensure_extractor(self.root)
                self.assertTrue((target / "x64/7za.exe").is_file())
                self.assertTrue((target / "component_manifest.json").is_file())


class EnsureSharedAssetsConflictTests(TempAppCase):
    def test_conflicting_existing_asset_raises_early_with_details(self):
        wrong = self.root / "tool/gsv/GPT_SoVITS/pretrained_models/s1v3.ckpt"
        wrong.parent.mkdir(parents=True)
        wrong.write_bytes(b"not the pinned weight")
        with self.assertRaises(setup_assets.AssetError) as caught:
            setup_assets.ensure_shared_assets(self.root)
        message = str(caught.exception)
        self.assertIn("拒绝覆盖", message)
        self.assertIn("GPT_SoVITS/pretrained_models/s1v3.ckpt", message)
        self.assertIn("大小与固定发布不符", message)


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


class EnsureExtractorRenameRetryTests(TempAppCase):
    """ensure_extractor 的目录就位（extracted → tool/7zip）是新建场景：423 行只放行空占位
    并已 rmdir，目标不存在；extracted 是校验过的完整树，rename 整体成功或整体失败，失败
    时原树留在 stage。瞬时句柄占用（WinError 32/5）值得重试；_publish_missing 的先 link
    后 rename 兜底形态不同，保持 B 类排除不动。

    注入：download / _seven_zip_listing / subprocess.run / file_hash 全部替身，不碰网络
    与真实 7-Zip；只有 rename 是被测对象。断言盘上状态，不是"没抛异常"。
    """

    def _run_extractor(self, denier):
        def fake_download(url, destination, size=None, sha256=None, **kwargs):
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(b"stub-" + destination.name.encode())
            return destination

        def fake_run(command, **kwargs):
            if command[1] == "x":
                extracted = Path(command[3][2:])  # "-o" + extracted
                (extracted / "x64").mkdir(parents=True, exist_ok=True)
                # _require 先查大小再验哈希：按固定发布的真实大小写零，哈希由替身 file_hash 给出。
                (extracted / "x64" / "7za.exe").write_bytes(
                    b"\0" * setup_assets.SEVEN_ZIP_EXECUTABLE["size"])
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(command, 0, stdout="7-Zip 25.01 (x64): 7z", stderr="")

        with patch.object(setup_assets, "download", side_effect=fake_download), \
                patch.object(setup_assets, "_seven_zip_listing", lambda *args, **kwargs: None), \
                patch("subprocess.run", side_effect=fake_run), \
                patch.object(setup_assets, "file_hash",
                             return_value=setup_assets.SEVEN_ZIP_EXECUTABLE["sha256"]), \
                patch.object(os, "rename", denier):
            return setup_assets.ensure_extractor(self.root)

    def test_one_transient_denial_of_the_extractor_rename_still_publishes(self):
        denier = _RenameDenier(lambda src, dst: dst.name == "7zip")
        executable = self._run_extractor(denier)
        self.assertEqual(denier.hits, 1, "改名必须真的被拒绝过一次，否则用例没有取到证据")
        self.assertEqual(executable, self.root / "tool/7zip/x64/7za.exe")
        self.assertTrue((self.root / "tool/7zip/x64/7za.exe").is_file(), "盘上必须真的就位")
        self.assertTrue((self.root / "tool/7zip/component_manifest.json").is_file())
        stage = self.root / "verification/install/extractor"
        leftovers = [entry.name for entry in stage.iterdir() if entry.name.startswith("7zip-extra-")]
        self.assertEqual(leftovers, [], "改名必须真的把校验树移走")

    def test_a_persistent_denial_keeps_the_verified_tree_in_stage(self):
        denier = _RenameDenier(lambda src, dst: dst.name == "7zip", denials=99)
        with patch("time.sleep", lambda seconds: None), self.assertRaises(OSError):
            self._run_extractor(denier)
        self.assertGreaterEqual(denier.hits, 6, "重试必须真的发生（attempts=6）")
        self.assertFalse((self.root / "tool/7zip").exists(), "目标不得半就位")
        stage = self.root / "verification/install/extractor"
        self.assertTrue([entry for entry in stage.iterdir() if entry.name.startswith("7zip-extra-")],
                        "持久失败时校验树必须原样留在 stage")


if __name__ == "__main__":
    unittest.main()
