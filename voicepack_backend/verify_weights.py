"""Model-construction checks executed only inside the GSV runtime."""

import argparse
import json
import re
import sys
from pathlib import Path

# 被验证的权重/导出来自本项目训练管线（worker 校验任务归属），或为部署阶段按
# SHA-256 钉值下载的官方发布；验证器需按项目模块重建模型结构，weights_only 模式
# 装不下。反序列化扫描项按此信任边界接受（本文件全部加载点同此）。
_CHECKPOINT_LOAD = {"map_location": "cpu", "weights_only": False}

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from voicepack_backend.configuration import is_lora_version


def _finite(value, label):
    from voicepack_backend.training_evidence import assert_finite_tree
    assert_finite_tree(value, label)


def export_epoch(kind, info):
    expression = r"GPT-e(\d+)" if kind == "gpt_train" else r"(\d+)epoch_(\d+)iteration"
    match = re.fullmatch(expression, str(info))
    if not match:
        raise ValueError("训练导出缺少可信轮次信息：%r" % info)
    return int(match.group(1))


def _optimizer_steps(optimizer):
    steps = []
    for state in optimizer.get("state", {}).values():
        value = state.get("step")
        if value is not None:
            steps.append(int(value.item() if hasattr(value, "item") else value))
    if not steps or max(steps) < 1:
        raise ValueError("完整检查点没有实际优化器更新计数")
    return max(steps)


def verify(request, config, exports, overlay, *, keep_epoch=None):
    sys.path[:0] = [str(Path(overlay) / "GPT_SoVITS"), str(overlay)]
    import torch
    kind = request["kind"]
    records = []
    if kind == "gpt_train":
        from AR.models.t2s_lightning_module import Text2SemanticLightningModule
        for path in exports:
            saved = torch.load(path, **_CHECKPOINT_LOAD)
            if not {"weight", "config", "info"}.issubset(saved):
                raise ValueError("GPT导出缺少必要字段")
            _finite(saved["weight"], "GPT.export.weight")
            model = Text2SemanticLightningModule(saved["config"], Path(path).parent, is_train=False)
            model.load_state_dict(saved["weight"], strict=True)
            model.eval()
            records.append({"path": str(path), "epoch": export_epoch(kind, saved["info"]),
                            "info": saved["info"], "finite": True, "verified_loadable": True})
            if records[-1]["epoch"] == keep_epoch:
                records[-1]["tensors"] = saved["weight"]
            del model, saved
    else:
        records = verify_sovits(request, config, exports, keep_epoch=keep_epoch)
    return records


def verify_sovits(request, config, exports, *, keep_epoch=None):
    # 探针式导入：本函数只在内置 GSV 运行时里执行，torch 不可用时必须在这里就失败，
    # 而不是等到 module.models 间接导入时抛出一条看不出根因的错误。
    import torch  # noqa: F401
    from module.models import SynthesizerTrn, SynthesizerTrnV3
    from process_ckpt import get_sovits_version_from_path_fast, load_sovits_new
    from utils import HParams
    version = request["gsv_version"]
    records = []
    for path in exports:
        symbol_version, model_version, lora = get_sovits_version_from_path_fast(path)
        if is_lora_version(version) and (model_version != version or not lora):
            raise ValueError("导出不是当前%s LoRA权重" % version)
        if "Pro" in version and model_version != version:
            raise ValueError("Pro导出版本与请求不一致")
        saved = load_sovits_new(path)
        if not {"weight", "config", "info"}.issubset(saved):
            raise ValueError("SoVITS导出缺少必要字段")
        _finite(saved["weight"], "SoVITS.export.weight")
        hps = HParams(**saved["config"])
        hps.model.version = version
        cls = SynthesizerTrnV3 if is_lora_version(version) else SynthesizerTrn
        model = cls(hps.data.filter_length // 2 + 1, hps.train.segment_size // hps.data.hop_length,
                    n_speakers=hps.data.n_speakers, **hps.model)
        if lora:
            from peft import LoraConfig, get_peft_model
            base = load_sovits_new(config["train"]["pretrained_s2G"])
            _finite(base["weight"], "SoVITS.base.weight")
            model.load_state_dict(base["weight"], strict=False)
            rank = int(saved["lora_rank"])
            if rank != int(request["parameters"].get("lora_rank", 32)):
                raise ValueError("LoRA秩与任务请求不一致")
            model.cfm = get_peft_model(model.cfm, LoraConfig(target_modules=["to_k", "to_q", "to_v", "to_out.0"],
                                                           r=rank, lora_alpha=rank, init_lora_weights=True))
            expected = {key for key, parameter in model.named_parameters() if parameter.requires_grad}
            actual = set(saved["weight"])
            if not expected.issubset(actual):
                raise ValueError("LoRA导出缺少可训练参数：%s" % sorted(expected-actual)[:8])
            model.load_state_dict(saved["weight"], strict=False)
            model.cfm = model.cfm.merge_and_unload()
            _finite(model.state_dict(), "SoVITS.merged.weight")
        else:
            del model.enc_q
            result = model.load_state_dict(saved["weight"], strict=False)
            if result.missing_keys or result.unexpected_keys:
                raise ValueError("SoVITS导出参数缺失或版本不匹配：%s" % result)
        model.eval()
        records.append({"path": str(path), "epoch": export_epoch("sovits_train", saved["info"]),
                        "info": saved["info"], "finite": True, "verified_loadable": True})
        if records[-1]["epoch"] == keep_epoch:
            records[-1]["tensors"] = saved["weight"]
        del model, saved
    return records


