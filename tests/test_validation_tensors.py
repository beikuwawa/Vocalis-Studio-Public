"""validate_dataset 的张量分支：主 venv 没有 torch，用 sys.modules 注入假模块真实驱动。

这三处 `torch.load(..., weights_only=True)` 只在内置 GSV 运行时里执行，本机 tool/ 为空、
主 venv 也没有 torch，所以既有套件从未进入过这些分支。这里注入一个只实现 load/isfinite
的假 torch，让 shape 与有限性判据真的跑起来；同时钉住 weights_only=True——按提交记录这三处
是特意从 False 收紧的，退回 False 会让不受信任的数据集产物获得任意代码执行面。
"""

import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from voicepack_backend import validation

PHONES = "p1 p2 p3"


class FakeTensor:
    def __init__(self, shape, finite=True, numel=None):
        self.shape = tuple(shape)
        self.ndim = len(self.shape)
        self._numel = 1 if numel is None else numel
        self._finite = finite

    def numel(self):
        return self._numel


class FakeFinite:
    def __init__(self, value):
        self._value = value

    def all(self):
        return self._value


class FakeTorch:
    """按产物目录名决定返回什么形状的张量；记录每一次 load 的关键字参数。"""

    def __init__(self, overrides=None):
        self.loads = []
        self.overrides = overrides or {}

    def _shape_for(self, path):
        parent = Path(path).parent.name
        if parent in self.overrides:
            return self.overrides[parent]
        if parent == "3-bert":
            return FakeTensor((1024, len(PHONES.split(" "))))
        if parent == "4-cnhubert":
            return FakeTensor((1, 768, 5))
        if parent == "7-sv_cn":
            return FakeTensor((1,), numel=20480)
        raise AssertionError("未预期的张量加载：%s" % path)

    def load(self, path, **kwargs):
        self.loads.append(kwargs)
        return self._shape_for(path)

    def isfinite(self, value):
        return FakeFinite(getattr(value, "_finite", True))


class ValidateDatasetTensors(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="voicewt validation ")
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "dataset"
        self.samples = [{"name": "s1", "language": "zh"}]
        self.names = {"s1"}
        self.build("v2Pro")

    def build(self, version):
        self.version = version
        text = self.directory / "2-name2text.txt"
        text.parent.mkdir(parents=True, exist_ok=True)
        text.write_text("s1\t%s\t\t%s\n" % (PHONES, "台词文本"), encoding="utf-8")
        for relative in ("3-bert/s1.pt", "4-cnhubert/s1.pt"):
            self.blob(relative)
        if "Pro" in version:
            self.blob("7-sv_cn/s1.pt")
        wav = self.directory / "5-wav32k" / "s1"
        wav.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(wav), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(32000)
            audio.writeframes(struct.pack("<h", 1234) * 64)
        semantic = self.directory / "6-name2semantic.tsv"
        semantic.write_text("item_name\tsemantic_audio\ns1\t0 512 1023\n", encoding="utf-8")

    def blob(self, relative):
        path = self.directory / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x00" * 16)

    def run_tensors(self, overrides=None, stage="all"):
        fake = FakeTorch(overrides)
        with mock.patch.dict(sys.modules, {"torch": fake}):
            artifacts = validation.validate_dataset(stage, self.directory, self.samples,
                                                    self.version, tensors=True)
        return artifacts, fake

    def test_wellformed_features_pass_and_every_load_pins_weights_only(self):
        artifacts, fake = self.run_tensors()
        self.assertEqual(len(fake.loads), 3)
        for kwargs in fake.loads:
            self.assertTrue(kwargs["weights_only"], "张量加载必须钉住 weights_only=True")
            self.assertEqual(kwargs["map_location"], "cpu")
        joined = "\n".join(artifacts)
        self.assertIn("3-bert", joined)
        self.assertIn("4-cnhubert", joined)
        self.assertIn("7-sv_cn", joined)

    def test_bert_feature_with_wrong_rank_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"3-bert": FakeTensor((1024, 3, 1))})
        self.assertIn("BERT特征不可用", str(caught.exception))

    def test_bert_feature_with_wrong_channel_count_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"3-bert": FakeTensor((768, len(PHONES.split(" "))))})
        self.assertIn("BERT特征不可用", str(caught.exception))

    def test_bert_feature_whose_length_disagrees_with_the_phone_count_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"3-bert": FakeTensor((1024, len(PHONES.split(" ")) + 1))})
        self.assertIn("BERT特征不可用", str(caught.exception))

    def test_non_finite_bert_feature_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"3-bert": FakeTensor((1024, 3), finite=False)})
        self.assertIn("BERT特征不可用", str(caught.exception))

    def test_hubert_feature_with_wrong_leading_shape_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"4-cnhubert": FakeTensor((2, 768, 5))})
        self.assertIn("HuBERT特征不可用", str(caught.exception))

    def test_hubert_feature_with_wrong_rank_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"4-cnhubert": FakeTensor((1, 768))})
        self.assertIn("HuBERT特征不可用", str(caught.exception))

    def test_hubert_feature_with_empty_time_axis_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"4-cnhubert": FakeTensor((1, 768, 0))})
        self.assertIn("HuBERT特征不可用", str(caught.exception))

    def test_pro_speaker_feature_with_wrong_element_count_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"7-sv_cn": FakeTensor((1,), numel=20481)})
        self.assertIn("Pro说话人特征不可用", str(caught.exception))

    def test_non_finite_pro_speaker_feature_is_rejected(self):
        with self.assertRaises(ValueError) as caught:
            self.run_tensors({"7-sv_cn": FakeTensor((1,), finite=False, numel=20480)})
        self.assertIn("Pro说话人特征不可用", str(caught.exception))

    def test_non_pro_version_never_touches_the_speaker_feature_branch(self):
        self.build("v2")
        artifacts, fake = self.run_tensors()
        self.assertEqual(len(fake.loads), 2)
        self.assertNotIn("7-sv_cn", "\n".join(artifacts))

    def test_tensors_off_never_imports_torch(self):
        # tensors=False 是本仓库主 venv 的常态：这条分支必须完全不碰 torch。
        sentinel = mock.Mock()
        with mock.patch.dict(sys.modules, {"torch": sentinel}):
            artifacts = validation.validate_dataset("all", self.directory, self.samples,
                                                    self.version, tensors=False)
        self.assertFalse(sentinel.load.called)
        self.assertIn("3-bert", "\n".join(artifacts))


if __name__ == "__main__":
    unittest.main()
