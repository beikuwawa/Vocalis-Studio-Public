"""storage 的观测出口与 publish_new_directory 有界重试。

retry_stats()/reset_retry_stats() 是「真实装机到底触发了几次重试」唯一的进程内读数口，
publish_new_directory 则是另一套独立实现的有界共享重试：它绝不覆盖已存在的目标，且对
WinError 5/32/33 走自己的 8 档线性阶梯（写死 time.sleep，不接受注入的 sleep 形参）。
两条路径此前都没有被执行到过。
"""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from voicepack_backend import storage


def winerror_error(winerror, factory=PermissionError):
    # 必须是四参形状：两参构造出来的 PermissionError.winerror 是 None，判据认不出来。
    return factory(13, "injected", None, winerror)


class RetryStatsTests(unittest.TestCase):
    def setUp(self):
        storage.reset_retry_stats()
        self.addCleanup(storage.reset_retry_stats)
        temporary = TemporaryDirectory(prefix="voicewt storage stats ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_stats_count_every_real_retry_and_reset_empties_them(self):
        calls = []

        def flaky():
            calls.append(len(calls))
            if len(calls) == 1:
                raise winerror_error(5)
            return "landed"

        slept = []
        self.assertEqual(storage.retry_stats(), {})
        result = storage.retry_on_transient_handle(flaky, sleep=slept.append, label="unit")
        self.assertEqual(result, "landed")
        self.assertEqual(storage.retry_stats(), {5: 1})
        storage.reset_retry_stats()
        self.assertEqual(storage.retry_stats(), {})

    def test_stats_are_a_snapshot_so_callers_cannot_mutate_the_module_global(self):
        calls = []

        def flaky():
            calls.append(len(calls))
            if len(calls) == 1:
                raise winerror_error(32)
            return "landed"

        storage.retry_on_transient_handle(flaky, sleep=lambda _s: None)
        self.assertEqual(len(calls), 2)
        snapshot = storage.retry_stats()
        snapshot[32] = 999
        snapshot["injected"] = True
        self.assertEqual(storage.retry_stats(), {32: 1})

    def test_non_transient_winerrors_are_never_counted(self):
        def refused():
            raise winerror_error(183)

        with self.assertRaises(OSError):
            storage.retry_on_transient_handle(refused, sleep=lambda _s: None)
        self.assertEqual(storage.retry_stats(), {})


class PublishNewDirectoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="voicewt storage publish ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "stage"
        self.source.mkdir()
        (self.source / "member.txt").write_text("payload", encoding="utf-8")
        self.destination = self.root / "installed"

    def publish_with_rename(self, outcomes):
        """让前若干次 rename 抛指定异常，其余走真实实现。"""
        real = Path.rename
        state = {"calls": 0}

        def scripted(self_path, target):
            index = state["calls"]
            state["calls"] += 1
            if index < len(outcomes):
                outcome = outcomes[index]
                if outcome is not None:
                    raise outcome
            return real(self_path, target)

        with patch.object(Path, "rename", scripted):
            storage.publish_new_directory(self.source, self.destination)
        return state["calls"]

    def test_existing_destination_is_refused_and_never_replaced(self):
        self.destination.mkdir()
        (self.destination / "keep.txt").write_text("do not touch", encoding="utf-8")
        with self.assertRaises(FileExistsError) as caught:
            storage.publish_new_directory(self.source, self.destination)
        self.assertIn("目标目录已存在，未覆盖", str(caught.exception))
        self.assertTrue((self.source / "member.txt").is_file(), "拒绝发布后源目录必须原样保留")
        self.assertEqual((self.destination / "keep.txt").read_text(encoding="utf-8"), "do not touch")

    def test_transient_share_conflicts_are_absorbed_by_the_linear_ladder(self):
        delays = []
        with patch.object(storage.time, "sleep", delays.append):
            calls = self.publish_with_rename([winerror_error(32), winerror_error(5), winerror_error(33)])
        self.assertEqual(calls, 4)
        # 钉住阶梯的公式本身，不是它四舍五入后的样子：防止后人「顺手统一成满档」。
        self.assertEqual(delays, [.05 * (attempt + 1) for attempt in range(3)])
        self.assertTrue((self.destination / "member.txt").is_file())
        self.assertFalse(self.source.exists())

    def test_persistent_refusal_walks_the_whole_ladder_then_raises_the_original_error(self):
        delays = []
        with patch.object(storage.time, "sleep", delays.append):
            with self.assertRaises(PermissionError) as caught:
                self.publish_with_rename([winerror_error(5)] * 99)
        self.assertEqual(caught.exception.winerror, 5)
        self.assertEqual(delays, [0.05 * (attempt + 1) for attempt in range(7)])
        self.assertEqual(len(delays), 7)
        self.assertTrue((self.source / "member.txt").is_file())
        self.assertFalse(self.destination.exists())

    def test_a_non_transient_permission_error_raises_immediately_without_sleeping(self):
        delays = []
        with patch.object(storage.time, "sleep", delays.append):
            with self.assertRaises(PermissionError) as caught:
                self.publish_with_rename([winerror_error(183)])
        self.assertEqual(caught.exception.winerror, 183)
        self.assertEqual(delays, [])


if __name__ == "__main__":
    unittest.main()