def verify_base(request, config, paths, overlay):
    """Check selected architecture against real checkpoint tensors, not names."""
    sys.path[:0] = [str(Path(overlay) / "GPT_SoVITS"), str(overlay)]
    import torch
    torch.set_num_threads(2)
    records = []
    if request["kind"] == "gpt_train":
        from AR.models.t2s_lightning_module import Text2SemanticLightningModule
        path = paths["gpt"]
        saved = torch.load(path, **_CHECKPOINT_LOAD)
        _finite(saved["weight"], "GPT.base.weight")
        model = Text2SemanticLightningModule(config, Path(path).parent, is_train=False)
        model.load_state_dict(saved["weight"], strict=True)
        records.append({"role": "gpt", "path": path, "key_count": len(saved["weight"]), "strict": True})
    else:
        from module.models import SynthesizerTrn, SynthesizerTrnV3, MultiPeriodDiscriminator
        from process_ckpt import load_sovits_new
        from utils import HParams
        hps = HParams(**config)
        cls = SynthesizerTrnV3 if is_lora_version(request["gsv_version"]) else SynthesizerTrn
        model = cls(hps.data.filter_length // 2 + 1, hps.train.segment_size // hps.data.hop_length,
                    n_speakers=hps.data.n_speakers, **hps.model)
        saved = load_sovits_new(paths["g"])
        if request["gsv_version"] in ("v5dev", "v5turbo"):
            from process_ckpt import get_sovits_version_from_path_fast
            _, detected, lora = get_sovits_version_from_path_fast(paths["g"])
            if detected != request["gsv_version"] or lora:
                raise ValueError("V5底模实际加载元数据与所选分支不匹配：%s" % detected)
        _finite(saved["weight"], "SoVITS.base.weight")
        result = model.load_state_dict(saved["weight"], strict=False)
        allowed_missing = ([key for key in result.missing_keys if key.startswith("enc_q.")]
                           if not is_lora_version(request["gsv_version"]) else [])
        if result.unexpected_keys or len(allowed_missing) != len(result.missing_keys):
            raise ValueError("G底模与所选%s架构不匹配：%s" % (request["gsv_version"], result))
        records.append({"role": "g", "path": paths["g"], "key_count": len(saved["weight"]),
                        "allowed_missing": allowed_missing, "unexpected_keys": list(result.unexpected_keys)})
        del model, saved
        if paths.get("d"):
            model = MultiPeriodDiscriminator(hps.model.use_spectral_norm, version=hps.model.version)
            saved = torch.load(paths["d"], **_CHECKPOINT_LOAD)
            _finite(saved["weight"], "SoVITS.baseD.weight")
            model.load_state_dict(saved["weight"], strict=True)
            records.append({"role": "d", "path": paths["d"], "key_count": len(saved["weight"]), "strict": True})
    return {"validated": True, "gsv_version": request["gsv_version"], "architecture_checked": True,
            "training_executed": False, "records": records}


