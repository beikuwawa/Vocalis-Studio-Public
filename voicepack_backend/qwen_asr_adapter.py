"""Local Qwen3-ASR checkpoints through the installed qwen_asr Transformers adapter."""
import re
from pathlib import Path

from .storage import read_json


LANGUAGE_NAMES = {"zh": "Chinese", "en": "English", "ja": "Japanese", "ko": "Korean",
                  "yue": "Cantonese"}


def local_weights(directory):
    root = Path(directory)
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("请选择本地 Qwen ASR 模型目录：" + str(root))
    config = read_json(root / "config.json")
    if (not isinstance(config, dict) or config.get("model_type") != "qwen3_asr"
            or not isinstance(config.get("architectures"), list)
            or "Qwen3ASRForConditionalGeneration" not in config["architectures"]):
        raise ValueError("所选目录没有受支持的 Qwen3 ASR 模型配置：" + str(root))
    if (root / "adapter_config.json").exists():
        raise ValueError("Qwen ASR 需要完整的本地语音识别权重。")
    paths = [root / "config.json", root / "tokenizer_config.json", root / "preprocessor_config.json",
             root / "chat_template.json"]
    configs = paths[:3]
    if (root / "processor_config.json").is_file():
        configs.append(root / "processor_config.json")
    for path in configs:
        data = config if path.name == "config.json" else read_json(path)
        if not isinstance(data, dict) or data.get("auto_map"):
            raise ValueError("不支持模型目录中指定的自定义加载代码：" + str(path))
    paths.extend([root / "tokenizer.json"] if (root / "tokenizer.json").is_file() else
                 [root / "vocab.json", root / "merges.txt"])
    single = root / "model.safetensors"
    if single.is_file():
        paths.append(single)
    else:
        index = root / "model.safetensors.index.json"
        document = read_json(index)
        weight_map = document.get("weight_map") if isinstance(document, dict) else None
        if not isinstance(weight_map, dict) or not weight_map:
            raise ValueError("Qwen ASR 权重索引缺少分片映射：" + str(index))
        shards = set()
        for name in weight_map.values():
            if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.safetensors", name):
                raise ValueError("Qwen ASR 权重索引包含非本目录的 safetensors 分片。")
            shards.add(name)
        paths.extend([index, *(root / name for name in sorted(shards))])
    for path in paths:
        if not path.is_file() or not path.stat().st_size:
            raise ValueError("Qwen ASR 需要本地文件：" + str(path))
    return paths


def load(resolved, device):
    import torch
    from qwen_asr import Qwen3ASRModel

    name = f"cuda:{resolved['gpu_index']}" if device == "cuda" else "cpu"
    dtype = {"float32": torch.float32, "float16": torch.float16}[resolved["compute_type"]]
    model = Qwen3ASRModel.from_pretrained(
        resolved["model_path"], dtype=dtype, device_map=name, max_inference_batch_size=1,
        local_files_only=True, trust_remote_code=False, use_safetensors=True)
    if model.device != torch.device(name) or model.dtype != dtype:
        raise ValueError(f"Qwen ASR 的实际设备或精度与请求不符：{model.device} / {model.dtype}")
    devices = {str(parameter.device) for parameter in model.model.parameters()}
    if devices != {name}:
        raise ValueError(f"Qwen ASR 模型参数实际所在设备为 {sorted(devices)}，与请求的 {name} 不符。")
    resolved["capabilities"].update(model_parameter_device=name, model_dtype=str(model.dtype),
                                    torch_version=str(torch.__version__), torch_cuda=torch.version.cuda)
    if device == "cuda":
        resolved["capabilities"]["gpu_name"] = torch.cuda.get_device_name(resolved["gpu_index"])
    resolved["actual_compute_type"] = resolved["compute_type"]
    return model


def recognize(model, audio, resolved, worker):
    language = resolved["language"]
    expected = None if language == "auto" else LANGUAGE_NAMES[language]
    worker.check_cancel()
    result = model.transcribe(audio=(audio, 16000), language=expected, return_time_stamps=False)
    worker.check_cancel()
    if len(result) != 1 or not isinstance(result[0].text, str):
        raise ValueError("Qwen ASR 没有返回单条识别结果。")
    actual = result[0].language
    code = next((code for code, label in LANGUAGE_NAMES.items() if actual == label), actual)
    return result[0].text, code
