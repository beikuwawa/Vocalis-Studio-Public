"""Validate newly generated dataset artifacts, not a process exit code."""

import wave
from pathlib import Path


def _lines(path):
    with Path(path).open("r", encoding="utf-8") as handle:
        return [line.rstrip("\r\n") for line in handle if line.strip()]


def _file(path):
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("本次任务缺少非空产物：%s" % path)


def validate_dataset(stage, directory, samples, version, tensors=False):
    directory = Path(directory)
    names = {sample["name"] for sample in samples}
    artifacts = []
    text_records = {}
    if stage in ("1a", "all", "gpt"):
        path = directory / "2-name2text.txt"
        _file(path)
        for line in _lines(path):
            fields = line.split("\t")
            if len(fields) != 4 or not fields[1].strip() or not fields[3].strip():
                raise ValueError("1A文本产物包含空或损坏记录：%s" % path)
            if fields[0] in text_records:
                raise ValueError("1A文本产物包含重复样本：%s" % fields[0])
            text_records[fields[0]] = fields
        if set(text_records) != names:
            raise ValueError("1A样本数量不一致；缺失：%s；多出：%s" % (sorted(names-set(text_records))[:8], sorted(set(text_records)-names)[:8]))
        artifacts.append(str(path))
        expected_bert = {sample["name"] + ".pt" for sample in samples if sample["language"] == "zh"}
        existing_bert = {path.name for path in (directory / "3-bert").glob("*.pt")} if stage != "gpt" else expected_bert
        if existing_bert != expected_bert:
            raise ValueError("BERT产物集合与本次中文样本不一致")
        # GPT's real Text2SemanticDataset consumes phonemes and semantic tokens only.
        for sample in (samples if stage != "gpt" else ()):
            if sample["language"] == "zh":
                path = directory / "3-bert" / (sample["name"] + ".pt")
                _file(path)
                if tensors:
                    import torch
                    value = torch.load(str(path), map_location="cpu", weights_only=True)
                    phones = text_records[sample["name"]][1].split(" ")
                    if value.ndim != 2 or value.shape[0] != 1024 or value.shape[-1] != len(phones) or not torch.isfinite(value).all():
                        raise ValueError("BERT特征不可用：%s" % path)
                artifacts.append(str(path))
    if stage in ("1b", "all"):
        for relative, expected in (("4-cnhubert", {name + ".pt" for name in names}), ("5-wav32k", names)):
            actual = {path.name for path in (directory / relative).iterdir() if path.is_file()} if (directory / relative).is_dir() else set()
            if actual != expected:
                raise ValueError("%s产物集合与本次样本不一致" % relative)
        if "Pro" in version:
            actual = {path.name for path in (directory / "7-sv_cn").glob("*.pt")}
            if actual != {name + ".pt" for name in names}:
                raise ValueError("Pro特征产物集合与本次样本不一致")
        for sample in samples:
            ssl = directory / "4-cnhubert" / (sample["name"] + ".pt")
            wav = directory / "5-wav32k" / sample["name"]
            _file(ssl)
            _file(wav)
            with wave.open(str(wav), "rb") as handle:
                if handle.getframerate() != 32000 or handle.getnchannels() != 1 or handle.getsampwidth() != 2 or not handle.getnframes():
                    raise ValueError("1B音频产物格式错误：%s" % wav)
            if tensors:
                import torch
                value = torch.load(str(ssl), map_location="cpu", weights_only=True)
                if value.ndim != 3 or tuple(value.shape[:2]) != (1, 768) or not value.shape[-1] or not torch.isfinite(value).all():
                    raise ValueError("HuBERT特征不可用：%s" % ssl)
            artifacts += [str(ssl), str(wav)]
            if "Pro" in version:
                sv = directory / "7-sv_cn" / (sample["name"] + ".pt")
                _file(sv)
                if tensors:
                    import torch
                    value = torch.load(str(sv), map_location="cpu", weights_only=True)
                    if value.numel() != 20480 or not torch.isfinite(value).all():
                        raise ValueError("Pro说话人特征不可用：%s" % sv)
                artifacts.append(str(sv))
    if stage in ("1c", "all", "gpt"):
        path = directory / "6-name2semantic.tsv"
        _file(path)
        lines = _lines(path)
        if not lines or lines[0] != "item_name\tsemantic_audio":
            raise ValueError("1C语义产物表头错误")
        records = {}
        for line in lines[1:]:
            fields = line.split("\t")
            if len(fields) != 2 or fields[0] in records:
                raise ValueError("1C语义产物有损坏或重复记录")
            try:
                tokens = [int(value) for value in fields[1].split()]
            except ValueError:
                raise ValueError("1C语义token不是整数：%s" % fields[0])
            if not tokens or any(value < 0 or value >= 1024 for value in tokens):
                raise ValueError("1C语义token为空或超出模型词表：%s" % fields[0])
            records[fields[0]] = tokens
        if set(records) != names:
            raise ValueError("1C语义产物样本集合与本次输入不一致；缺失：%s" % sorted(names-set(records))[:8])
        artifacts.append(str(path))
    return artifacts


def validate_fresh_exports(model_dir, kind, after_timestamp=0, export_dir=None):
    model_dir = Path(model_dir)
    suffix = ".pth" if kind == "sovits_train" else ".ckpt"
    exports = sorted(path for path in (Path(export_dir) if export_dir else model_dir / "exports").glob("*" + suffix)
                     if path.stat().st_size and path.stat().st_mtime >= after_timestamp)
    checkpoints = sorted(path for path in (model_dir / "checkpoints").rglob("*" + suffix)
                         if path.stat().st_size and path.stat().st_mtime >= after_timestamp)
    if not exports:
        raise ValueError("训练未产生本次运行的推理导出权重；不能登记成功")
    if not checkpoints:
        raise ValueError("训练未产生本次运行的可恢复检查点；不能登记成功")
    return [str(path) for path in exports], [str(path) for path in checkpoints]