def verify_checkpoints(request, config, checkpoints, overlay, *, keep_epoch=None):
    """Reject checkpoints the original broad resume exception would swallow."""
    sys.path[:0] = [str(Path(overlay) / "GPT_SoVITS"), str(overlay)]
    import torch
    records = []
    if request["kind"] == "gpt_train":
        from AR.models.t2s_lightning_module import Text2SemanticLightningModule
        for path in checkpoints:
            saved = torch.load(path, **_CHECKPOINT_LOAD)
            _finite(saved["state_dict"], "GPT.checkpoint.weight")
            _finite(saved.get("optimizer_states"), "GPT.checkpoint.optimizer")
            model = Text2SemanticLightningModule(config, Path(path).parent, is_train=False)
            model.load_state_dict(saved["state_dict"], strict=True)
            if not saved.get("optimizer_states"):
                raise ValueError("GPT检查点没有优化器状态")
            records.append({"path": str(path), "epoch": int(saved["epoch"]) + 1,
                            "global_step": int(saved["global_step"]),
                            "optimizer_steps": _optimizer_steps(saved["optimizer_states"][0]), "finite": True})
            if records[-1]["epoch"] == keep_epoch:
                records[-1]["tensors"] = saved["state_dict"]
            del model, saved
        return records
    from module.models import SynthesizerTrn, SynthesizerTrnV3, MultiPeriodDiscriminator
    from utils import HParams
    from peft import LoraConfig, get_peft_model
    hps = HParams(**config)
    generators = [Path(path) for path in checkpoints if Path(path).name.startswith("G_")]
    discriminators = [Path(path) for path in checkpoints if Path(path).name.startswith("D_")]
    if not generators or not is_lora_version(request["gsv_version"]) and not discriminators:
        raise ValueError("缺少完整的 SoVITS G／D 检查点")
    selected = [max(generators, key=lambda path: int(''.join(filter(str.isdigit, path.name))))]
    if not is_lora_version(request["gsv_version"]):
        selected.append(max(discriminators, key=lambda path: int(''.join(filter(str.isdigit, path.name)))))
    for path in selected:
        saved = torch.load(str(path), **_CHECKPOINT_LOAD)
        _finite(saved["model"], "SoVITS.checkpoint.weight")
        _finite(saved.get("optimizer"), "SoVITS.checkpoint.optimizer")
        if path.name.startswith("D_"):
            model = MultiPeriodDiscriminator(hps.model.use_spectral_norm, version=hps.model.version)
        else:
            cls = SynthesizerTrnV3 if is_lora_version(request["gsv_version"]) else SynthesizerTrn
            model = cls(hps.data.filter_length // 2 + 1, hps.train.segment_size // hps.data.hop_length,
                        n_speakers=hps.data.n_speakers, **hps.model)
            if is_lora_version(request["gsv_version"]):
                rank = int(hps.train.lora_rank)
                model.cfm = get_peft_model(model.cfm, LoraConfig(target_modules=["to_k", "to_q", "to_v", "to_out.0"],
                                                               r=rank, lora_alpha=rank, init_lora_weights=True))
        model.load_state_dict(saved["model"], strict=True)
        optimizer = saved.get("optimizer", {})
        if not optimizer.get("param_groups") or not optimizer.get("state"):
            raise ValueError("SoVITS检查点没有完整优化器状态")
        records.append({"path": str(path), "epoch": int(saved["iteration"]),
                        "role": "d" if path.name.startswith("D_") else "g",
                        "optimizer_steps": _optimizer_steps(optimizer), "finite": True})
        if records[-1]["role"] == "g" and records[-1]["epoch"] == keep_epoch:
            records[-1]["tensors"] = saved["model"]
        del model, saved, optimizer
    return records


