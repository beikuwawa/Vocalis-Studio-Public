"""GSV 合成落盘的换入点：`.wav.pending` → 正式 .wav 必须扛住瞬时句柄占用。

现场（voicepack_backend/inference.py 的 synthesize_jobs）此前是裸 `os.rename` + finally 裸
`temporary.unlink()`（连 missing_ok 都没有）：刚落盘的 WAV 正是杀软/索引器最爱短暂握住的形态，
一次 WinError 32/5 拒绝就毁掉一条已经生成完成的音频；而清理一旦也被拒，报出来的失败会变成
「删不掉 pending 文件」，把换入的真实原因挤到 __context__ 里。

consume_audio 依赖 numpy——主 venv 里没有它，项目既有做法是跳进打包运行时子进程、缺组件就
skipTest。这里整段桩掉 consume_audio，让 WAV 写入、rename 换入、换入后的回读解码校验都在本进程
真实执行，所以这些用例不依赖 tool/gsv 是否部署、不会 skip。

synthesize_jobs 的逐条异常处理是分两档的（复核后才写准）：普通 ValueError 只记该条失败并继续，
而 OSError 被 is_system_inference_error（inference.py:357-361）判成系统级错误——置 pause_reason
并中断整批。所以本加固真正的收益是「瞬时 32/5 不再把整批判停」，永久拒绝仍然照原样停批；
两条批量用例都喂多条 job，否则这一档断不到（单条 job 时 pause 与「只有一条失败」不可区分）。
"""

import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import inference


class InferencePendingSwapTests(unittest.TestCase):
    FRAMES = 800

    class _Pcm:
        """替 numpy 数组提供 synthesize_jobs 真正用到的两个方法。"""

        def astype(self, _dtype, copy=False):
            return self

        def tobytes(self):
            return b"\x01\x02" * InferencePendingSwapTests.FRAMES

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="inference_swap_")
        self.addCleanup(temporary.cleanup)
        self.output = Path(temporary.name) / "output"
        self.output.mkdir()

    def _jobs(self, count=1):
        return [{"item_id": "item%d" % index, "index": index, "text": "テスト%d" % index,
                 "input": {"text": "テスト%d" % index}} for index in range(1, count + 1)]

    def _run(self, rename=None, unlink=None, count=1):
        def consume(_generator):
            return (24000, self._Pcm(), {"frames": self.FRAMES,
                                         "duration_seconds": self.FRAMES / 24000,
                                         "peak": .5, "rms": .2, "finite": True, "non_silent": True})

        class _Engine:
            def run(self, _item):
                return iter([])

        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.object(inference, "consume_audio", consume))
        if rename is not None:
            stack.enter_context(patch.object(os, "rename", rename))
        if unlink is not None:
            stack.enter_context(patch.object(os, "unlink", unlink))
        return inference.synthesize_jobs(_Engine(), self._jobs(count), self.output, lambda *a, **k: None)

    def test_a_transient_denial_of_the_pending_rename_still_publishes_every_wav(self):
        """三条 job、只拒第一次：加固前这会把整批判停，现在应全部照常发布。"""
        real_rename = os.rename
        denied = [True]

        def flaky(src, dst, *_args, **_kwargs):
            if denied[0]:
                denied[0] = False
                raise PermissionError(13, "模拟的句柄占用", None, 32)
            return real_rename(src, dst, *_args, **_kwargs)

        _results, item_results, stats = self._run(rename=flaky, count=3)
        self.assertEqual([row["status"] for row in item_results], ["succeeded"] * 3, item_results)
        self.assertEqual((stats["succeeded"], stats["failed"]), (3, 0))
        self.assertNotIn("pause_reason", stats, "瞬时拒绝不该把批量拖进暂停态")
        published = [Path(row["audio_path"]) for row in item_results]
        self.assertEqual(sorted(str(path.parent) for path in published), [str(self.output)] * 3)
        for path in published:
            self.assertEqual(path.stat().st_size, self.FRAMES * 2 + 44, "应为完整 PCM16 单声道 WAV")
        self.assertEqual(list(self.output.glob("*.pending")), [], "换入后不得留下 pending 文件")

    def test_a_denied_pending_cleanup_does_not_mask_the_rename_failure(self):
        import time as time_module

        def always_denied(src, dst, *_args, **_kwargs):
            raise PermissionError(13, "换入被模拟的句柄占用", None, 5)

        def denied_unlink(path, *_args, **_kwargs):
            raise PermissionError(33, "清理被模拟的句柄占用", None, 32)

        with patch.object(time_module, "sleep", lambda seconds: None):
            _results, item_results, stats = self._run(rename=always_denied, unlink=denied_unlink)
        self.assertEqual(stats["failed"], 1)
        error = item_results[0]["error"]
        self.assertIn("换入被模拟的句柄占用", error)
        self.assertNotIn("清理被", error, "清理失败不得盖掉换入的真实失败")
        self.assertFalse(list(self.output.glob("item_*.wav")), "换入没成功时不该有正式文件")

    def test_a_permanent_rename_denial_still_pauses_the_rest_of_the_batch(self):
        """批量语义不回退，且必须用多条才断得到：永久拒绝（winerror 5 不是瞬时档）仍要
        记该条失败、停掉整批，剩下的条目留在 pending 而不是被悄悄跳过。

        复核发现 synthesize_jobs 把 OSError 归为系统级错误（inference.py:357-361），会置
        pause_reason 并 break；只喂一条 job 的用例对这件事是空断言，所以这里给三条。
        """
        import time as time_module

        def always_denied(src, dst, *_args, **_kwargs):
            raise PermissionError(13, "换入被模拟的句柄占用", None, 5)

        with patch.object(time_module, "sleep", lambda seconds: None):
            _results, item_results, stats = self._run(rename=always_denied, count=3)
        self.assertEqual([row["status"] for row in item_results], ["failed", "pending", "pending"])
        self.assertEqual((stats["processed"], stats["succeeded"], stats["failed"]), (1, 0, 1))
        self.assertEqual(stats["pending"], 2)
        self.assertIn("换入被模拟的句柄占用", stats["pause_reason"])
        self.assertFalse(list(self.output.glob("item_*.wav")))


if __name__ == "__main__":
    unittest.main()
