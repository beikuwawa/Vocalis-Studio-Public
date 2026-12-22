"""Measured training evidence and fail-closed numerical checks (Python 3.9).

Imported by the audited private training overlay, never by the UI process.
"""

import json
import math
import os
from pathlib import Path


EVENT_PREFIX = "VOICEWT_TRAIN_EPOCH "
DEVICE_PREFIX = "VOICEWT_DEVICE_EVIDENCE "
_device_labels = set()


def execution_device_info():
    """The parent chooses a physical device before this process imports torch."""
    raw = os.environ.get("VOICEWT_DEVICE_INFO")
    if not raw:
        return None  # Legacy evidence remains readable, not a new execution default.
    info = json.loads(raw)
    if info.get("mode") not in ("cpu", "cuda") or info.get("logical_device") not in ("cpu", "cuda:0"):
        raise ValueError("任务计算设备记录无效")
    if os.environ.get("CUDA_VISIBLE_DEVICES") != info.get("visible_mask"):
        raise ValueError("子进程CUDA可见设备被改写；拒绝使用不同显卡或回退CPU")
    return info


def assert_execution_device(torch_module=None):
    info = execution_device_info()
    if info is None:
        return None
    if torch_module is None:
        import torch as torch_module
    count = torch_module.cuda.device_count()
    if info["mode"] == "cuda":
        if not torch_module.cuda.is_available() or count != 1:
            raise RuntimeError("已选CUDA设备未被唯一暴露或不可运行；不会静默回退CPU")
        torch_module.cuda.set_device(0)  # Only the selected physical UUID is visible.
        properties = torch_module.cuda.get_device_properties(0)
        if properties.name != info["name"]:
            raise RuntimeError("实际CUDA设备名称与冻结设备记录不一致")
        from .devices import cuda_runtime_uuid, cuda_uuid, verify_cuda_uuid
        uuid = cuda_runtime_uuid(properties, 0)
        expected = cuda_uuid(info.get("device_id"))
        if expected and uuid != expected:
            verify_cuda_uuid(expected, uuid, info.get("physical_index"), 0,
                             torch_module.__version__, torch_module.version.cuda)
        info.update(actual_device="cuda:0", actual_device_name=properties.name,
                    actual_uuid=uuid or None, actual_visible_count=count)
    elif count or torch_module.cuda.is_available():
        raise RuntimeError("CPU任务仍暴露CUDA设备；拒绝让原脚本自动切换GPU")
    else:
        info.update(actual_device="cpu", actual_device_name="CPU", actual_uuid=None, actual_visible_count=0)
    return info