def verify_completion(spec):
    """Require the requested final epoch, measured updates and matching tensors."""
    from voicepack_backend.training_evidence import validate_epoch_evidence
    request, config = spec["request"], spec["config"]
    target = int(config["train"]["epochs"])
    key = "gpt_epochs" if request["kind"] == "gpt_train" else "sovits_epochs"
    if target != int(request["parameters"][key]):
        raise ValueError("执行配置轮数与冻结任务不一致")
    native = bool(spec.get("native") and request["inputs"].get("local_gsv_source"))
    evidence = None if native else validate_epoch_evidence(request, spec["evidence_dir"], target,
                                       int(spec.get("num_devices", 1)), int(spec.get("start_epoch", 1)))
    # Compare the exact tensors just validated, without reopening large checkpoints.
    exports = verify(request, config, spec["exports"], spec["overlay"], keep_epoch=target)
    checkpoints = verify_checkpoints(request, config, spec["checkpoints"], spec["overlay"], keep_epoch=target)
    if any(item["epoch"] > target for item in exports + checkpoints):
        raise ValueError("产物包含超出本次目标轮次的文件")
    final_exports = [item for item in exports if item["epoch"] == target]
    final_checkpoints = [item for item in checkpoints if item["epoch"] == target]
    if not final_exports or not final_checkpoints:
        raise ValueError("本次任务没有生成请求的末轮导出及完整检查点")
    if request["kind"] == "sovits_train" and not is_lora_version(request["gsv_version"]):
        if {item["role"] for item in final_checkpoints} != {"g", "d"}:
            raise ValueError("SoVITS G／D 检查点未同时到达末轮")
    primary = next((item for item in final_checkpoints if item.get("role") == "g"), final_checkpoints[0])
    import torch
    checkpoint_weights = {name.removeprefix("module."): value for name, value in primary["tensors"].items()}
    for export in final_exports:
        for name, value in export["tensors"].items():
            if name not in checkpoint_weights or not torch.equal(value, checkpoint_weights[name].half()):
                raise ValueError("末轮导出与末轮完整检查点的参数不一致：%s" % name)
        if evidence and request["kind"] == "sovits_train":
            step = int(str(export["info"]).split("_")[1].removesuffix("iteration"))
            if step != evidence["ranks"][0]["epochs"][-1]["global_step"]:
                raise ValueError("SoVITS末轮导出 step 与实际训练证据不一致")
    if evidence and request["kind"] == "gpt_train":
        if primary["global_step"] != evidence["ranks"][0]["epochs"][-1]["global_step"]:
            raise ValueError("GPT检查点 global_step 与实际训练证据不一致")
    receipt = {"validated": True, "completed_epochs": target, "target_epochs": target,
            "final_export": final_exports[-1]["path"], "final_exports": [item["path"] for item in final_exports],
            "final_checkpoint": primary["path"], "final_checkpoints": [item["path"] for item in final_checkpoints],
            "export_epochs": {item["path"]: item["epoch"] for item in exports},
            "finite_weights": True, "checkpoint_export_match": True}
    if evidence:
        receipt.update(epoch_evidence=evidence, evidence_path=str(spec["evidence_dir"]),
                       optimizer_updates=evidence["ranks"][0]["optimizer_updates"])
    else:
        receipt.update(verification_source="native_checkpoints_and_exports",
                       checkpoint_optimizer_steps=primary["optimizer_steps"])
    return receipt


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--spec", required=True)
    parser.add_argument("--spec-hash")
    args = parser.parse_args()
    with Path(args.spec).open("r", encoding="utf-8") as handle:
        spec = json.load(handle)
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    if args.spec_hash:
        from voicepack_backend.storage import object_hash
        if object_hash(spec) != args.spec_hash:
            raise ValueError("复核清单在提交后发生变化")
    from voicepack_backend.portable_runtime import install_dll_directories, isolate_source_imports
    from voicepack_backend.bundles import request_bundle
    bundle = request_bundle(spec["request"])
    isolate_source_imports(bundle.local_source)
    install_dll_directories(bundle.source_root, local_source=bundle.local_source)
    if bundle.local_source:
        from voicepack_backend.native_gsv_io import initialize_gsv_i18n, protect_gsv_root
        if Path(spec["overlay"]).resolve() != bundle.source_root.resolve():
            raise ValueError("权重复核目录与任务冻结的 GSV 来源不一致")
        protect_gsv_root(bundle.source_root)
        initialize_gsv_i18n(bundle.source_root)
    if spec.get("mode") == "base":
        result = verify_base(spec["request"], spec["config"], spec["paths"], Path(spec["overlay"]))
        Path(spec["output"]).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("GSV_BASE_LOAD_VALIDATED", flush=True)
    elif spec.get("mode") == "resume":
        verify_checkpoints(spec["request"], spec["config"], spec["checkpoints"], Path(spec["overlay"]))
        print("GSV_CHECKPOINT_LOAD_VALIDATED", flush=True)
    elif spec.get("mode") == "final":
        result = verify_completion(spec)
        from voicepack_backend.storage import write_json
        write_json(spec["output"], result)
        print("GSV_TRAINING_COMPLETION_VALIDATED", flush=True)
    else:
        verify(spec["request"], spec["config"], spec["exports"], Path(spec["overlay"]))
        print("GSV_EXPORT_LOAD_VALIDATED", flush=True)


if __name__ == "__main__":
    main()
