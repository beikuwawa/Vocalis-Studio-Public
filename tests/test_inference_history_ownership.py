"""validate_inference_items 的历史请求归属守卫（309 行）。

取消任务的恢复路径会带着**过去某个根目录**冻结下来的请求记录回来；如果那份记录的项目
路径其实指向别处，就不能把它的产物当成当前项目的来校验——校验本身要用 stdlib、不加载
GSV/torch，正因为它是恢复路径上唯一还在把关的一环。这条拒绝分支此前从未被执行到过。
"""

import tempfile
import unittest
from pathlib import Path

from voicepack_backend.inference import validate_inference_items
from voicepack_backend.storage import write_json


def request_for(project_path):
    return {"project_id": "project1", "speaker_id": "speaker1", "task_id": "task1",
            "gsv_version": "v4", "project_path": str(project_path),
            "parameters": {"air_context": {}}, "inputs": {}}


class HistoricalRequestOwnership(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="voicewt inference ownership ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.current = self.root / "当前项目"
        self.other = self.root / "别的项目"
        for directory in (self.current, self.other):
            directory.mkdir()
            # 真项目描述：根之外没有 recorded_root 锚点时，resolve_project_path 会来读它
            # 找旧布局的历史根；缺这个文件会先 FileNotFoundError，走不到归属守卫那一行。
            write_json(directory / "project.json",
                       {"layout_version": 2, "project_id": directory.name,
                        "speakers": [{"id": "speaker1", "name": "说话人"}]})

    def test_a_request_pointing_outside_the_given_root_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            validate_inference_items(request_for(self.other), {}, project_root=self.current)
        self.assertIn("历史推理请求不属于当前项目", str(caught.exception))

    def test_a_request_under_the_root_by_another_spelling_is_accepted_and_moves_on(self):
        # 同一个目录换个写法（相对、带 ..、大小写差异）不该被误判成「别的根」：
        # 守卫放行后才会撞上后面的归属校验，这个先后顺序本身就是断言。
        spelled = self.current / "子目录" / ".."
        with self.assertRaises(ValueError) as caught:
            validate_inference_items(request_for(spelled), {}, project_root=self.current)
        self.assertNotIn("历史推理请求不属于当前项目", str(caught.exception))
        self.assertIn("归属不一致", str(caught.exception))

    def test_without_a_project_root_the_guard_is_skipped_entirely(self):
        # 默认 project_root=None 时行为必须与今天完全一致：不解析、不拒绝。
        with self.assertRaises(ValueError) as caught:
            validate_inference_items(request_for(self.other), {})
        self.assertNotIn("历史推理请求不属于当前项目", str(caught.exception))
        self.assertIn("归属不一致", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