def _tensors(value):
    import torch
    if torch.is_tensor(value):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _tensors(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _tensors(item)


def assert_tensor_device(value, label="input"):
    info = execution_device_info()
    if info is None:
        return []
    devices = sorted(set(str(tensor.device) for tensor in _tensors(value)))
    expected = info["logical_device"]
    if any(device != expected for device in devices):
        raise RuntimeError("%s实际张量设备%s与已选设备%s不一致" % (label, devices, expected))
    return devices


def assert_model_device(model, label="model"):
    info = execution_device_info()
    if info is None:
        return []
    tensors = list(model.parameters()) + list(model.buffers())
    if not tensors:
        raise RuntimeError("%s没有可核对的模型张量" % label)
    return assert_tensor_device(tensors, label)


def record_device_evidence(label, model=None, inputs=None):
    """Assert actual core tensors and save one measured record per process/label."""
    info = assert_execution_device()
    if info is None:
        return None
    model_devices = assert_model_device(model, label + ".model") if model is not None else []
    input_devices = assert_tensor_device(inputs, label + ".inputs") if inputs is not None else []
    model_tensors = list(model.parameters()) + list(model.buffers()) if model is not None else []
    model_dtypes = sorted(set(str(getattr(tensor, "dtype", "unknown")) for tensor in model_tensors))
    input_dtypes = sorted(set(str(getattr(tensor, "dtype", "unknown")) for tensor in _tensors(inputs))) if inputs is not None else []
    record = {"schema_version": 1, "task_id": os.environ.get("VOICEWT_TRAINING_TASK_ID", ""),
              "pid": os.getpid(), "label": label, "resolved_device": info,
              "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
              "model_devices": model_devices, "input_devices": input_devices,
              "model_dtypes": model_dtypes, "input_dtypes": input_dtypes,
              "validated": True}
    if label not in _device_labels:
        _device_labels.add(label)
        directory = os.environ.get("VOICEWT_DEVICE_EVIDENCE_DIR")
        if not directory:
            raise ValueError("缺少任务私有设备证据目录")
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        with (target / ("process-%s.jsonl" % os.getpid())).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
        print(DEVICE_PREFIX + json.dumps(record, ensure_ascii=False), flush=True)
    return record


def assert_finite_tree(value, label="tensor"):
    import torch
    if torch.is_tensor(value):
        if (value.is_floating_point() or value.is_complex()) and not bool(torch.isfinite(value).all().item()):
            raise ValueError("非有限数值，训练已停止：%s" % label)
    elif isinstance(value, dict):
        for key, item in value.items():
            assert_finite_tree(item, "%s.%s" % (label, key))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            assert_finite_tree(item, "%s[%s]" % (label, index))
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("非有限数值，训练已停止：%s" % label)


def _amp_gradient_state(scaler, optimizer):
    """Observe the pinned Torch scaler after unscale_; never change its policy.

    Both shipped Torch 2.7.0/2.7.1 expose _found_inf_per_device. Unknown scaler
    implementations cannot grant an exception to the finite-gradient check.
    """
    if scaler is None or optimizer is None or not scaler.is_enabled():
        return {"enabled": False, "verified": False, "overflow": False}
    getter = getattr(scaler, "_found_inf_per_device", None)
    flags = getter(optimizer) if callable(getter) else None
    if not isinstance(flags, dict) or not flags:
        return {"enabled": True, "verified": False, "overflow": False}
    values = [float(value.item() if hasattr(value, "item") else value) for value in flags.values()]
    scale = float(scaler.get_scale())
    if any(not math.isfinite(value) or value < 0 for value in values) or not math.isfinite(scale) or scale <= 0:
        raise ValueError("GradScaler 溢出／scale 证据无效，训练已停止")
    return {"enabled": True, "verified": True, "overflow": any(value > 0 for value in values),
            "found_inf": sum(values), "scale": scale, "optimizer_id": id(optimizer)}


def assert_finite_gradients(parameters, label, scaler=None, optimizer=None):
    count, nonfinite = 0, []
    amp = _amp_gradient_state(scaler, optimizer)
    for index, parameter in enumerate(parameters):
        if parameter.grad is not None:
            assert_tensor_device(parameter.grad, label + ".gradient")
            try:
                assert_finite_tree(parameter.grad, "%s.gradient[%s]" % (label, index))
            except ValueError:
                if not amp["overflow"]:
                    raise
                nonfinite.append(index)
            count += 1
    if not count:
        raise ValueError("没有实际梯度，不能登记优化器更新：%s" % label)
    return {"finite": not nonfinite, "gradient_count": count, "nonfinite_count": len(nonfinite), "amp": amp}


def assert_finite_parameters(parameters, label):
    for index, parameter in enumerate(parameters):
        if parameter.requires_grad:
            assert_tensor_device(parameter, label + ".weight")
            assert_finite_tree(parameter.detach(), "%s.weight[%s]" % (label, index))


def optimizer_marker(optimizer):
    """Both this bundle's AdamW and ScaledAdam persist a real state['step']."""
    optimizer = getattr(optimizer, "optimizer", optimizer)
    steps = []
    for state in optimizer.state.values():
        step = state.get("step")
        if step is not None:
            if hasattr(step, "item"):
                step = step.item()
            if not isinstance(step, (int, float)) or not math.isfinite(step):
                raise ValueError("优化器更新计数不是有限数值")
            steps.append(int(step))
    return max(steps, default=0)


def assert_start_epoch(epoch):
    expected = int(os.environ.get("VOICEWT_TRAINING_START_EPOCH", "1"))
    if int(epoch) != expected:
        raise ValueError("实际起始轮次 %s 与冻结任务要求 %s 不一致，已阻止静默重头训练" % (epoch, expected))


def reject_resume_fallback():
    if os.environ.get("VOICEWT_TRAINING_RESUME_REQUIRED") == "1":
        raise RuntimeError("完整检查点恢复失败；禁止回退到预训练底模重新开始")


class EpochEvidence:
    def __init__(self, kind, epoch, rank, required_updates=None):
        self.kind, self.epoch, self.rank = kind, int(epoch), int(rank)
        self.losses, self.updates = {}, {}
        self.required_updates = set(required_updates or ({"gpt"} if kind == "gpt_train" else {"g"}))
        self.amp_skipped_updates = {}
        self.device_execution = assert_execution_device()

    def loss(self, value, name):
        assert_tensor_device(value, name + ".loss")
        assert_finite_tree(value, name + ".loss")
        scalar = float(value.detach().double().item() if hasattr(value, "detach") else value)
        if not math.isfinite(scalar):
            raise ValueError("非有限 loss：%s" % name)
        stats = self.losses.setdefault(name, {"count": 0, "sum": 0., "min": scalar, "max": scalar})
        stats.update(count=stats["count"] + 1, sum=stats["sum"] + scalar,
                     min=min(stats["min"], scalar), max=max(stats["max"], scalar))

    def update(self, optimizer, before, name, gradient_evidence=None):
        after = optimizer_marker(optimizer)
        amp = (gradient_evidence or {}).get("amp", {})
        if amp.get("enabled") is True and amp.get("verified") is True and amp.get("overflow") is True:
            if amp.get("optimizer_id") != id(optimizer) or after != before:
                raise ValueError("AMP溢出跳步证据与实际优化器状态不一致：%s" % name)
            self.amp_skipped_updates[name] = self.amp_skipped_updates.get(name, 0) + 1
            # Keep official scaler.step/update intact. A skipped batch is
            # diagnostic evidence, never an optimizer update or an epoch.
            record = {"event": "amp_optimizer_skipped", "kind": self.kind, "epoch": self.epoch,
                      "rank": self.rank, "task_id": os.environ.get("VOICEWT_TRAINING_TASK_ID", ""),
                      "optimizer": name, "scale": amp["scale"], "found_inf": amp["found_inf"],
                      "nonfinite_gradient_count": gradient_evidence["nonfinite_count"],
                      "optimizer_step_before": before, "optimizer_step_after": after}
            print("VOICEWT_TRAIN_AMP_SKIP " + json.dumps(record, allow_nan=False), flush=True)
            return
        if after <= before:
            raise ValueError("优化器未实际更新（可能 AMP 跳过），不能将本轮登记为完成：%s" % name)
        if gradient_evidence and gradient_evidence.get("finite") is not True:
            raise ValueError("非有限梯度不能登记为实际优化器更新：%s" % name)
        self.updates[name] = self.updates.get(name, 0) + (after - before)

    def finish(self, global_step):
        if (not self.required_updates.issubset(self.losses) or not self.required_updates.issubset(self.updates)
                or any(self.updates[key] < 1 for key in self.required_updates)):
            skipped = self.amp_skipped_updates.get("gpt", 0)
            if (self.kind == "gpt_train" and self.losses.get("gpt", {}).get("count", 0) > 0
                    and not self.updates.get("gpt", 0) and skipped):
                raise ValueError(
                    "本轮有有限loss，但GPT的%s次优化器操作全部被AMP梯度溢出跳过，"
                    "没有实际优化器更新，不能登记为完成。可在GPT训练精度中明确选择"
                    "BF16（设备支持时）或FP32后提交新任务；历史重试保持原精度。" % skipped)
            raise ValueError("本轮没有有限 loss 和实际优化器更新")
        directory = os.environ.get("VOICEWT_TRAINING_EVIDENCE_DIR")
        task_id = os.environ.get("VOICEWT_TRAINING_TASK_ID")
        if not directory or not task_id:
            raise ValueError("缺少任务隔离的训练证据目录或任务 ID")
        losses = {name: {"count": item["count"], "mean": item["sum"] / item["count"],
                         "min": item["min"], "max": item["max"]} for name, item in self.losses.items()}
        record = {"schema_version": 1, "event": "epoch_completed", "task_id": task_id,
                  "kind": self.kind, "rank": self.rank, "epoch": self.epoch,
                  "global_step": int(global_step), "updates": self.updates, "losses": losses,
                  "finite_loss": True, "finite_gradients": True, "finite_weights": True,
                  "gradient_validation_scope": "applied_optimizer_updates",
                  "amp_skipped_updates": self.amp_skipped_updates}
        if self.device_execution is not None:
            record["resolved_device"] = self.device_execution
            record["actual_device"] = self.device_execution["logical_device"]
            record["cuda_visible_devices"] = os.environ.get("CUDA_VISIBLE_DEVICES")
        target = Path(directory)
        target.mkdir(parents=True, exist_ok=True)
        with (target / ("rank-%s.jsonl" % self.rank)).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        print(EVENT_PREFIX + json.dumps(record, ensure_ascii=False, allow_nan=False), flush=True)
        return record


def validate_epoch_evidence(request, directory, total_epochs, num_devices=1, start_epoch=1):
    """Read every rank's measured evidence; never infer progress from time."""
    from .configuration import is_lora_version
    required = {"gpt"} if request["kind"] == "gpt_train" else ({"g"} if is_lora_version(request["gsv_version"]) else {"g", "d"})
    ranks = []
    for rank in range(int(num_devices)):
        path = Path(directory) / ("rank-%s.jsonl" % rank)
        if not path.is_file():
            raise ValueError("训练缺少 rank %s 的逐轮证据" % rank)
        records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        if [item.get("epoch") for item in records] != list(range(int(start_epoch), int(total_epochs) + 1)):
            raise ValueError("逐轮证据不完整、重复或未到达指定末轮")
        for record in records:
            if (record.get("event") != "epoch_completed" or record.get("task_id") != request["task_id"]
                    or record.get("kind") != request["kind"] or record.get("rank") != rank):
                raise ValueError("训练证据身份与冻结任务不一致")
            if request.get("device_selection") or request.get("parameters", {}).get("device_selection"):
                from .configuration import validate_device_request
                device = record.get("resolved_device", {})
                if (device.get("requested") != validate_device_request(request)
                        or device.get("logical_device") != record.get("actual_device")
                        or device.get("visible_mask") != record.get("cuda_visible_devices")
                        or device.get("mode") not in ("cpu", "cuda")):
                    raise ValueError("逐轮实际设备证据与冻结设备选择不一致")
            if not all(record.get(key) is True for key in ("finite_loss", "finite_gradients", "finite_weights")):
                raise ValueError("本轮没有通过 loss／梯度／权重有限性检查")
            skips = record.get("amp_skipped_updates", {})
            if (not isinstance(skips, dict) or any(key not in required or type(value) is not int or value < 0
                                                   for key, value in skips.items())
                    or skips and record.get("gradient_validation_scope") != "applied_optimizer_updates"):
                raise ValueError("AMP跳步记录无效或梯度检查范围不明确")
            if not required.issubset(record.get("updates", {})) or any(record["updates"][key] < 1 for key in required):
                raise ValueError("本轮缺少实际优化器更新")
            if not required.issubset(record.get("losses", {})):
                raise ValueError("本轮缺少对应模型的 loss")
            for stats in record["losses"].values():
                if stats.get("count", 0) < 1 or not all(math.isfinite(stats.get(key, float("nan"))) for key in ("mean", "min", "max")):
                    raise ValueError("逐轮 loss 统计不完整或非有限")
        ranks.append({"rank": rank, "epochs": records, "optimizer_updates": {
            key: sum(item["updates"][key] for item in records) for key in required}})
    if not ranks or start_epoch < 1 or start_epoch > total_epochs:
        raise ValueError("无有效训练轮次")
    return {"validated": True, "start_epoch": int(start_epoch), "final_epoch": int(total_epochs),
            "num_devices": int(num_devices), "ranks": ranks}
