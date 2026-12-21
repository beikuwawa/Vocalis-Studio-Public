"""Use the bundle's real dataset constructors before launching training.

This process only reads confirmed features; it does not iterate a DataLoader,
create labels, run a model, or change the confirmed dataset.
"""

import argparse
import json
import math
import os
import sys
from pathlib import Path


def validate(spec):
    request, config = spec["request"], spec["config"]
    overlay = Path(spec["overlay"])
    version = request["gsv_version"]
    devices = int(spec.get("num_devices", 1))
    if devices < 1:
        raise ValueError("训练设备数必须为正整数")
    os.environ["version"] = version
    os.environ["hz"] = "25hz"
    sys.path[:0] = [str(overlay / "GPT_SoVITS"), str(overlay)]
    if request["kind"] == "gpt_train":
        from AR.data.dataset import Text2SemanticDataset
        dataset = Text2SemanticDataset(
            config["train_phoneme_path"], config["train_semantic_path"],
            max_sec=config["data"]["max_sec"], pad_val=config["data"]["pad_val"])
        accepted = sorted(set(dataset.__get_item_names__()))
        from AR.data.bucket_sampler import DistributedBucketSampler
        batch = config["train"]["batch_size"]
        if config["train"].get("if_dpo", False) is True:
            batch //= 2
        batch = max(min(batch, len(dataset) // 4), 1)
        sampler = DistributedBucketSampler(dataset, num_replicas=devices, rank=0, batch_size=batch)
        batches = math.ceil(len(sampler) / batch)
        # This exact source's manual optimizer first steps at batch_idx=4.
        if batches < 5:
            raise ValueError("本地GPT入口每张GPU每轮只有%s批，无法执行首次优化器更新；请减小批大小或GPU数量。" % batches)
        training_count = len(dataset)
        loader_name = "AR.data.dataset.Text2SemanticDataset"
        filters = "semantic length, phoneme length and phoneme/semantic-second ratio (3–25)"
    else:
        from module.data_utils import DistributedBucketSampler
        from utils import HParams
        hps = HParams(**config)
        if version == "v3":
            from module.data_utils import TextAudioSpeakerLoaderV3
            dataset = TextAudioSpeakerLoaderV3(hps.data)
            loader_name = "module.data_utils.TextAudioSpeakerLoaderV3"
        elif version in ("v4", "v5dev", "v5turbo"):
            from module.data_utils import TextAudioSpeakerLoaderV4
            dataset = TextAudioSpeakerLoaderV4(hps.data)
            loader_name = "module.data_utils.TextAudioSpeakerLoaderV4"
        else:
            from module.data_utils import TextAudioSpeakerLoader
            dataset = TextAudioSpeakerLoader(hps.data, version=hps.model.version)
            loader_name = "module.data_utils.TextAudioSpeakerLoader"
        boundaries = [32, 300, 400, 500, 600, 700, 800, 900, 1000]
        if version not in ("v3", "v4", "v5dev", "v5turbo"):
            boundaries.extend([1100, 1200, 1300, 1400, 1500, 1600, 1700, 1800, 1900])
        batch = hps.train.batch_size
        sampler = DistributedBucketSampler(dataset, batch, boundaries, num_replicas=devices, rank=0, shuffle=True)
        batches = len(sampler)
        if not batches:
            raise ValueError("本地SoVITS分桶采样器没有可训练批次；请检查格式化音频时长与所选版本。")
        accepted = sorted({dataset.audiopaths_sid_text[index][0] for bucket in sampler.buckets for index in bucket})
        training_count = sum(len(bucket) for bucket in sampler.buckets)
        filters = "phoneme conversion, formatted WAV duration and this version's sampler bucket bounds"
    if not accepted or len(dataset) < 2:
        raise ValueError("本地训练数据加载器没有接受足够的样本，不能启动训练")
    originals = {item["name"] for item in spec["samples"]}
    if not set(accepted).issubset(originals):
        raise ValueError("训练加载器接受了不属于本次已确认数据集的样本")
    return {"validated": True, "loader": loader_name, "filters": filters,
            "input_sample_count": len(originals), "accepted_unique_count": len(accepted),
            "loader_item_count": len(dataset), "effective_training_count": training_count, "accepted_samples": accepted,
            "effective_batch_size": batch, "batches_per_device_per_epoch": batches, "num_devices": devices,
            "rejected_samples": sorted(originals - set(accepted)),
            "note": "effective_training_count includes the bundle's own small-dataset repetition"}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    args = parser.parse_args()
    with Path(args.spec).open("r", encoding="utf-8") as handle:
        spec = json.load(handle)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from voicepack_backend.portable_runtime import install_dll_directories
    from voicepack_backend.bundles import request_bundle
    install_dll_directories(request_bundle(spec["request"]).source_root)
    try:
        result = validate(spec)
    except (AssertionError, ZeroDivisionError) as exc:
        raise ValueError("本地训练加载器过滤后无有效样本；请检查音素、语义 token 与音频时长") from exc
    Path(spec["output"]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print("GSV_TRAINING_DATA_VALIDATED", flush=True)


if __name__ == "__main__":
    main()
